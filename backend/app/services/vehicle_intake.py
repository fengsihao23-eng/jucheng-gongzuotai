"""小聚按已通过的企微原件补建车档。关联沿用实时审批视图，不复制费用、用车或加油记录。"""
from collections import defaultdict
from datetime import date
from hashlib import sha256
import json
import re

from pydantic import Field
from sqlalchemy import select

from app.core.audit import log_op
from app.core.response import bad_request, conflict, encode
from app.core.timeutil import today
from app.models import (HrVehicle as Vehicle, HrVehicleApprovalLink as Link, HrVehicleEvent as Event,
                        SyncWecomApproval as Approval, SysUser)
from app.services import vehicle_approvals as src, vehicle_report as report, vehicle_service as svc


class Supplement(svc.Form):
    plate: str | None = Field(None, max_length=24)
    model: str | None = Field(None, max_length=100)
    keeper_id: int | None = Field(None, gt=0)
    odometer: int | None = Field(None, ge=0, le=9999999)
    insurance_due: date | None = None
    inspection_due: date | None = None
    service_due: date | None = None
    next_service_km: int | None = Field(None, gt=0, le=9999999)


class Confirmation(svc.Form):
    key: str = Field(min_length=1, max_length=80)
    version: str = Field(pattern="^[0-9a-f]{64}$")
    vehicle_id: int | None = Field(None, gt=0)
    source_numbers: list[str] = Field(default_factory=list, max_length=200)
    fields: Supplement = Field(default_factory=Supplement)
    keep_unassigned: bool = False


_LABELS = {"keeper_id": "责任人", "model": "车型", "odometer": "当前里程", "insurance_due": "保险到期日",
           "inspection_due": "年检到期日", "service_due": "下次保养日期", "next_service_km": "下次保养里程"}
_DATES = {"insurance_due": ("保险到期日", "保险到期时间", "保单到期日", "保险到期日期"),
          "inspection_due": ("年检到期日", "年检到期时间", "下次年检日期", "年检到期日期"),
          "service_due": ("下次保养日期", "下次保养时间")}
_RISK = re.compile(r"非公司|私家|私车|私用|个人名下|个人所有|所有人为个人|租赁|租车|外借|客户车辆|已出售|报废|过户|测试车|示例车|临时借用")
_SHARED = re.compile(r"多辆|[两二三四五六七八九\d]辆.{0,20}(?:共|合计)|(?:两|三|[2-9])部车|多车|车队共")
# Extract recognizable names only. Never persist a whole free-text reason as vehicle information.
_BRAND = re.compile(r"英菲尼迪|长安|日产|现代(?=$|汽?车|牌|[\u4e00-\u9fa5]?[A-Z])|合创|腾势|比亚迪|广汽|埃安|丰田|本田|别克|五菱|福田|吉利|奇瑞|东风|理想|小鹏|特斯拉|大众|奥迪|宝马|奔驰|蔚来|问界|长城|福特|传祺")
_COLOR = re.compile(r"黑色|白色|银色|蓝色|红色|灰色")
_BODY = re.compile(r"货车|商务车|电车|面包车|皮卡|轿车")


