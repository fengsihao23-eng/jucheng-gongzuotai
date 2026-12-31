"""Excel download of the same patrol data displayed in the workbench."""
from datetime import datetime
from io import BytesIO

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from sqlalchemy import select
from app.core.timeutil import TZ, utcnow
from app.models import HikvisionIncident, SysUser
from app.services import hikvision_school_scope
from app.services.hikvision_school_rows import school_rows
from app.services.hikvision_monitor import (
    DEVICE_SUBTYPE_LABELS, DISPLAY_LABELS, LABELS, SOURCE_LABELS, clean_time, device_subtype,
    feed_map, incident_status, read_status, visible_incidents,
)

STATUS = {"offline": "离线", "unverified": "待复核", "recovered": "已恢复"}
FEED_STATUS = {"ok": "采集成功", "archive": "历史快照", "waiting": "等待接入",
               "failed": "采集失败", "stale": "等待更新"}
INCIDENT_HEADERS = ["类型", "数据来源", "状态", "名称", "所在区域", "资源编码", "IP 地址", "首次发现",
                    "最近离线", "平台采集时间", "发现批次", "下单状态", "接单状态", "恢复状态",
                    "接单人", "接单时间", "撤回状态", "持续时间"]
INCIDENT_WIDTHS = [15, 18, 13, 38, 38, 31, 21, 22, 22, 22, 15, 15, 15, 15, 18, 22, 15, 21]
EXCEL_ROWS = 1_048_576
SCHOOL_COLUMNS = (
    ("region", "所在区域", 16), ("school_name", "学校名称（底表）", 40), ("platform_name", "学校名称（平台）", 40),
    ("camera_ip", "摄像头IP", 19), ("recorder_ip", "录像机IP", 19), ("alarm_box_ip", "报警盒IP", 19),
    ("camera_status", "摄像头状态", 15), ("recorder_status", "录像机状态", 15), ("alarm_box_status", "报警盒状态", 15),
    ("offline_count", "离线数量", 13), ("recording_status", "录制状态", 14),
    ("found_at", "首次发现时间", 24), ("duration", "持续时间", 34),
)


def _sheet(workbook, title, headers, widths):
    sheet = workbook.create_sheet(title)
    sheet.freeze_panes = "A2"
    sheet.row_dimensions[1].height = 24
    cells = []
    for index, (header, width) in enumerate(zip(headers, widths), 1):
        sheet.column_dimensions[get_column_letter(index)].width = width
        cell = WriteOnlyCell(sheet, header)
        cell.font = Font(name="Microsoft YaHei", color="FFFFFF", bold=True)
        cell.fill = PatternFill("solid", fgColor="203761")
        cell.alignment = Alignment(vertical="center")
        cells.append(cell)
    sheet.append(cells)
    return sheet


def _append(sheet, values, *, wrap=False, duration_at=None):
    cells = []
    for value in values:
        if isinstance(value, datetime):
            cell = WriteOnlyCell(sheet, value.astimezone(TZ).replace(tzinfo=None))
            cell.number_format = "yyyy-mm-dd hh:mm:ss"
        elif isinstance(value, str):
            cell = WriteOnlyCell(sheet, ILLEGAL_CHARACTERS_RE.sub("", value))
            cell.data_type = "s"
        else:
            cell = WriteOnlyCell(sheet, value)
        if wrap:
            cell.alignment = Alignment(vertical="center", wrap_text=True)
        cells.append(cell)
    if duration_at:
        when = clean_time(duration_at).astimezone(TZ)
        cells[-1].comment = Comment(f"平台状态持续时长，采集于 {when:%Y-%m-%d %H:%M:%S}。", "巡检工作台")
    sheet.append(cells)


def _filter(sheet, columns, rows):
    sheet.auto_filter.ref = f"A1:{get_column_letter(columns)}{max(1, rows)}"


def _history_sheet(workbook, rows):
    headers = ["所在区域", "学校名称（底表）", "学校名称（平台）", "涉及设备", "首次发现时间",
               "恢复时间", "恢复方式", "下单状态", "接单状态", "恢复状态", "处理记录"]
    sheet = _sheet(workbook, "历史事件", headers, [16, 38, 38, 30, 23, 23, 15, 13, 13, 13, 52])
    sheet.freeze_panes = "D2"
    for number, row in enumerate(rows, 2):
        workflow = row["workflow"]
        process = "\n".join(f"{entry['at'].astimezone(TZ):%Y-%m-%d %H:%M:%S}  {entry['action']}  {entry['actor']}"
                            for entry in row["process"])
        lines = max(1 + row["affected"].count("\n"), len(row["process"]))
        sheet.row_dimensions[number].height = min(400, 17 * lines)
        _append(sheet, [row["region"], row["school_name"], row["platform_name"], row["affected"],
                        row["found_at"], row["recovered_at"], row["recovery_source"],
                        "已下单" if workflow["ordered"] else "未下单",
                        "已接单" if workflow["claimed"] else "未接单", "已恢复", process], wrap=True)
    _filter(sheet, len(headers), len(rows) + 1)


