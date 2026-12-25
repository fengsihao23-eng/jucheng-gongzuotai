"""用本轮回复与已渲染的报表生成 Office 原件，保留数据类型，不执行输入中的公式。

提供统一办公文件模型封装 `generate_unified_office(format, title, ...)`，
支持 docx / xlsx / pptx / pdf 四格式高质量生成与会话工作区安全落盘。
"""
from __future__ import annotations

from datetime import date
import io
import math
import os
import re
from pathlib import Path

from app.core.response import bad_request

NAVY = "1B3275"
NAVY_DARK = "0F2747"
TEAL = "087970"
TEAL_PALE = "E8F7F4"
BLUE_PALE = "EFF3FA"
TOTAL_BG = "D9E5F5"
BORDER_COLOR = "D5E0EC"
INK = "243047"
MUTED = "52667D"
RED_BG = "FDEEEC"
RED_FG = "B42318"
AMBER_BG = "FEF6E7"
AMBER_FG = "B54708"
GREEN_BG = "E9F8F1"
GREEN_FG = "0E7C5B"

# 跳过合计行的列名语义（编号、顺序、年份、百分比、单价、排名等不适合求和）
_NON_SUMMABLE_HEADER_RE = re.compile(
    r"编号|序号|顺序|顺位|排序|位次|优先级|代码|编码|单号|工号|行号|账号|手机|电话|邮编|"
    r"年份|年度|月份|日期|时间|年龄|周期|天数|"
    r"率|占比|比例|百分比|进度|折扣|系数|权重|增速|同比|环比|%|％|"
    r"单价|均价|平均|均值|排名|名次|等级|评分|星级|"
    r"(?:^|[_\s(（])(?:id|no|code|seq|index|order|priority|year|month|date|rate|ratio|pct|percent|rank|price)(?:$|[_\s)）])",
    re.IGNORECASE,
)

# 异常 / 预警状态高亮（显式排除“无逾期 / 未逾期 / 零风险”等正向否定表达）
_ALERT_HIGH_RE = re.compile(
    r"(?<!无)(?<!未)(?<!零)(?<!0\s)(?:逾期|超期|高风险|严重|受阻|已退回|已拒绝|失败|异常|违约|欠款|红灯|驳回)"
)
_ALERT_WARN_RE = re.compile(
    r"(?<!无)(?<!未)(?<!零)(?:预警|中风险|临期|待核实|待处理|延迟|滞后|超时|未反馈|黄灯|偏低|关注)"
)


def _clean(value) -> str:
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(value if value is not None else ""))


def _redact(value: str) -> str:
    try:
        from app.services.xiaoju_tools import redact
        return redact(value)
    except Exception:
        return value


def _chart_kind(art, rows):
    """非有效占比的系列与页面一致，改作柱状对比。"""
    if art.get("type") != "chart" or not rows:
        return None
    kind = art.get("chartType", "bar")
    values = [v for row in rows for v in row[1:]]
    if kind == "pie" and (len(art["series"]) != 1 or not all(
            isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 for v in values) or not any(values)):
        return "bar"
    return kind


def _grids(artifacts):
    for art in artifacts or []:
        if not isinstance(art, dict):
            continue
        if art.get("type") == "table":
            columns = art.get("columns") or []
            if not columns:
                continue
            rows = [[r.get(c["key"], "") for c in columns] for r in (art.get("rows") or [])]
            yield art, [c["title"] for c in columns], rows
        elif art.get("type") == "chart":
            series = art.get("series") or []
            cats = art.get("categories") or []
            if not series or not cats:
                continue
            unit = "（" + art["unit"] + "）" if art.get("unit") else ""
            rows = [[name, *[s["data"][i] if i < len(s["data"]) else None for s in series]]
                    for i, name in enumerate(cats)]
            yield art, ["类别", *[s["name"] + unit for s in series]], rows


def _excel_number(value) -> bool:
    """Excel 仅保证 15 位有效数字。超过范围的原数按文本保存，避免编号或金额被改写。"""
    if isinstance(value, bool):
        return True
    if isinstance(value, int):
        return abs(value) < 10**15
    if isinstance(value, float):
        if not math.isfinite(value):
            raise bad_request("报告含非有限数值，请修正后重新导出")
        return value == 0 or (1e-307 <= abs(value) < 1e308 and float(format(value, ".15g")) == value)
    return False


def _is_summable_number(value) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and _excel_number(value)


def _column_sum_plan(header_name: str, values: list) -> tuple[bool, str]:
    """判定某列是否应由服务端生成安全 =SUM(...) 合计公式，并返回合适的千分位数字格式。

    安全与精度原则：
    1. 跳过百分比/编号/年份/单价/排名等无求和意义的列；
    2. 仅当该列至少存在 1 个有效数字、且不存在混杂的非空文本（防止超精度文本或说明文字被 SUM 静默忽略导致少算）时生成合计。
    """
    if not values or _NON_SUMMABLE_HEADER_RE.search(_clean(header_name)):
        return False, ""
    nums: list[int | float] = []
    for v in values:
        if v is None or v == "":
            continue
        if not _is_summable_number(v):
            return False, ""
        nums.append(v)
    if not nums:
        return False, ""
    all_ints = all(isinstance(v, int) or (isinstance(v, float) and v.is_integer()) for v in nums)
    if all_ints:
        return True, "#,##0"
    # 若含极小值（如 0.004）或超过 2 位有效小数，保留更多小数位以免千分位格式化隐藏精度
    needs_more_decimals = any(round(float(v), 2) != float(v) for v in nums)
    return True, "#,##0.####" if needs_more_decimals else "#,##0.00"


