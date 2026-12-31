"""Use the cached 「全量」I column as the sole school inclusion decision."""
from collections import defaultdict
from hashlib import sha256
from io import BytesIO
from ipaddress import IPv4Address
import re
from unicodedata import normalize
import uuid
from zipfile import ZipFile

from openpyxl import load_workbook

from app.core.response import bad_request
from app.core.timeutil import utcnow
from app.models import HikvisionSchoolScope
from app.services.xlsx_compat import repair_empty_fills

_DEVICE_SUFFIX = re.compile(
    r"(?:编码设备|摄[像象](?:头|枪|机)|摄枪|枪机|球机|录像机|录相机|报警盒子?|报警主机|"
    r"视频监控点|监控点|录像设备|ipc|nvr|正门|门口)$", re.I,
)
_CITY_PREFIX = re.compile(r"^(?:广东省?)?阳江市?")
_ENDPOINT_SEPARATOR = re.compile(r"[:/,，;；\s]")
IP_COLUMNS = ((10, "camera", "摄像头IP"), (11, "recorder", "录像机IP"), (12, "alarm_box", "报警盒IP"))


def _text(value):
    return "".join(normalize("NFKC", str(value or "")).split())


def _name(value):
    return _CITY_PREFIX.sub("", _text(value).casefold())


def _ip(value):
    candidate = _ENDPOINT_SEPARATOR.split(str(value or "").strip(), maxsplit=1)[0]
    try:
        return str(IPv4Address(candidate))
    except ValueError:
        return ""


def _decisions(identities, name, region, ip):
    name = _name(name)
    place = _name(str(region or "").rstrip("/").rsplit("/", 1)[-1])
    matches = [identities["names"].get(key) for key in {name, _DEVICE_SUFFIX.sub("", name), place} if key]
    matches.append(identities["ips"].get(_ip(ip)))
    return {value for value in matches if value is not None}


def allows(identities, kind, code, name, region, ip):
    decisions = _decisions(identities, name, region, ip)
    device_kind = "camera" if kind == "unrecorded" else kind
    by_code = identities["codes"].get(device_kind, {}).get(str(code).strip())
    if by_code is not None:
        decisions.add(by_code)
    return decisions == {True}


def allows_row(identities, row):
    return allows(identities, row.kind, row.asset_code, row.name, row.region, row.ip)


def parse_workbook(content):
    with ZipFile(BytesIO(content)) as archive:
        content = repair_empty_fills(archive, content)
    book = load_workbook(BytesIO(content), data_only=True, read_only=True, keep_links=False)
    try:
        if "全量" not in book:
            raise bad_request("学校台账缺少「全量」工作表")
        source = book["全量"].iter_rows(max_col=13, values_only=True)
        header = [_text(value) for value in next(source, (None,) * 13)]
        if not header[3].startswith("学校名称") or header[8] != "结果判定":
            raise bad_request("学校台账的「全量」D 列须为学校名称，I 列须为结果判定")
        names, ips = defaultdict(set), defaultdict(set)
        schools = []
        installed = 0
        for row in source:
            school = _name(row[3])
            if not school:
                continue
            allowed = _text(row[8]) == "已安装"
            installed += int(allowed)
            names[school].add(allowed)
            if header[6] == "其他名称" and (alias := _name(row[6])):
                names[alias].add(allowed)
            addresses = {}
            for column, kind, label in IP_COLUMNS:
                if header[column] == label and (address := _ip(row[column])):
                    ips[address].add(allowed)
                    addresses[kind] = address
            if allowed and addresses:
                schools.append({"name": str(row[3]).strip(), "region": _text(row[2]),
                                "alias": _text(row[6]) if header[6] == "其他名称" else "",
                                "ips": addresses})
        if not names:
            raise bad_request("学校台账没有可识别的学校")
        identities = {
            "schools": schools,
            "names": {name: values == {True} for name, values in names.items()},
            "ips": {address: values == {True} for address, values in ips.items()},
            "codes": {},
        }
        for kind, tab, column in (("camera", "摄像头数据", 8), ("encoder", "编码设备数据", 10)):
            if tab not in book:
                continue
            rows = book[tab].iter_rows(max_col=column + 1, values_only=True)
            header = [_text(value) for value in next(rows, (None,) * (column + 1))]
            if header[1:3] != ["所在区域", "IP地址"] or header[column] != "资源编码":
                continue
            codes = defaultdict(set)
            for row in rows:
                code = str(row[column] or "").strip()
                if code and code.casefold() not in {"--", "-", "#n/a", "none", "无"}:
                    codes[code].update(_decisions(identities, *row[:3]))
            identities["codes"][kind] = {code: values == {True} for code, values in codes.items() if values}
        return installed, identities
    finally:
        book.close()