def _school_sheet(workbook, rows):
    keys, headers, widths = zip(*SCHOOL_COLUMNS)
    sheet = _sheet(workbook, "巡检明细", headers, widths)
    sheet.freeze_panes = "D2"
    for number, row in enumerate(rows, 2):
        lines = max(2, 1 + row["duration"].count("\n"))
        sheet.row_dimensions[number].height = 17 * lines
        _append(sheet, (row[key] for key in keys), wrap=True, duration_at=row["duration_at"])
    _filter(sheet, len(keys), len(rows) + 1)


def build_workbook(db, **filters):
    scope = hikvision_school_scope.current(db)
    feeds = feed_map(db) if scope else {}
    workbook = Workbook(write_only=True)
    details = school_rows(db, **filters)
    if filters.get("category") == "history" or filters.get("claim") == "recovered":
        _history_sheet(workbook, details)
    else:
        _school_sheet(workbook, details)
    health = _sheet(workbook, "巡检状态", ["类型", "采集结果", "本轮返回", "本轮离线", "未检测或未知",
                                           "最近尝试（北京时间）", "最近成功（北京时间）", "说明"],
                    [17, 17, 15, 15, 18, 27, 27, 55])
    current = _sheet(workbook, "当前离线", INCIDENT_HEADERS, INCIDENT_WIDTHS)
    history = _sheet(workbook, "离线历史", ["事件编号", *INCIDENT_HEADERS, "确认恢复"], [15, *INCIDENT_WIDTHS, 22])
    recording = _sheet(workbook, "未录制", ["监控点名称", "所在区域", "资源编码", "IP 地址",
                                              "状态", "录制状态", "平台巡检时间（北京时间）", "首次发现时间", "持续时间"],
                       [38, 38, 31, 21, 14, 14, 33, 24, 21])
    as_of = utcnow()
    for kind in LABELS:
        label = DISPLAY_LABELS[kind]
        data = read_status(feeds.get(kind), as_of)
        note = data["error"]
        if kind == "unrecorded" and not note and data["last_success"]:
            note = "在线状态为在线且录制状态为未录制"
        if data["state"] == "archive" and not note:
            note = "服务器采集待接入，显示最近导入结果"
        if scope and data["offline"] is not None and data["total"] is None and not note:
            note = "按已安装学校整理的离线数，巡检总数待下次成功采集"
        _append(health, (label, FEED_STATUS[data["state"]], data["total"], data["offline"], data["unknown"],
                         data["last_attempt"], data["last_success"], note))
    _filter(health, 8, 4)

    claimant_ids = {row.claimed_by_id for row in db.scalars(visible_incidents())
                    if row.claimed_by_id is not None}
    claimant_names = dict(db.execute(select(SysUser.id, SysUser.name).where(SysUser.id.in_(claimant_ids))).all()) if claimant_ids else {}
    current_rows = history_rows = part = 1
    query = visible_incidents().order_by(HikvisionIncident.found_at.desc(), HikvisionIncident.id.desc())
    for row in db.scalars(query.execution_options(yield_per=1000)):
        claim_active = row.claimed_at is not None and row.claim_withdrawn_at is None
        kind_label = DEVICE_SUBTYPE_LABELS[device_subtype(row.kind, row.name)]
        data = [kind_label, SOURCE_LABELS[row.kind], STATUS[incident_status(row, feeds.get(row.kind))],
                row.name, row.region, row.asset_code, row.ip, row.platform_changed_at, row.last_offline_at, row.platform_at,
                "首次巡检" if row.initial else "后续巡检",
                "已下单" if row.ordered_at else "未下单",
                "已接单" if claim_active else "未接单",
                "已恢复" if (row.recovered_at or row.recovery_confirmed_at) else "未恢复",
                claimant_names.get(row.claimed_by_id, ""), row.claimed_at,
                "已撤回" if row.claim_withdrawn_at else "未撤回", row.platform_duration]
        restored_at = row.recovery_confirmed_at or row.recovered_at
        if restored_at is None:
            _append(current, data)
            current_rows += 1
            continue
        if history_rows == EXCEL_ROWS:
            _filter(history, len(INCIDENT_HEADERS) + 2, history_rows)
            part += 1
            history = _sheet(workbook, f"离线历史 {part}", ["事件编号", *INCIDENT_HEADERS, "确认恢复"],
                             [15, *INCIDENT_WIDTHS, 22])
            history_rows = 1
        _append(history, (row.id, *data, restored_at))
        history_rows += 1
    _filter(current, len(INCIDENT_HEADERS), current_rows)
    _filter(history, len(INCIDENT_HEADERS) + 2, history_rows)
    records = feeds["unrecorded"].records if "unrecorded" in feeds else []
    for row in sorted(records, key=lambda r: (r["region"], r["name"], r["asset_code"])):
        _append(recording, (row["name"], row["region"], row["asset_code"], row["ip"],
                            "在线", "未录制", clean_time(row["platform_at"]),
                            clean_time(row.get("platform_changed_at")), row.get("platform_duration")))
    _filter(recording, 9, len(records) + 1)
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()