def _alert_level(text: str) -> str | None:
    if not text or len(text) > 120:
        return None
    if _ALERT_HIGH_RE.search(text):
        return "high"
    if _ALERT_WARN_RE.search(text):
        return "warn"
    return None


def _excel_chart(sheet, kind, headers, rows, title):
    from openpyxl.chart import BarChart, DoughnutChart, LineChart, Reference
    from openpyxl.utils import get_column_letter

    if kind == "pie":
        plot = DoughnutChart()
    elif kind == "line":
        plot = LineChart()
    else:
        plot = BarChart()
        plot.type = "bar" if kind == "horizontal_bar" else "col"
    plot.title = _clean(title)
    plot.legend.position = "b"
    plot.width, plot.height = 18, 10
    end = len(rows) + 1
    plot.add_data(Reference(sheet, min_row=1, max_row=end, min_col=2, max_col=len(headers)), titles_from_data=True)
    plot.set_categories(Reference(sheet, min_row=2, max_row=end, min_col=1))
    sheet.add_chart(plot, get_column_letter(len(headers) + 2) + "2")


def _build_executive_summary_sheet(book, report_title: str, sheet_metas: list[dict], kpi_rows: list[dict], notes: list[list]):
    """在工作簿最前面生成精美的「核心经营摘要」封面 Sheet（KPI 卡片表 + Sheet 目录超链接导航）。"""
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    ws = book.create_sheet("核心经营摘要", 0)
    ws.sheet_view.showGridLines = False
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0

    thin = Side(style="thin", color=BORDER_COLOR)
    cell_border = Border(left=thin, right=thin, top=thin, bottom=thin)
    navy_fill = PatternFill("solid", fgColor=NAVY_DARK)
    sub_fill = PatternFill("solid", fgColor=BLUE_PALE)
    sec_fill = PatternFill("solid", fgColor=TEAL_PALE)
    header_fill = PatternFill("solid", fgColor=NAVY)
    zebra_fill = PatternFill("solid", fgColor="F7FAFD")
    white_fill = PatternFill("solid", fgColor="FFFFFF")

    # 顶部高管标题 Banner
    ws.merge_cells("A1:F1")
    banner = ws["A1"]
    banner.value = _clean(report_title) or "经营数据摘要报告"
    banner.data_type = "s"
    banner.font = Font(name="微软雅黑", size=16, bold=True, color="FFFFFF")
    banner.fill = navy_fill
    banner.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 38

    ws.merge_cells("A2:F2")
    sub = ws["A2"]
    sub.value = (
        f"聚成数智 / 小聚  ·  工作簿汇总：{len(sheet_metas)} 张数据表"
        + (f" · {len(kpi_rows)} 项核心指标" if kpi_rows else "")
        + f"  ·  生成日期：{date.today().isoformat()}"
    )
    sub.data_type = "s"
    sub.font = Font(name="微软雅黑", size=10, color=MUTED)
    sub.fill = sub_fill
    sub.alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[2].height = 24

    row_cursor = 4

    def write_section_title(text: str):
        nonlocal row_cursor
        ws.merge_cells(start_row=row_cursor, start_column=1, end_row=row_cursor, end_column=6)
        c = ws.cell(row_cursor, 1)
        c.value = text
        c.data_type = "s"
        c.font = Font(name="微软雅黑", size=12, bold=True, color=TEAL)
        c.fill = sec_fill
        c.alignment = Alignment(horizontal="left", vertical="center", indent=1)
        ws.row_dimensions[row_cursor].height = 26
        row_cursor += 1

    # 1. 核心 KPI 卡片指标表
    if kpi_rows:
        write_section_title("一、核心业绩指标（KPI）")
        kpi_headers = ["序号", "来源工作表", "指标名称", "指标数值", "状态标示", "备注说明"]
        for col_i, h in enumerate(kpi_headers, 1):
            cell = ws.cell(row_cursor, col_i)
            cell.value = h
            cell.data_type = "s"
            cell.font = Font(name="微软雅黑", size=10.5, bold=True, color="FFFFFF")
            cell.fill = header_fill
            cell.alignment = Alignment(horizontal="center" if col_i in (1, 5) else "left", vertical="center")
            cell.border = cell_border
        ws.row_dimensions[row_cursor].height = 25
        row_cursor += 1

        tone_styles = {
            "up": (GREEN_BG, GREEN_FG, "向好"),
            "success": (GREEN_BG, GREEN_FG, "正常"),
            "warn": (AMBER_BG, AMBER_FG, "关注"),
            "warning": (AMBER_BG, AMBER_FG, "关注"),
            "down": (RED_BG, RED_FG, "预警"),
            "danger": (RED_BG, RED_FG, "预警"),
        }
        for idx, kpi in enumerate(kpi_rows, 1):
            tone = str(kpi.get("tone") or "default").lower()
            t_bg, t_fg, t_label = tone_styles.get(tone, (BLUE_PALE, NAVY, "常规"))
            row_fill = zebra_fill if idx % 2 == 0 else white_fill
            vals = [idx, kpi["sheet"], kpi["label"], kpi["value"], t_label, kpi.get("note", "")]
            for col_i, val in enumerate(vals, 1):
                cell = ws.cell(row_cursor, col_i)
                if isinstance(val, int):
                    cell.value = val
                else:
                    cell.value = _clean(val)
                    cell.data_type = "s"
                cell.border = cell_border
                if col_i == 4:
                    cell.fill = PatternFill("solid", fgColor=t_bg)
                    cell.font = Font(name="微软雅黑", size=12, bold=True, color=t_fg)
                    cell.alignment = Alignment(horizontal="right", vertical="center")
                elif col_i == 5:
                    cell.fill = PatternFill("solid", fgColor=t_bg)
                    cell.font = Font(name="微软雅黑", size=10, bold=True, color=t_fg)
                    cell.alignment = Alignment(horizontal="center", vertical="center")
                else:
                    cell.fill = row_fill
                    cell.font = Font(name="微软雅黑", size=10.5, bold=(col_i == 3), color=INK)
                    cell.alignment = Alignment(horizontal="center" if col_i == 1 else "left", vertical="center", wrap_text=True)
            ws.row_dimensions[row_cursor].height = 24
            row_cursor += 1
        row_cursor += 1

    # 2. 各工作表目录导航（附内部可点击跳转链接）
    write_section_title("二、工作表目录导航（点击工作表名跳转）" if kpi_rows else "一、工作表目录导航（点击工作表名跳转）")
    nav_headers = ["序号", "工作表名称", "报表标题", "数据行数", "统计图形 / 合计", "说明与单位"]
    for col_i, h in enumerate(nav_headers, 1):
        cell = ws.cell(row_cursor, col_i)
        cell.value = h
        cell.data_type = "s"
        cell.font = Font(name="微软雅黑", size=10.5, bold=True, color="FFFFFF")
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center" if col_i in (1, 4, 5) else "left", vertical="center")
        cell.border = cell_border
    ws.row_dimensions[row_cursor].height = 25
    row_cursor += 1

    for idx, meta in enumerate(sheet_metas, 1):
        row_fill = zebra_fill if idx % 2 == 0 else white_fill
        features = []
        if meta["has_chart"]:
            features.append("原生图表")
        if meta["has_total"]:
            features.append("SUM合计")
        feature_str = " + ".join(features) if features else "明细表"
        desc_parts = [p for p in (meta.get("subtitle"), f"单位：{meta['unit']}" if meta.get("unit") else "") if p]
        vals = [idx, meta["sheet_name"], meta["title"], meta["row_count"], feature_str, " · ".join(desc_parts)]
        for col_i, val in enumerate(vals, 1):
            cell = ws.cell(row_cursor, col_i)
            if isinstance(val, int):
                cell.value = val
                cell.number_format = "#,##0"
            else:
                cell.value = _clean(val)
                cell.data_type = "s"
            cell.fill = row_fill
            cell.border = cell_border
            if col_i == 2:
                safe_sheet_ref = meta["sheet_name"].replace("'", "''")
                cell.hyperlink = f"#'{safe_sheet_ref}'!A1"
                cell.font = Font(name="微软雅黑", size=10.5, bold=True, color=TEAL, underline="single")
                cell.alignment = Alignment(horizontal="left", vertical="center")
            else:
                cell.font = Font(name="微软雅黑", size=10.5, color=INK)
                cell.alignment = Alignment(horizontal="center" if col_i in (1, 4, 5) else "left", vertical="center", wrap_text=True)
        ws.row_dimensions[row_cursor].height = 24
        row_cursor += 1

    # 3. 报表口径与补充说明
    extra_notes = [n for n in notes if n[1] not in {"标题"}]
    if extra_notes:
        row_cursor += 1
        write_section_title("三、报表说明与口径备注" if kpi_rows else "二、报表说明与口径备注")
        for idx, (sheet_name, label, content) in enumerate(extra_notes, 1):
            row_fill = zebra_fill if idx % 2 == 0 else white_fill
            ws.merge_cells(start_row=row_cursor, start_column=3, end_row=row_cursor, end_column=6)
            for col_i, val in ((1, sheet_name), (2, label), (3, content)):
                cell = ws.cell(row_cursor, col_i)
                cell.value = _clean(val)
                cell.data_type = "s"
                cell.fill = row_fill
                cell.border = cell_border
                cell.font = Font(name="微软雅黑", size=10, bold=(col_i == 2), color=INK)
                cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
            for col_i in (4, 5, 6):
                c = ws.cell(row_cursor, col_i)
                c.fill = row_fill
                c.border = cell_border
            ws.row_dimensions[row_cursor].height = 22
            row_cursor += 1

    # 合理固定封面列宽
    for col_i, width in enumerate((8, 26, 26, 18, 18, 36), 1):
        ws.column_dimensions[get_column_letter(col_i)].width = width
    return ws