def current(db, *, reload=False):
    return db.get(HikvisionSchoolScope, 1, populate_existing=reload)


def publish(db, content, file_name, revision):
    # Let uploads continue with the previous valid scope while reading the workbook.
    from app.services import hikvision_monitor as monitor

    installed, identities = parse_workbook(content)
    monitor._lock(db)
    scope = current(db, reload=True)
    if scope is not None and scope.revision == revision and "schools" in scope.identities:
        return scope, False
    # Adding the original school names and typed IPs to an existing cache must
    # not reset the last successful feed or the notification watermark.
    if scope is not None and scope.revision == revision:
        scope.identities = {**scope.identities, "schools": identities["schools"]}
        return scope, True
    scope_changed = scope is None or any(scope.identities.get(k) != identities[k] for k in ("names", "ips", "codes"))
    if scope is None:
        scope = HikvisionSchoolScope(id=1)
        db.add(scope)
    scope.revision, scope.file_name, scope.synced_at = revision, file_name[:300], utcnow()
    scope.installed, scope.identities = installed, identities
    if scope_changed:
        monitor.reconcile_school_scope(db, identities)
    return scope, True


def bootstrap(db, content):
    """Bootstrap from the same file already verified by the company drive sync."""
    from app.services import arrears_ledger_source as source

    ledger = source._load_source(db)
    if (not ledger or not ledger.revision or not ledger.active_file_name
            or (ledger.summary or {}).get("digest") != sha256(content).hexdigest()[:16]
            or not ledger.files or ledger.active_file_id != ledger.files[0]["file_id"]):
        raise bad_request("学校台账原件与企业微盘当前生效版本不一致")
    return publish(db, content, ledger.active_file_name, ledger.revision)


def refresh(db):
    """Read the configured company drive directory without depending on arrears amounts."""
    from app.services import arrears_ledger_source as source, wecom_authorization
    from app.services import wecom_cli_service as cli

    ledger = source._load_source(db)
    config = ledger.config if ledger else {}
    if not config or not config.get("enabled", True) or not (config.get("space_keywords") or config.get("keywords")):
        return {"changed": False, "message": "学校台账来源未启用"}
    connection = wecom_authorization.global_binding(db)
    reader, binding_id = connection.get("reader_id"), connection.get("binding_id")
    if not reader or not binding_id:
        raise cli.connection_error("unbound")
    binding = cli._owned(reader, binding_id)
    request = uuid.uuid4().hex
    fetch = source._cli_fetch(reader, binding["binding_id"], request)
    files = source.discover_files(fetch, config)
    if not files:
        return {"changed": False, "message": "企业微盘未找到学校台账"}
    latest = files[0]
    revision = f"{latest['file_id']}:{latest['update_time']}"
    previous = current(db)
    if previous is not None and previous.revision == revision and "schools" in previous.identities:
        return {"changed": False, "message": "学校台账已是最新一期"}
    content = source._download(fetch, reader, request, latest["file_id"])
    scope, changed = publish(db, content, latest["file_name"], revision)
    return {"changed": changed, "rows": scope.installed, "message": "已核对最新的学校结果判定"}
