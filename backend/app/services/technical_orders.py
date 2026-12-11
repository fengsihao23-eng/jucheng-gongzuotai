"""项目工单月度统计。全部时间按北京时间归月和计时。"""
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.deps import Principal
from app.core.permissions import TECHNICAL_DEPARTMENT
from app.core.response import bad_request
from app.core.timeutil import TZ, month_range, now
from app.models import SyncWecomApproval, SysUser
from app.services import dict_service
from app.services.technical_order_source import (
    ACTIVE_STATUSES, DETAIL_KEY, PROJECT_CATEGORIES, SERVICE_CONTENTS, TEMPLATE_NAME, order_type, service_dimensions,
)

RESPONSE_LIMIT = timedelta(hours=3)
COMPLETION_LIMIT = timedelta(hours=24)
START_OF_DAY = time(8, 30)
END_OF_DAY = time(18)


def response_deadline(submitted: datetime) -> datetime:
    submitted = submitted.astimezone(TZ)
    morning = datetime.combine(submitted.date(), START_OF_DAY, TZ)
    evening = datetime.combine(submitted.date(), END_OF_DAY, TZ)
    remaining = max(timedelta(0), evening - max(morning, submitted))
    if remaining >= RESPONSE_LIMIT:
        return max(morning, submitted) + RESPONSE_LIMIT
    return morning + timedelta(days=1) + RESPONSE_LIMIT - remaining


def _at(stamp: int | None) -> datetime | None:
    return datetime.fromtimestamp(stamp, TZ) if stamp else None


def _timing(at: datetime | None, due: datetime, as_of: datetime) -> str:
    if at is not None:
        return "on_time" if at <= due else "late"
    return "overdue" if as_of > due else "pending"


def order_owner(row: SyncWecomApproval) -> str:
    payload = row.detail or {}
    owner = (payload.get("fields") or {}).get("工单负责人") or ""
    return (payload.get(DETAIL_KEY) or {}).get("owner_id") or owner.partition(",")[0].strip()


def can_view_team(p: Principal) -> bool:
    return p.is_admin or p.can("technical_orders:team")


def lead_userid(db: Session) -> str | None:
    lead = dict_service.get(db, "technical_orders", "lead")
    return lead.get("userid") if isinstance(lead, dict) else None


def _item(row: SyncWecomApproval, names: dict[str, str], as_of: datetime) -> dict:
    payload = row.detail or {}
    detail = payload.get(DETAIL_KEY) or {}
    fields = payload.get("fields") or {}
    category, category_source = order_type(fields)
    project_category, service_content = service_dimensions(fields)
    submitted = row.apply_time.astimezone(TZ)
    accepted = _at(detail.get("accepted_at"))
    completed = _at(detail.get("completed_at"))
    transferred = _at(detail.get("transferred_at"))
    responded = min((at for at in (accepted, transferred) if at), default=None)
    response_due = response_deadline(submitted)
    completion_due = accepted + COMPLETION_LIMIT if accepted else None
    owner = order_owner(row)
    submitter = (row.applicant_userid or "").strip() or None
    if completed:
        stage = "completed"
    elif detail.get("has_handling") and detail.get("has_closing") and row.status == 1:
        stage = "in_progress" if accepted else "waiting"
    else:
        stage = "unverified"
    response = (_timing(responded, response_due, as_of)
                if responded or (detail.get("has_handling") and row.status == 1) else "unknown")
    completion = "not_started" if stage == "waiting" else "unknown"
    if completion_due and stage != "unverified":
        completion = _timing(completed, completion_due, as_of)
    return {
        "sp_no": row.sp_no,
        "subject": fields.get("工单主题") or TEMPLATE_NAME,
        "order_type": category,
        "order_type_source": category_source,
        "project_category": project_category,
        "service_content": service_content,
        "project": fields.get("其他（项目名称）") or fields.get("所属项目") or "",
        "urgency": fields.get("紧急程度") or "",
        "expected_completion": fields.get("期望完成时间") or "",
        "remarks": fields.get("备注") or "",
        "owner_id": owner,
        "owner_name": names.get(owner) or detail.get("owner_name") or owner or "未识别负责人",
        "submitter_id": submitter,
        "submitter_name": names.get(submitter) or submitter,
        "submitted_at": submitted,
        "accepted_at": accepted,
        "completed_at": completed,
        "transferred_at": transferred,
        "accepted_by": names.get(detail.get("handler_id")) or detail.get("handler_id"),
        "completed_by": names.get(detail.get("closer_id")) or detail.get("closer_id"),
        "response_due": response_due,
        "completion_due": completion_due,
        "response": response,
        "completion": completion,
        "stage": stage,
        "checked_at": detail.get("checked_at"),
    }