def _xlsx(artifacts, out, *, title: str = "", include_summary: bool = True):
    """生成专业级 Excel 工作簿：
    - 保留全部外部字符串型用户输入为纯文本（绝不执行用户输入公式）；
    - 自动在可汇总数值列底部追加服务端生成的安全 `=SUM(...)` 合计行与千分位格式；
    - 对逾期/受阻/超期/高风险等预警值应用柔和红/琥珀条件样式高亮；
    - 当存在 KPI 摘要或 2 张以上数据表且 `include_summary=True` 时，在工作簿最前面生成「核心经营摘要」Sheet。
    """
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    book = Workbook()
    book.remove(book.active)

    thin_side = Side(style="thin", color=BORDER_COLOR)
    navy_thin = Side(style="thin", color=NAVY)
    navy_double = Side(style="double", color=NAVY)
    data_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)
    total_border = Border(left=thin_side, right=thin_side, top=navy_thin, bottom=navy_double)
    total_fill = PatternFill("solid", fgColor=TOTAL_BG)
    high_fill = PatternFill("solid", fgColor=RED_BG)
    warn_fill = PatternFill("solid", fgColor=AMBER_BG)

    def add_sheet(name, header, rows, *, enable_totals: bool = True, enable_alerts: bool = True):
        sheet = book.create_sheet(name)
        sheet.freeze_panes = "A2"
        sheet.sheet_view.showGridLines = False
        sheet.sheet_properties.pageSetUpPr.fitToPage = True
        sheet.page_setup.orientation = sheet.ORIENTATION_LANDSCAPE
        sheet.page_setup.paperSize = sheet.PAPERSIZE_A4
        sheet.page_setup.fitToWidth, sheet.page_setup.fitToHeight = 1, 0
        sheet.print_title_rows = "1:1"
        widths = [12] * len(header)

        # 预分析每一列的合计与千分位格式计划
        col_plans: list[tuple[bool, str]] = []
        if enable_totals and rows:
            for col_idx, col_title in enumerate(header):
                col_vals = [r[col_idx] if col_idx < len(r) else None for r in rows]
                col_plans.append(_column_sum_plan(col_title, col_vals))
        else:
            col_plans = [(False, "")] * len(header)

        for i, row in enumerate([header, *rows], 1):
            is_header = i == 1
            for j, value in enumerate(row, 1):
                text = _clean(value)
                cell = sheet.cell(i, j)
                is_num = False
                if not is_header and _excel_number(value):
                    cell.value = value
                    is_num = not isinstance(value, bool)
                    if j - 1 < len(col_plans) and col_plans[j - 1][0] and col_plans[j - 1][1]:
                        cell.number_format = col_plans[j - 1][1]
                elif text:
                    cell.value = text
                    cell.data_type = "s"  # 铁律：外部字符串型输入强制纯文本，绝不执行公式

                # 条件样式：异常/预警单元格高亮
                alert = _alert_level(text) if (enable_alerts and not is_header and not is_num and text) else None
                if is_header:
                    cell.fill = PatternFill("solid", fgColor=NAVY)
                    cell.font = Font(name="微软雅黑", size=11, bold=True, color="FFFFFF")
                    cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
                elif alert == "high":
                    cell.fill = high_fill
                    cell.font = Font(name="微软雅黑", size=11, bold=True, color=RED_FG)
                    cell.alignment = Alignment(vertical="center", wrap_text=True)
                elif alert == "warn":
                    cell.fill = warn_fill
                    cell.font = Font(name="微软雅黑", size=11, bold=True, color=AMBER_FG)
                    cell.alignment = Alignment(vertical="center", wrap_text=True)
                else:
                    cell.fill = PatternFill("solid", fgColor=BLUE_PALE if i % 2 else "FFFFFF")
                    cell.font = Font(name="微软雅黑", size=11, bold=False, color=INK)
                    cell.alignment = Alignment(
                        horizontal="right" if is_num else "left",
                        vertical="center",
                        wrap_text=True,
                    )
                cell.border = data_border
                widths[j - 1] = min(52, max(widths[j - 1], len(text) * 1.85 + 4))

        data_end_row = len(rows) + 1
        has_total_row = False
        if enable_totals and rows and any(plan[0] for plan in col_plans):
            has_total_row = True
            total_row = data_end_row + 1
            # 找第一个非求和列放置“合计”标签
            label_col = next((idx + 1 for idx, (ok_sum, _) in enumerate(col_plans) if not ok_sum), None)
            for j in range(1, len(header) + 1):
                cell = sheet.cell(total_row, j)
                ok_sum, num_fmt = col_plans[j - 1]
                col_letter = get_column_letter(j)
                if ok_sum:
                    # 仅服务端生成受控 =SUM(...) 公式
                    cell.value = f"=SUM({col_letter}2:{col_letter}{data_end_row})"
                    cell.number_format = num_fmt or "#,##0.00"
                    cell.alignment = Alignment(horizontal="right", vertical="center")
                elif j == label_col:
                    cell.value = "合计"
                    cell.data_type = "s"
                    cell.alignment = Alignment(horizontal="left", vertical="center")
                else:
                    cell.value = ""
                    cell.data_type = "s"
                    cell.alignment = Alignment(horizontal="left", vertical="center")
                cell.fill = total_fill
                cell.font = Font(name="微软雅黑", size=11, bold=True, color=NAVY_DARK)
                cell.border = total_border
                widths[j - 1] = min(52, max(widths[j - 1], 14))
            sheet.row_dimensions[total_row].height = 26

        for j, width in enumerate(widths, 1):
            sheet.column_dimensions[get_column_letter(j)].width = width
        sheet.row_dimensions[1].height = 27
        # 筛选区域仅覆盖表头与数据行，不把合计行混入筛选排序
        last_col_letter = get_column_letter(max(1, len(header)))
        sheet.auto_filter.ref = f"A1:{last_col_letter}{data_end_row}"
        return sheet, has_total_row

    notes: list[list] = []
    kpi_rows: list[dict] = []
    sheet_metas: list[dict] = []

    for n, (art, header, rows) in enumerate(_grids(artifacts), 1):
        art_title = _clean(art.get("title") or f"数据表 {n}")
        name = re.sub(r"[:\\/?*\[\]]", " ", art_title).strip(" '") or f"表{n}"
        sheet_title = f"{n} {name}"[:31].rstrip(" '")
        sheet, has_total = add_sheet(sheet_title, header, rows)

        for label, value in (("标题", art_title), ("说明", art.get("subtitle")), ("单位", art.get("unit"))):
            if value:
                notes.append([sheet.title, label, value])
        for k in art.get("kpis") or []:
            if isinstance(k, dict) and k.get("label") and k.get("value") is not None:
                notes.append([sheet.title, k["label"], k["value"]])
                kpi_rows.append({
                    "sheet": sheet.title,
                    "label": _clean(k["label"]),
                    "value": _clean(k["value"]),
                    "tone": k.get("tone") or "default",
                    "note": _clean(k.get("note") or ""),
                })

        kind = _chart_kind(art, rows)
        has_chart = False
        if kind:
            # 不能把 Excel 会按文本存储的数字画成 0。
            if all(v in ("", None) or _excel_number(v) for row in rows for v in row[1:]):
                _excel_chart(sheet, kind, header, rows, art_title)
                has_chart = True
            else:
                notes.append([sheet.title, "精度提示", "包含超出 Excel 数值精度的数据，已保留原文并省略图形。"])

        sheet_metas.append({
            "sheet_name": sheet.title,
            "title": art_title,
            "subtitle": _clean(art.get("subtitle") or ""),
            "unit": _clean(art.get("unit") or ""),
            "row_count": len(rows),
            "has_chart": has_chart,
            "has_total": has_total,
        })

    if not book.worksheets:
        raise bad_request("请先生成结构化报表或图表，再导出 Excel")

    if include_summary and (bool(kpi_rows) or len(sheet_metas) >= 2):
        _build_executive_summary_sheet(book, title or "核心经营摘要", sheet_metas, kpi_rows, notes)
    elif notes:
        add_sheet("报表说明", ["工作表", "项目", "内容"], notes, enable_totals=False, enable_alerts=False)

    book.save(out)