def _digest(value):
    return sha256(json.dumps(encode(value), sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _single(values):
    distinct = set(values) - {None, ""}
    return next(iter(distinct)) if len(distinct) == 1 else None


def _model(rows):
    explicit = {src._pick(r["_fields"], "车辆型号", "车辆品牌型号", "车型") for r in rows} - {""}
    if explicit:
        value = _single(explicit)
        return value if value and re.fullmatch(r"[\w .·-]{2,36}", value) else None
    # A comparison or a combined invoice may mention other brands. Use only single-brand evidence.
    notes = " ".join(r["note"] for r in rows if _single(_BRAND.findall(r["note"])))
    brand = _single(_BRAND.findall(notes))
    if not brand:
        # 多个品牌共用车牌时只接受有保险/年检原件、且另有独立记录支持的品牌。
        primary = _single(t for r in rows if r["category"] in ("保险", "年检")
                          for t in _BRAND.findall(r["note"]))
        if primary and len({r["sp_no"] for r in rows if primary in r["note"]}) >= 2:
            brand = primary
            notes = " ".join(r["note"] for r in rows if primary in r["note"])
    color = _single(_COLOR.findall(notes))
    body = _single(_BODY.findall(notes))
    if brand and (body or color or sum(brand in r["note"] for r in rows) > 1):
        return (color or "") + brand + (body or "")
    return None


def brand_conflict(model, row):
    if not model or row["kind"] != "expense":
        return False
    expected = _single(_BRAND.findall(model))
    brands = set(_BRAND.findall(row["note"]))
    return bool(expected and brands and brands != {expected})


def _readings(rows):
    # 同一天出现不同读数、异常回退或不完整的公里数都交给人核对。
    days = defaultdict(set)
    for r in rows:
        km = r["odometer"]
        if km is not None and r["occurred_on"] and r["occurred_on"] <= today():
            if km != int(km) or not 0 < km <= 9999999:
                return None
            days[r["occurred_on"]].add(int(km))
    if not days or any(len(values) != 1 for values in days.values()):
        return None
    values = [min(days[d]) for d in sorted(days)]
    return values[-1] if values == sorted(values) else None


def _facts(rows):
    values = {"model": _model(rows), "odometer": _readings(rows)}
    for field, keys in _DATES.items():
        raw = [src._text(r["_fields"].get(k)) for r in rows for k in keys]
        # 不从支付日期、续保申请或去年的到期日推算新保期。
        dates = {src._day(t) for t in raw if re.fullmatch(r"\d{4}[-年/.]\d{1,2}[-月/.]\d{1,2}日?", t)}
        values[field] = _single(d for d in dates if d and d >= today())
    km = _single(src._number(src._pick(r["_fields"], "下次保养里程", "下次保养公里数")) for r in rows)
    if km and km == int(km) and (values["odometer"] or 0) < km <= 9999999:
        values["next_service_km"] = int(km)
    return {k: v for k, v in values.items() if v is not None}


def _near(a, b):
    return len(a) == len(b) and a[:2] == b[:2] and sum(x != y for x, y in zip(a, b)) == 1


def _reason(plate, rows, neighbors):
    notes = " ".join(r["note"] for r in rows)
    if _RISK.search(notes) or _SHARED.search(notes):
        return "涉及车辆权属、借用或多车费用，请先核对车辆归属"
    if not re.search(r"\d", plate) or any(x in plate for x in "IO"):
        return "车牌格式需核对"
    anchor = any(r["category"] in ("保险", "年检") for r in rows)
    if neighbors and not anchor:
        return "与另一个完整车牌仅差一位，请核对是否误填"
    direct = any(plate == src.normalize_plate(r["_fields"].get(k)) for k in src._PLATE_FIELDS for r in rows)
    if not (anchor or direct or len({r["applied_on"] for r in rows if r["applied_on"]}) >= 2):
        return "仅有一次文字提及，缺少可交叉核验的完整车牌"
    return ""


def _rows(db, *, lock=False):
    stmt = select(Approval).where(Approval.status == 2, src.candidate_filter()).order_by(Approval.sp_no)
    if lock:
        stmt = stmt.with_for_update(read=True).execution_options(populate_existing=True)
    rows = [item for a in db.scalars(stmt) if (item := src.parse(a, with_evidence=True))]
    return sorted(rows, key=lambda r: (r["occurred_on"] or date.min, r["sp_no"]), reverse=True)


def _load(db, *, lock=False):
    rows = _rows(db, lock=lock)
    fleet = {v.id: v for v in db.scalars(select(Vehicle).execution_options(populate_existing=True))}
    links = {l.sp_no: l for l in db.scalars(select(Link).execution_options(populate_existing=True))}
    events = {e.source_sp_no: e for e in db.scalars(select(Event).where(Event.source_sp_no.is_not(None)))}
    return rows, fleet, links, events


def _known(rows, fleet):
    return {v.plate for v in fleet.values()} | {p for r in rows for p in r["_plates"] if src.full_plate(p)}


def _candidates(rows, fleet, links, events):
    full = defaultdict(list)
    registered = {v.plate for v in fleet.values()}
    known = _known(rows, fleet)
    for row in rows:
        number, plate = row["sp_no"], row["plate"]
        if number in events or (number in links and (links[number].vehicle_id or links[number].keep_unassigned)):
            continue
        if src.full_plate(plate) and plate not in registered:
            full[plate].append(row)
    for plate, evidence in sorted(full.items()):
        nearby = {p for p in known if _near(p, plate)}
        if not _reason(plate, evidence, nearby):
            yield plate, evidence


def _register(db, values, rows, *, actor=None):
    meta = {"automatic": actor is None, "sources": sorted(r["sp_no"] for r in rows)}
    vehicle = Vehicle(**{"odometer": None, **values}, intake_data=meta)
    db.add(vehicle)
    db.flush()
    log_op(db, actor, "hr.vehicle.intake.create", "hr_vehicle", vehicle.id,
           after={"automatic": meta["automatic"], "fields": sorted(values), "source_count": len(rows)})
    return vehicle


def organize(db, p=None, *, dry_run=False):
    """Company-source job; HTTP callers must independently hold company-wide vehicle write rights."""
    if p is not None:
        svc.require(p, write=True, company=True)
    if not dry_run:
        svc.lock_fleet(db)
    rows, fleet, links, events = _load(db, lock=not dry_run)
    candidates = list(_candidates(rows, fleet, links, events))
    if dry_run:
        return {"eligible": len(candidates), "approved": len(rows)}
    added = set()
    for plate, evidence in candidates:
        # Resolve mileage against the entire chronology, including unique suffixes, below.
        facts = _facts(evidence)
        facts.pop("odometer", None)
        v = _register(db, {"plate": plate, **facts}, evidence)
        fleet[v.id] = v
        added.add(v.id)
    # Restore matches from current sources on every scan. A later ambiguous tail is no longer a match.
    index = report._plates(db, approved=rows, fleet={v.plate: v.id for v in fleet.values()})
    matched = defaultdict(list)
    for item in rows:
        n = item["sp_no"]
        if n in events or (n in links and (links[n].vehicle_id or links[n].keep_unassigned)):
            continue
        ident = index.get(item["plate"])
        if ident and not brand_conflict(fleet[ident].model, item):
            matched[ident].append(item)
    for ident, evidence in matched.items():
        v = fleet[ident]
        if not v.active or not (v.intake_data or {}).get("automatic"):
            continue
        exact = [r for r in evidence if r["plate"] == v.plate]
        if not exact:
            continue
        values = _facts(exact)
        values["odometer"] = _readings(evidence)
        if values.get("next_service_km", 0) <= (values.get("odometer") or v.odometer or 0):
            values.pop("next_service_km", None)
        protected = v.intake_data.get("edited_fields", [])
        filled = {k: val for k, val in values.items() if val is not None and k not in protected
                  and getattr(v, k) in ("", None)}
        if not filled:
            continue
        for field, value in filled.items():
            setattr(v, field, value)
        if ident not in added:
            v.revision += 1
        basis = [r["sp_no"] for r in evidence if r["plate"] == v.plate or r["odometer"] is not None]
        v.intake_data = {**v.intake_data, "last_evidence": basis}
        log_op(db, p.id if p else None, "hr.vehicle.intake.enrich", "hr_vehicle", ident,
               after={"fields": sorted(filled), "source_count": len(basis)})
    db.flush()
    return {"created": len(added), "approved": len(rows)}


def _bucket(item):
    plate = item["plate"]
    if plate:
        return ("plate" if src.full_plate(plate) else "suffix", plate)
    if item["plate_ambiguous"] or _SHARED.search(item["note"]):
        return "conflict", "/".join(item["_plates"]) or "多车"
    hint = _model([item])
    if hint:
        return "unknown", hint
    period = item["occurred_on"].strftime("%Y-%m") if item["occurred_on"] else "未填日期"
    return "unknown", period + " · " + item["category"]


def _keeper_hint(rows, keepers):
    # 申请人、驾驶人、使用人乃至车主，都不能替代明确填写的车辆责任人。
    names = {src._pick(r["_fields"], "车辆责任人", "车辆保管人", "车辆管理员") for r in rows} - {""}
    if len(names) != 1:
        return None
    return _single(k["id"] for k in keepers if k["name"] in names)


def review(db, p, *, created=0, lock=False):
    svc.require(p, write=True, company=True)
    rows, fleet, links, events = _load(db, lock=lock)
    people = report._scoped_people(db, p)
    keepers = svc.keeper_options(db, p)
    known = _known(rows, fleet)
    index = report._plates(db, approved=rows, fleet={v.plate: v.id for v in fleet.values()})
    profiles, pending = defaultdict(list), defaultdict(list)
    visible = {}
    shared = 0
    for item in rows:
        number = item["sp_no"]
        public = {k: v for k, v in item.items() if not k.startswith("_")}
        resolved = report._link(public, index, links.get(number), events.get(number), fleet, people)
        if not resolved:
            continue
        visible[number] = resolved
        if resolved["vehicle_id"]:
            profiles[resolved["vehicle_id"]].append(item)
        elif resolved["match"] == "shared":
            shared += 1
        elif resolved.get("vehicle_conflict"):
            pending["conflict", item["plate"]].append(item)
        else:
            pending[_bucket(item)].append(item)
    groups = []

    def group(kind, name, title, reason, evidence, *, candidates=(), vehicle=None, plate=""):
        candidates = sorted(candidates)
        values = _facts(evidence)
        if hint := _keeper_hint(evidence, keepers):
            values["keeper_id"] = hint
        missing = []
        if vehicle:
            missing = [label for key, label in _LABELS.items() if getattr(vehicle, key) in ("", None)]
            values = {k: v for k, v in values.items() if getattr(vehicle, k) in ("", None)}
        elif src.full_plate(plate):
            values["plate"] = plate
        key = kind + "-" + _digest(name)[:24]
        sources = [visible[r["sp_no"]] for r in evidence]
        meta = {"key": key, "kind": kind, "title": title, "reason": reason, "plate": plate,
                "candidate_ids": candidates, "vehicle_id": vehicle.id if vehicle else None,
                "missing": missing, "suggestions": values, "source_count": len(sources)}
        # 版本绑定操作人、原件、授权下的候选及档案版本。客户端没有写入未展示单据的授权。
        version = _digest([p.id, meta, [r["revision"] for r in sources],
                           [(v.id, v.revision) for v in sorted(fleet.values(), key=lambda x: x.id)
                            if not vehicle or v.id == vehicle.id]])
        groups.append({**meta, "sources": sources, "version": version})

    for v in sorted(fleet.values(), key=lambda x: x.plate):
        if not v.active or not (v.intake_data or profiles.get(v.id)):
            continue
        if not any(getattr(v, k) in ("", None) for k in _LABELS):
            continue
        items = profiles[v.id]
        reason = "已核对可关联的审批，只需补充缺少的资料。" if items else "原审批已变更或撤回，请核对现有车辆档案。"
        group("profile", v.id, f"{v.plate} · 补充档案", reason, items, vehicle=v, plate=v.plate)
    for (kind, name), items in sorted(pending.items(), key=lambda pair: pair[0], reverse=True):
        plate = items[0]["plate"]
        candidates = set()
        if kind == "plate":
            nearby = {p for p in known if _near(p, plate)}
            candidates = {v.id for v in fleet.values() if v.plate in nearby}
            reason = _reason(plate, items, nearby) or "已识别完整车牌，可运行小聚整理，或核对后直接建档。"
        elif kind == "suffix":
            candidates = {v.id for v in fleet.values() if v.plate.endswith(plate)}
            reason = "尾号不足四位或无法唯一匹配，请核对完整车牌。"
        elif kind == "conflict":
            candidates = {v.id for v in fleet.values() if v.plate in items[0]["_plates"]}
            if plate:
                names = _BRAND.findall(items[0]["note"])
                candidates.update(v.id for v in fleet.values() if any(t in v.model for t in names))
                reason = "车牌和审批事由中的品牌不一致，请核对原件后选择车辆。"
            else:
                reason = "涉及多辆车或车牌信息冲突。共用费用可保留在车队汇总，避免记到单车。"
        else:
            hint = _model(items)
            if hint:
                candidates = {v.id for v in fleet.values() if v.model and (hint in v.model or v.model in hint)}
            reason = "未填写完整车牌，请仅勾选能确认属于同一辆车的单据。"
        for start in range(0, len(items), 100):
            group(kind, [name, start], name + " · 核对归属", reason, items[start:start+100],
                  candidates=candidates, plate=plate)
    return {"created": created, "auto_total": sum(bool((v.intake_data or {}).get("automatic")) for v in fleet.values()),
            "linked": sum(map(len, profiles.values())), "unresolved": sum(map(len, pending.values())),
            "shared": shared, "groups": groups}


def confirm(db, p, body):
    svc.require(p, write=True, company=True)
    svc.lock_fleet(db)
    plan = review(db, p, lock=True)
    group = next((g for g in plan["groups"] if g["key"] == body.key), None)
    if not group or group["version"] != body.version:
        raise conflict("审批或车辆档案已变化，请刷新后核对")
    selected = set(body.source_numbers)
    available = {s["sp_no"]: s for s in group["sources"]}
    profile = group["kind"] == "profile"
    if len(selected) != len(body.source_numbers) or not selected <= available.keys():
        raise bad_request("请只选择这张核对卡内的审批，不能重复选择")
    if profile and (body.vehicle_id != group["vehicle_id"] or selected or body.keep_unassigned):
        raise bad_request("补充档案不能更换车辆或审批")
    if not profile and not selected:
        raise bad_request("请先选择要处理的审批")
    values = {k: v for k, v in body.fields.model_dump(exclude_none=True).items() if v != ""}
    keeper = values.get("keeper_id")
    if keeper and not any(k["id"] == keeper for k in svc.keeper_options(db, p)):
        raise bad_request("请在当前授权范围内选择在职责任人")
    vehicle = None
    if body.keep_unassigned:
        if body.vehicle_id or values:
            raise bad_request("保留为共用时不能同时指定车辆或修改档案")
    elif body.vehicle_id:
        vehicle = svc.vehicle(db, p, body.vehicle_id, lock=True)
        if "plate" in values or any(getattr(vehicle, field) not in ("", None) for field in values):
            raise conflict("仅可补充空白字段，已有资料请在档案中更正")
        if profile and not values:
            raise bad_request("请至少补充一项资料")
        if values:
            for field, value in values.items():
                setattr(vehicle, field, value)
            vehicle.revision += 1
    else:
        plate = svc.normalize_plate(values.get("plate", ""))
        if not svc.PLATE.fullmatch(plate):
            raise bad_request("请核对完整车牌")
        if db.scalar(select(Vehicle.id).where(Vehicle.plate == plate)):
            raise conflict("车牌已有档案，请选择已有车辆")
        vehicle = _register(db, {**values, "plate": plate}, [available[n] for n in selected], actor=p.id)
    target = vehicle.id if vehicle else None
    for number in sorted(selected):
        link = db.scalar(select(Link).where(Link.sp_no == number).with_for_update())
        if link is None:
            link = Link(sp_no=number)
            db.add(link)
        else:
            link.revision += 1
        link.handled_by = p.id
        link.vehicle_id = target
        link.keep_unassigned = body.keep_unassigned
    db.flush()
    log_op(db, p.id, "hr.vehicle.intake.confirm", "hr_vehicle", target,
           after={"version": body.version, "fields": sorted(values), "count": len(selected),
                  "keep_unassigned": body.keep_unassigned})
    return {"vehicle_id": target, "linked": len(selected) if target else 0,
            "kept": len(selected) if body.keep_unassigned else 0}