def _totals(submitted: list[dict], completed: int, carryover: int) -> dict:
    order_count = len(submitted)
    timely_response = sum(row["response"] == "on_time" for row in submitted)
    timely_completion = sum(row["completion"] == "on_time" for row in submitted)
    due_count = sum(row["completion"] in {"on_time", "late", "overdue"} for row in submitted)
    return {
        "order_count": order_count,
        "accepted_count": sum(row["accepted_at"] is not None for row in submitted),
        "submitted_completed_count": sum(row["completed_at"] is not None for row in submitted),
        "completed_count": completed,
        "carryover_completed_count": carryover,
        "timely_response_count": timely_response,
        "timely_completion_count": timely_completion,
        "due_count": due_count,
        "response_rate": timely_response / order_count if order_count else None,
        "completion_rate": timely_completion / due_count if due_count else None,
    }


def _type_counts() -> dict[str, int]:
    return {"order_count": 0, "accepted_count": 0, "completed_count": 0, "carryover_completed_count": 0}


def report(db: Session, principal: Principal, month: str | None, owner: str | None, stage: str | None,
           keyword: str | None, page: int, page_size: int, *, scope: str = "after_sales",
           basis: str = "submitted", sp_no: str | None = None, category: str | None = None,
           project_category: str | None = None, service_content: str | None = None,
           detail_subset: str | None = None, day: str | None = None, submitter: str | None = None) -> dict:
    as_of = now()
    month = month or as_of.strftime("%Y-%m")
    try:
        first, last = month_range(month)
        start = datetime.combine(first, time.min, TZ)
        end = datetime.combine(last + timedelta(days=1), time.min, TZ)
        detail_day = date.fromisoformat(day) if day else None
    except (ValueError, OverflowError):
        raise bad_request("请选择有效的统计月份和日期") from None
    if detail_day and not first <= detail_day <= last:
        raise bad_request("明细日期须在统计月份内")
    team_view = can_view_team(principal)
    department_view = principal.can("technical_orders:department")
    if not team_view:
        scope = ("after_sales" if scope == "after_sales" else "department") if department_view else "mine"
    approval = SyncWecomApproval
    completed_at = approval.detail[DETAIL_KEY]["completed_at"].as_integer()
    query = select(approval).where(
        approval.sp_name == TEMPLATE_NAME, approval.status.in_(ACTIVE_STATUSES),
        or_(and_(approval.apply_time >= start, approval.apply_time < end),
            and_(completed_at >= int(start.timestamp()), completed_at < int(end.timestamp()))),
    )
    users = db.scalars(select(SysUser).where(SysUser.is_deleted.is_(False))).unique().all()
    names = {u.wecom_userid: u.name for u in users}
    department_users = [u for u in users if u.department and u.department.name == TECHNICAL_DEPARTMENT]
    department_ids = {u.wecom_userid for u in department_users}
    roster = sorted((u for u in department_users if u.status == 1 and u.position == "售后工程师"), key=lambda u: u.name)
    roster_ids = {u.wecom_userid for u in roster}
    submitted = defaultdict(list)
    completed = defaultdict(int)
    carryover = defaultdict(int)
    items = []
    owners = {}
    submitters = {}
    breakdown = {}
    matrix = {}
    daily_submitted, daily_completed = Counter(), Counter()
    last_synced_at = None
    for row in db.scalars(query.order_by(approval.apply_time.desc(), approval.id.desc())):
        item = _item(row, names, as_of)
        key = item["owner_id"]
        if ((scope == "mine" and key != principal.user.wecom_userid)
                or (scope == "after_sales" and key not in roster_ids)
                or (scope == "department" and key not in department_ids)):
            continue
        applicant = item["submitter_id"]
        if scope == "after_sales" and applicant:
            submitters[applicant] = item["submitter_name"]
        if item["checked_at"] and (last_synced_at is None or item["checked_at"] > last_synced_at):
            last_synced_at = item["checked_at"]
        if submitter and applicant != submitter:
            continue
        owners[key] = item["owner_name"]
        submitted_here = start <= item["submitted_at"] < end
        completed_here = item["completed_at"] is not None and start <= item["completed_at"] < end
        bucket = breakdown.setdefault((key, item["order_type"]), {
            "owner_id": key, "owner_name": item["owner_name"], "order_type": item["order_type"],
            **_type_counts(),
        })
        cell = matrix.setdefault((key, item["service_content"], item["project_category"]), _type_counts())
        if submitted_here:
            submitted[key].append(item)
            daily_submitted[item["submitted_at"].date()] += 1
            for counts in (bucket, cell):
                counts["order_count"] += 1
                counts["accepted_count"] += item["accepted_at"] is not None
        if completed_here:
            completed[key] += 1
            carryover[key] += not submitted_here
            daily_completed[item["completed_at"].date()] += 1
            for counts in (bucket, cell):
                counts["completed_count"] += 1
                counts["carryover_completed_count"] += not submitted_here
        submitted_match = submitted_here and (detail_day is None or item["submitted_at"].date() == detail_day)
        completed_match = completed_here and (detail_day is None or item["completed_at"].date() == detail_day)
        if (basis != "completed" and submitted_match) or (basis != "submitted" and completed_match):
            items.append(item)
    assigned = [item for rows in submitted.values() for item in rows]
    after_sales = None
    if team_view or department_view:
        headcount = len(roster)
        order_count = sum(len(submitted[u.wecom_userid]) for u in roster)
        average = order_count / headcount if headcount else None
        people = []
        for user in roster:
            completed_count = completed[user.wecom_userid]
            people.append({"owner_id": user.wecom_userid, "owner_name": user.name,
                           **_totals(submitted[user.wecom_userid], completed_count, carryover[user.wecom_userid]),
                           "average_rate": completed_count / average if average else None})
        after_sales = {"headcount": headcount, "order_count": order_count, "average": average, "people": people,
                       "completed": sum(person["completed_count"] for person in people),
                       "carryover_completed": sum(person["carryover_completed_count"] for person in people)}

    term = (keyword or "").strip().casefold()
    if detail_subset == "accepted":
        items = [item for item in items if item["accepted_at"] and start <= item["submitted_at"] < end]
    elif detail_subset == "carryover":
        items = [item for item in items if item["completed_at"] and item["submitted_at"] < start <= item["completed_at"] < end]
    elif detail_subset == "pending":
        items = [item for item in items if item["stage"] in {"waiting", "in_progress"} and start <= item["submitted_at"] < end]
    if basis == "completed":
        items.sort(key=lambda item: item["completed_at"], reverse=True)
    filtered = [item for item in items if (owner is None or item["owner_id"] == owner)
                and (not stage or item["stage"] == stage)
                and (not sp_no or item["sp_no"] == sp_no)
                and (not category or item["order_type"] == category)
                and (not project_category or item["project_category"] == project_category)
                and (not service_content or item["service_content"] == service_content)
                and (not term or any(term in item[key].casefold() for key in (
                    "sp_no", "subject", "project", "order_type", "project_category", "service_content",
                )))]
    lead_name = names.get(lead_userid(db))
    matrix_owners = {**owners, **{u.wecom_userid: u.name for u in roster}} if scope == "after_sales" else owners
    status_counts = Counter(item["stage"] for item in assigned)
    last_active = max([as_of.date(), *daily_submitted, *daily_completed])
    days = (first + timedelta(days=offset) for offset in range((min(last, last_active) - first).days + 1))
    return {
        "month": month,
        "scope": scope,
        "basis": basis,
        "source_mode": settings.source_mode("wecom"),
        "last_synced_at": last_synced_at,
        "lead_name": lead_name,
        "totals": _totals(assigned, sum(completed.values()), sum(carryover.values())),
        "unverified_count": status_counts["unverified"],
        "status_counts": dict(status_counts),
        "daily_activity": [{"day": stamp.isoformat(), "submitted": daily_submitted[stamp], "completed": daily_completed[stamp]}
                           for stamp in days],
        "after_sales": after_sales,
        "type_breakdown": sorted(breakdown.values(), key=lambda row: (row["owner_name"], -row["completed_count"], row["order_type"])),
        "service_matrix": {
            "projects": PROJECT_CATEGORIES,
            "contents": SERVICE_CONTENTS,
            "people": [{"id": key, "name": name} for key, name in sorted(matrix_owners.items(), key=lambda item: (item[1], item[0]))],
            "cells": [{"owner_id": key, "service_content": content, "project_category": project, **counts}
                      for (key, content, project), counts in matrix.items()],
        },
        "order_types": sorted({row["order_type"] for row in breakdown.values()}),
        "owners": [{"id": key, "name": name} for key, name in sorted(owners.items(), key=lambda item: item[1])],
        "submitters": [{"id": key, "name": name} for key, name in sorted(submitters.items(), key=lambda item: (item[1], item[0]))],
        "total": len(filtered),
        "items": filtered[(page - 1) * page_size:page * page_size],
    }