def _word_chart(doc, kind, header, rows, index):
    """用 OOXML 原生图表保存静态系列，不创建外部工作簿链接。"""
    from docx.opc.constants import RELATIONSHIP_TYPE as RT, CONTENT_TYPE as CT
    from docx.opc.packuri import PackURI
    from docx.opc.part import Part
    from docx.oxml import parse_xml
    from lxml import etree
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE

    data = CategoryChartData()
    data.categories = [_clean(row[0]) for row in rows]
    for j, name in enumerate(header[1:], 1):
        data.add_series(_clean(name), [row[j] for row in rows])
    typ = {"line": XL_CHART_TYPE.LINE_MARKERS, "horizontal_bar": XL_CHART_TYPE.BAR_CLUSTERED,
           "pie": XL_CHART_TYPE.DOUGHNUT}.get(kind, XL_CHART_TYPE.COLUMN_CLUSTERED)
    chart = etree.fromstring(data.xml_bytes(typ))
    ns = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"
    diagram = chart.find(ns + "chart")
    if diagram.find(ns + "legend") is None:
        legend = etree.Element(ns + "legend")
        etree.SubElement(legend, ns + "legendPos", val="b")
        diagram.find(ns + "plotArea").addnext(legend)
    for node in chart.iter("{http://schemas.openxmlformats.org/drawingml/2006/main}defRPr"):
        node.set("sz", "1050")
    part = Part(PackURI(f"/word/charts/chart{index}.xml"), CT.DML_CHART, etree.tostring(chart, encoding="utf-8"), doc.part.package)
    rid = doc.part.relate_to(part, RT.CHART)
    drawing = parse_xml(f"""<w:drawing xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
        xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
        xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart"
        xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
        <wp:inline><wp:extent cx="5400000" cy="2900000"/><wp:docPr id="{index}" name="图表 {index}"/>
        <a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/chart">
        <c:chart r:id="{rid}"/></a:graphicData></a:graphic></wp:inline></w:drawing>""")
    paragraph = doc.add_paragraph()
    paragraph.paragraph_format.keep_with_next = True
    paragraph.add_run()._r.append(drawing)


def _docx(title, text, artifacts, out, *, subtitle: str = "", sections=None, refs=None, kpis=None):
    from docx import Document
    from docx.opc.constants import RELATIONSHIP_TYPE as RT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Pt, RGBColor

    doc = Document()
    for style in ("Normal", "Title", "Heading 1", "Heading 2", "Heading 3"):
        fmt = doc.styles[style]
        fmt.font.name = "微软雅黑"
        fmt.element.rPr.rFonts.set(qn("w:eastAsia"), "微软雅黑")
        fmt.font.color.rgb = RGBColor.from_string(INK if style == "Normal" else NAVY)
    doc.styles["Normal"].font.size = Pt(11)
    doc.sections[0].footer.paragraphs[0].text = "聚成数智    /    小聚"
    title_p = doc.add_heading(_clean(title), 0)
    if len(title) > 16 and title_p.runs:
        title_p.runs[0].font.size = Pt(20 if len(title) <= 23 else 17)
    if subtitle:
        sub_p = doc.add_paragraph()
        sub_run = sub_p.add_run(_clean(subtitle))
        sub_run.font.color.rgb = RGBColor.from_string(TEAL)
        sub_run.font.size = Pt(12)

    def table(rows, *, markdown=False):
        count = max(map(len, rows), default=0)
        if not count:
            return
        grid = doc.add_table(rows=0, cols=count)
        grid.style = "Light Shading Accent 1"
        for i, values in enumerate(rows):
            row = grid.add_row()
            if i == 0:
                row._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
            cells = row.cells
            for cell, value in zip(cells, values):
                cell.text = _clean(value).replace("**", "") if markdown else _clean(value)

    if kpis:
        kpi_text = "　 · 　".join(
            f"{_clean(k.get('label'))}：{_clean(k.get('value'))}"
            for k in kpis if isinstance(k, dict) and k.get("label") and k.get("value") is not None
        )
        if kpi_text:
            kp = doc.add_paragraph()
            run = kp.add_run(kpi_text)
            run.bold = True
            run.font.color.rgb = RGBColor.from_string(TEAL)

    # 渲染结构化章节（用于统一模型 / 方案生成）
    chart_idx = 0
    for sec_i, sec in enumerate(sections or [], 1):
        if isinstance(sec, (tuple, list)):
            heading, points = _clean(sec[0]), [_clean(p) for p in sec[1]]
            sec_kpis, sec_table, sec_chart = None, None, None
        else:
            heading = _clean(sec.get("heading"))
            points = [_clean(p) for p in (sec.get("points") or [])]
            sec_kpis = sec.get("kpis")
            sec_table = sec.get("table")
            sec_chart = sec.get("chart")
        doc.add_heading(f"{sec_i:02d}   {heading}", 1)
        if sec_kpis:
            kline = "　 · 　".join(
                f"{_clean(k.get('label'))}  {_clean(k.get('value'))}"
                for k in sec_kpis if isinstance(k, dict) and k.get("label") and k.get("value") is not None
            )
            if kline:
                doc.add_paragraph(kline).paragraph_format.keep_with_next = True
        for point in points:
            if point:
                p = doc.add_paragraph(point, style="List Bullet")
                p.paragraph_format.space_after = Pt(6)
        if isinstance(sec_table, dict) and sec_table.get("headers"):
            table([sec_table["headers"], *(sec_table.get("rows") or [])])
        if isinstance(sec_chart, dict) and sec_chart.get("categories") and sec_chart.get("series"):
            unit = f"（{sec_chart['unit']}）" if sec_chart.get("unit") else ""
            c_headers = ["类别", *[_clean(s["name"]) + unit for s in sec_chart["series"]]]
            c_rows = [
                [cat, *[s["data"][i] if i < len(s["data"]) else None for s in sec_chart["series"]]]
                for i, cat in enumerate(sec_chart["categories"])
            ]
            kind = _chart_kind({"type": "chart", **sec_chart}, c_rows)
            if kind and all(v is None or (isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v))
                            for r in c_rows for v in r[1:]):
                chart_idx += 1
                _word_chart(doc, kind, c_headers, c_rows, chart_idx)
            table([c_headers, *c_rows])

    # 渲染 Markdown 正文
    lines = _clean(text).splitlines() if text else []

    def split_row(line):
        return [v.strip().replace(r"\|", "|") for v in re.split(r"(?<!\\)\|", line.strip().strip("|"))]

    in_code = False
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        i += 1
        if line.startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            code = doc.add_paragraph().add_run(lines[i - 1])
            code.font.name, code.font.size = "Consolas", Pt(9)
            continue
        if "|" in line and i < len(lines) and "|" in lines[i] and all(
                re.fullmatch(r":?-+:?", part) for part in split_row(lines[i])):
            rows = [split_row(line)]
            i += 1
            while i < len(lines) and "|" in lines[i]:
                rows.append(split_row(lines[i]))
                i += 1
            if max(map(len, rows)) > 24:
                raise bad_request("表格列数过多，请拆分后再导出 Word")
            table(rows, markdown=True)
            continue
        if not line or line == "---":
            continue
        heading = re.match(r"^(#{1,6})\s+(.+)", line)
        if heading:
            if heading[2] != title:
                doc.add_heading(heading[2].replace("**", ""), min(3, len(heading[1])))
            continue
        quoted = line == ">" or line.startswith("> ")
        if quoted:
            line = line[1:].strip()
            if not line:
                continue
        bullet = line.startswith(("- ", "* "))
        paragraph = doc.add_paragraph(style="List Bullet" if bullet else None)
        if quoted:
            paragraph.paragraph_format.left_indent = Pt(14)
            paragraph.paragraph_format.space_after = Pt(4)
        content = line[2:] if bullet else line
        for index, chunk in enumerate(content.split("**")):
            run = paragraph.add_run(re.sub(r"`([^`]+)`", lambda match: match[1], chunk))
            run.bold = bool(index % 2)
            if quoted:
                run.font.color.rgb = RGBColor.from_string("455A76")

    for art, header, rows in _grids(artifacts):
        doc.add_heading(_clean(art["title"]), 1)
        if art.get("subtitle"):
            doc.add_paragraph(_clean(art["subtitle"])).paragraph_format.keep_with_next = True
        if art.get("kpis"):
            doc.add_paragraph("　 · 　".join(f"{_clean(k['label'])}  {_clean(k['value'])}" for k in art["kpis"])).paragraph_format.keep_with_next = True
        kind = _chart_kind(art, rows)
        if kind and all(v is None or (isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v))
                        for row in rows for v in row[1:]):
            chart_idx += 1
            _word_chart(doc, kind, header, rows, chart_idx)
        table([header, *rows])

    if refs:
        doc.add_heading("参考资料", 1)
        for label, url in refs:
            p = doc.add_paragraph()
            link = OxmlElement("w:hyperlink")
            link.set(qn("r:id"), p.part.relate_to(url, RT.HYPERLINK, is_external=True))
            run = p.add_run(_clean(label))
            run.font.color.rgb = RGBColor.from_string(TEAL)
            run.font.underline = True
            link.append(run._r)
            p._p.append(link)

    doc.save(out)


def _markdown_to_sections(text: str, fallback_title: str) -> list[dict]:
    """将 Markdown 正文智能拆分为章节列表，供统一模型生成 PPTX / PDF 时无缝复用。"""
    cleaned = _clean(text).strip()
    if not cleaned:
        return []
    sections: list[dict] = []
    cur_heading = fallback_title or "核心内容"
    cur_points: list[str] = []
    for raw_line in cleaned.splitlines():
        line = raw_line.strip()
        if not line or line == "---" or line.startswith("```"):
            continue
        m = re.match(r"^(#{1,6})\s+(.+)", line)
        if m:
            if cur_points:
                sections.append({"heading": cur_heading, "points": cur_points})
                cur_points = []
            cur_heading = m.group(2).replace("**", "").strip()[:64] or cur_heading
            continue
        line = re.sub(r"^[-*•]\s+", "", line)
        line = re.sub(r"^>\s*", "", line)
        line = line.replace("**", "")
        if line:
            cur_points.append(line[:800])
    if cur_points:
        sections.append({"heading": cur_heading, "points": cur_points})
    return sections


def _sections_to_artifacts(sections, kpis=None) -> list[dict]:
    """将结构化 sections 中的 table/chart/kpis 转换为标准 artifact，便于统一模型导出 xlsx。"""
    derived: list[dict] = []
    for idx, sec in enumerate(sections or [], 1):
        if not isinstance(sec, dict):
            continue
        heading = _clean(sec.get("heading") or f"章节 {idx}")
        if isinstance(sec.get("chart"), dict) and sec["chart"].get("categories") and sec["chart"].get("series"):
            derived.append({"type": "chart", "title": heading, **sec["chart"]})
        if isinstance(sec.get("table"), dict) and sec["table"].get("headers"):
            headers = sec["table"]["headers"]
            cols = [{"key": f"c{c_i}", "title": _clean(h)} for c_i, h in enumerate(headers)]
            rows = [
                {f"c{c_i}": (r[c_i] if c_i < len(r) else "") for c_i in range(len(headers))}
                for r in (sec["table"].get("rows") or [])
            ]
            derived.append({"type": "table", "title": heading, "columns": cols, "rows": rows, "kpis": sec.get("kpis") or []})
    if not derived and sections:
        rows = []
        for idx, sec in enumerate(sections, 1):
            heading = _clean(sec[0] if isinstance(sec, (tuple, list)) else sec.get("heading"))
            pts = sec[1] if isinstance(sec, (tuple, list)) else (sec.get("points") or [])
            for p in pts:
                rows.append({"section": f"{idx:02d} {heading}", "point": _clean(p)})
        if rows:
            derived.append({
                "type": "table",
                "title": "内容汇总",
                "columns": [{"key": "section", "title": "章节"}, {"key": "point", "title": "要点"}],
                "rows": rows,
                "kpis": kpis or [],
            })
    elif derived and kpis and not derived[0].get("kpis"):
        derived[0] = {**derived[0], "kpis": kpis}
    return derived


def _safe_filename_stem(title: str, default: str = "小聚报告") -> str:
    stem = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "-", _redact(_clean(title))).strip(" .")
    stem = re.sub(r"\.(?:docx|pdf|pptx|xlsx)$", "", stem, flags=re.I).strip(" .")[:60]
    return stem or default


def _write_to_workspace(user_id: int, session_id: str, filename: str, fmt: str, content: bytes) -> str:
    from app.services import xiaoju_sessions as sessions, xiaoju_workspace as workspace

    sessions.load(user_id, session_id)
    root = workspace.prepare(user_id, session_id)
    if (not content or len(content) > workspace.MAX_FILE or workspace.over_limit(root)
            or sum(f["size"] for f in workspace.list_files(user_id, session_id)) + len(content) > workspace.MAX_WORKSPACE):
        raise bad_request("工作文件空间已满，请新建对话")
    # 只在对话根目录独占创建新文件，不覆盖已有原件。
    stem = Path(filename).stem
    for n in range(1, 101):
        name = filename if n == 1 else f"{stem} ({n}).{fmt}"
        try:
            with (root / name).open("xb") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(content)
                if os.geteuid() == 0:
                    os.fchown(stream.fileno(), 10001, 10001)
            return name
        except FileExistsError:
            continue
    raise bad_request("同名文件过多，请换一个文件名")


def _inspect_preview_meta(fmt: str, content: bytes, *, title: str, subtitle: str,
                          section_count: int, artifact_count: int, reference_count: int) -> dict:
    meta = {
        "format": fmt,
        "title": title,
        "subtitle": subtitle,
        "section_count": section_count,
        "artifact_count": artifact_count,
        "reference_count": reference_count,
    }
    try:
        if fmt == "xlsx":
            from openpyxl import load_workbook
            book = load_workbook(io.BytesIO(content), read_only=True, data_only=False)
            names = [s.title for s in book.worksheets]
            meta["sheet_names"] = names
            meta["sheet_count"] = len(names)
            meta["has_summary_sheet"] = "核心经营摘要" in names
            book.close()
        elif fmt == "pptx":
            from pptx import Presentation
            deck = Presentation(io.BytesIO(content))
            meta["slide_count"] = len(deck.slides)
        elif fmt == "pdf":
            import pymupdf
            with pymupdf.open(stream=content, filetype="pdf") as doc:
                meta["page_count"] = len(doc)
        elif fmt == "docx":
            from docx import Document
            doc = Document(io.BytesIO(content))
            meta["paragraph_count"] = len(doc.paragraphs)
            meta["table_count"] = len(doc.tables)
    except Exception:
        pass
    return meta


def generate_unified_office(
    format: str,
    title: str,
    *,
    subtitle: str = "",
    text: str = "",
    sections: list | None = None,
    artifacts: list | None = None,
    refs: list | None = None,
    kpis: list | None = None,
    user_id: int = 0,
    session_id: str = "",
    include_summary: bool = True,
) -> dict:
    """统一办公文件模型封装：支持 docx / xlsx / pptx / pdf 四格式生成与可选工作区落盘。

    返回标准结构化元数据：
    {
        "format": "docx"|"xlsx"|"pptx"|"pdf",
        "filename": str,
        "size": int,
        "workspace_path": str,   # 传入 user_id & session_id 时落盘返回相对路径，否则为空串
        "preview_meta": dict,
        "content": bytes,
    }
    """
    fmt = str(format or "").strip().lower()
    if fmt not in {"docx", "xlsx", "pptx", "pdf"}:
        raise bad_request("仅支持导出 Word (docx)、Excel (xlsx)、PPT (pptx) 或 PDF (pdf)")

    safe_title = _safe_filename_stem(title)
    clean_subtitle = _redact(_clean(subtitle))
    clean_text = _redact(text) if text else ""
    artifacts_list = list(artifacts or [])
    refs_list = list(refs or [])
    sections_list = list(sections or [])
    kpis_list = list(kpis or [])

    if fmt == "docx":
        if (len(clean_text) > 64000 or clean_text.count("\n") > 1800 or clean_text.count("|") > 3200
                or sum(len(a.get("rows", [])) * len(a.get("columns", [])) for a in artifacts_list if isinstance(a, dict)) > 3000):
            raise bad_request("内容过长，请分段导出 Word 或改用 Excel")
        out = io.BytesIO()
        _docx(
            safe_title, clean_text, artifacts_list, out,
            subtitle=clean_subtitle, sections=sections_list or None, refs=refs_list or None, kpis=kpis_list or None,
        )
        content = out.getvalue()
    elif fmt == "xlsx":
        effective_artifacts = artifacts_list or _sections_to_artifacts(sections_list, kpis=kpis_list)
        if effective_artifacts and kpis_list and not any(a.get("kpis") for a in effective_artifacts if isinstance(a, dict)):
            first = dict(effective_artifacts[0])
            first["kpis"] = kpis_list
            effective_artifacts = [first, *effective_artifacts[1:]]
        out = io.BytesIO()
        _xlsx(effective_artifacts, out, title=safe_title, include_summary=include_summary)
        content = out.getvalue()
    elif fmt == "pptx":
        from app.services.xiaoju_ppt_builder import build_presentation

        resolved_sections = sections_list or _markdown_to_sections(clean_text, safe_title)
        if not resolved_sections and not artifacts_list and not kpis_list:
            raise bad_request("请提供 PPT 章节内容、指标或数据图表")
        content = build_presentation(
            safe_title,
            subtitle=clean_subtitle,
            sections=resolved_sections,
            refs=refs_list,
            kpis=kpis_list or None,
            artifacts=artifacts_list or None,
        )
    else:  # pdf
        from app.services.xiaoju_filework import _pdf

        resolved_sections = sections_list or _markdown_to_sections(clean_text, safe_title)
        pdf_sections: list[tuple[str, list[str]]] = []
        for item in resolved_sections:
            if isinstance(item, (tuple, list)):
                pdf_sections.append((_clean(item[0]), [_clean(p) for p in item[1] if _clean(p)]))
            elif isinstance(item, dict):
                pts = [_clean(p) for p in (item.get("points") or []) if _clean(p)]
                for k in item.get("kpis") or []:
                    if isinstance(k, dict) and k.get("label") and k.get("value") is not None:
                        pts.insert(0, f"{_clean(k['label'])}：{_clean(k['value'])}")
                if isinstance(item.get("table"), dict) and item["table"].get("headers"):
                    hdr = " | ".join(_clean(h) for h in item["table"]["headers"])
                    pts.append(f"【表格】{hdr}")
                    for r in (item["table"].get("rows") or [])[:30]:
                        pts.append(" | ".join(_clean(c) for c in r))
                if pts:
                    pdf_sections.append((_clean(item.get("heading")), pts))
        for art, header, rows in _grids(artifacts_list):
            pts = [" | ".join(_clean(h) for h in header)] + [" | ".join(_clean(c) for c in r) for r in rows[:40]]
            pdf_sections.append((_clean(art.get("title") or "数据表"), pts))
        if not pdf_sections:
            raise bad_request("请提供 PDF 报告正文或章节内容")
        content = _pdf(safe_title, clean_subtitle, pdf_sections, refs_list)

    filename = f"{safe_title}.{fmt}"
    workspace_path = ""
    if user_id and session_id:
        saved_name = _write_to_workspace(user_id, session_id, filename, fmt, content)
        filename = saved_name
        workspace_path = saved_name

    preview_meta = _inspect_preview_meta(
        fmt, content,
        title=safe_title,
        subtitle=clean_subtitle,
        section_count=len(sections_list),
        artifact_count=len(artifacts_list),
        reference_count=len(refs_list),
    )
    return {
        "format": fmt,
        "filename": filename,
        "size": len(content),
        "workspace_path": workspace_path,
        "preview_meta": preview_meta,
        "content": content,
    }


def build(title, fmt, text, artifacts, *, include_summary: bool = False):
    """构建 Word 或 Excel 原件字节流。

    默认保持既有工作表顺序向后兼容（`include_summary=False`）；
    若需在多表/含 KPI 工作簿首页自动前置「核心经营摘要」Sheet，可传 `include_summary=True`
    或使用 `publish()` / `generate_unified_office()`（均默认开启）。
    """
    if fmt not in {"docx", "xlsx"}:
        raise bad_request("请选择 Word 或 Excel")
    title = _safe_filename_stem(title)
    if fmt == "docx" and (len(text) > 64000 or text.count("\n") > 1800 or text.count("|") > 3200
                          or sum(len(a.get("rows", [])) * len(a.get("columns", [])) for a in artifacts) > 3000):
        raise bad_request("内容过长，请分段导出 Word 或改用 Excel")
    out = io.BytesIO()
    if fmt == "docx":
        _docx(title, text, artifacts, out)
    else:
        _xlsx(artifacts, out, title=title, include_summary=include_summary)
    return title + "." + fmt, out.getvalue()


def publish(user_id, session_id, title, fmt, text, artifacts, *, blank=False, include_summary: bool = True):
    from app.services import xiaoju_sessions as sessions

    if blank and fmt == "docx" and not text and not artifacts:
        sessions.load(user_id, session_id)
        from docx import Document
        stream = io.BytesIO()
        Document().save(stream)
        return _write_to_workspace(user_id, session_id, "空白文档.docx", "docx", stream.getvalue())

    result = generate_unified_office(
        fmt, title,
        text=text,
        artifacts=artifacts,
        user_id=user_id,
        session_id=session_id,
        include_summary=include_summary,
    )
    return result["filename"]
