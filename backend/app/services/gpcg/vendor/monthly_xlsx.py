#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""月度汇总表：一个月一张 sheet，底部按月份排 tab，新数据压在最上面。

设计要点
- 工作簿固定为 data/output/招标信息汇总.xlsx，每个自然月一个 sheet（如 2026-10）；
- 每次运行只重建「当月」这一张 sheet（读 data/output/2026-10-DD.json 逐日数据合并），
  其它月份的 sheet 原样保留，所以每天增量更新不会动历史月份；
- 同一公告按 id 去重（重复补采同一天不会产生重复行）；
- 行序 = 发布日期倒序（新发布的在最上面），序号按最终顺序重排；
- 样式与 export_xlsx.py 完全一致（表头深蓝、冻结首行、列宽、金额千分位），另加筛选器。

用法：
  python monthly_xlsx.py                 # 重建当月
  python monthly_xlsx.py --date 2026-10-16   # 重建 2026-10 这张表
"""
import argparse
import json
import os
import re
import sys
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(BASE_DIR, "scripts"))

OUT_DIR = os.path.join(BASE_DIR, "data", "output")
WORKBOOK = os.path.join(OUT_DIR, "招标信息汇总.xlsx")

COLUMNS = ["序号", "区县", "采购单位", "项目名称", "项目分类", "类型",
           "发布日期", "预算金额", "代理机构", "中标金额", "中标单位",
           "备注", "网页连接", "推送情况"]

WIDTHS = {"序号": 6, "区县": 12, "采购单位": 22, "项目名称": 46, "项目分类": 8,
          "类型": 16, "发布日期": 19, "预算金额": 14, "代理机构": 22,
          "中标金额": 15, "中标单位": 24, "备注": 50, "网页连接": 40,
          "推送情况": 18}

DAILY_JSON_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})\.json$")


def monthly_path():
    return WORKBOOK


def month_key(date_str=None):
    date_str = date_str or datetime.now().strftime("%Y-%m-%d")
    return date_str[:7]


FULL_DIR = os.path.join(OUT_DIR, "full")
IMPORT_DIR = os.path.join(OUT_DIR, "imported")


def _short_reason(reason):
    """淘汰原因 -> 表格里的一句人话。"""
    r = str(reason or "")
    if r.startswith("F6"):
        return "资质不达标"
    if r.startswith("F5"):
        return "含指定品牌"
    if r.startswith("F4"):
        return "附件缺失"
    if r.startswith("F3"):
        return "代理机构不符"
    if r.startswith("F1"):
        return "非目标地区"
    return (r[:18] + "…") if len(r) > 18 else r


def _clean_reason(reason):
    """去掉 F1~F6 这类内部编号，只留业务描述。"""
    return re.sub(r"^F\d:\s*", "", str(reason or ""))


def collect_month(month):
    """读该月逐日数据，返回 (行列表, 推送状态字典)。

    表格取「范围+类型」全量：优先 data/output/full/<日期>.json（不做品牌/资质过滤）；
    该文件缺失时回退到推送集 data/output/<日期>.json，保证历史日期也能出表。
    推送状态来自推送集：projects 里的按类型标注，rejected 里的标注未推送原因。
    """
    if not os.path.isdir(OUT_DIR):
        return [], {}
    from wecom_client import load_config
    push_types = set((load_config().get("push") or {}).get("include_types")
                     or ("采购公告", "采购需求"))
    by_id, status = {}, {}

    for name in sorted(os.listdir(OUT_DIR)):
        m = DAILY_JSON_RE.match(name)
        if not m or f"{m.group(1)}-{m.group(2)}" != month:
            continue
        date = name[:-5]
        try:
            with open(os.path.join(OUT_DIR, name), encoding="utf-8") as f:
                pushed_json = json.load(f)
        except Exception as exc:  # noqa: BLE001
            print(f"  [warn] 跳过损坏的 {name}: {exc}", file=sys.stderr)
            continue
        pushed = {str(p.get("id")): p for p in pushed_json.get("projects") or [] if p.get("id")}
        rejected = {str(r.get("id")): r.get("reject_reason") or ""
                    for r in pushed_json.get("rejected") or [] if r.get("id")}

        full_path = os.path.join(FULL_DIR, name)
        full_rows = []
        if os.path.exists(full_path):
            try:
                with open(full_path, encoding="utf-8") as f:
                    full_rows = json.load(f).get("projects") or []
            except Exception as exc:  # noqa: BLE001
                print(f"  [warn] 全量文件损坏 {full_path}: {exc}", file=sys.stderr)

        # 全量优先写入，推送集覆盖同 id（推送集字段更全，含资质判定结果）
        for p in list(full_rows) + list(pushed.values()):
            pid = str(p.get("id") or p.get("url") or p.get("title") or "")
            if pid:
                by_id[pid] = p

        for pid, p in pushed.items():
            status[pid] = "已推送" if (p.get("notice_type") or "") in push_types else "仅入表 · 中标结果"
        for pid, reason in rejected.items():
            status[pid] = "未推送 · " + _short_reason(reason)
            if pid in by_id:
                by_id[pid]["reason"] = "未推送 · " + _clean_reason(reason)[:60]

    # 历史导入（对方《项目招标情况表》）：只补数据，标「历史导入」，不参与推送判定
    imp_path = os.path.join(IMPORT_DIR, f"{month}.json")
    if os.path.exists(imp_path):
        try:
            with open(imp_path, encoding="utf-8") as f:
                for p in json.load(f).get("projects") or []:
                    pid = str(p.get("id") or p.get("title") or "")
                    if not pid:
                        continue
                    by_id.setdefault(pid, p)
                    status.setdefault(pid, "历史导入")
        except Exception as exc:  # noqa: BLE001
            print(f"  [warn] 历史导入文件损坏 {imp_path}: {exc}", file=sys.stderr)

    rows = list(by_id.values())
    rows.sort(key=lambda p: (p.get("publish_time") or "", p.get("title") or ""), reverse=True)
    return rows, status

def _write_sheet(ws, rows, month, status=None):
    from wecom_client import load_config, project_to_row
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    status = status or {}
    push_types = set((load_config().get("push") or {}).get("include_types")
                     or ("采购公告", "采购需求"))
    head_font = Font(bold=True, color="FFFFFF")
    head_fill = PatternFill("solid", fgColor="1F4E79")
    thin = Alignment(vertical="top", wrap_text=True)

    for col, name in enumerate(COLUMNS, start=1):
        c = ws.cell(row=1, column=col, value=name)
        c.font = head_font
        c.fill = head_fill
        c.alignment = Alignment(horizontal="center", vertical="center")
    ws.freeze_panes = "A2"

    for i, p in enumerate(rows, start=1):
        row = project_to_row(p, month, seq=i)
        pid = str(p.get("id") or "")
        st = status.get(pid, "仅入表")
        note = (row.get("备注") or "").strip(" ｜")

        # 备注 = 判定结果（每行都写）
        if st == "历史导入":
            row["备注"] = "历史记录" + (f"｜{note}" if note else "")
        elif st.startswith("未推送"):
            base = note.replace("未推送 · ", "", 1).split(" ｜ ")[0]
            row["备注"] = "判定：不推送｜" + base
        elif "中标结果" in st:
            row["备注"] = "判定：通过｜中标结果仅入表" + (f"｜{note}" if note else "")
        elif st == "仅入表":
            row["备注"] = "判定：未参与当日推送（仅入表）" + (f"｜{note}" if note else "")
        else:
            row["备注"] = "判定：推送" + (f"｜{note}" if note else "")
        row["推送情况"] = st

        for col, name in enumerate(COLUMNS, start=1):
            cell = ws.cell(row=i + 1, column=col)
            val = row.get(name)
            if name in ("预算金额", "中标金额") and isinstance(val, str):
                try:
                    cell.value = float(val)
                    cell.number_format = "#,##0.00"
                except (TypeError, ValueError):
                    cell.value = val
            else:
                cell.value = val
            cell.alignment = thin

    for col, name in enumerate(COLUMNS, start=1):
        ws.column_dimensions[get_column_letter(col)].width = WIDTHS.get(name, 14)

    if rows:
        ws.auto_filter.ref = f"A1:{get_column_letter(len(COLUMNS))}{len(rows) + 1}"
    ws.sheet_view.zoomScale = 100
    ws.title = month


def update(date_str=None, month=None):
    """重建指定月份 sheet 并保存；返回 (路径, 该月条数)。"""
    from openpyxl import Workbook, load_workbook

    month = month or month_key(date_str)
    rows, status = collect_month(month)

    if os.path.exists(WORKBOOK):
        wb = load_workbook(WORKBOOK)
    else:
        wb = Workbook()
        wb.remove(wb.active)

    if month in wb.sheetnames:
        idx = wb.sheetnames.index(month)
        wb.remove(wb[month])
    else:
        idx = 0
    ws = wb.create_sheet(month, idx)
    _write_sheet(ws, rows, month, status)

    # tab 顺序：新的月份在左（2026-11 / 2026-10 / 2026-09 ...）
    order = sorted(wb.sheetnames, reverse=True)
    wb._sheets = [wb[n] for n in order]  # noqa: SLF001 —— openpyxl 未提供公开的排序 API

    os.makedirs(OUT_DIR, exist_ok=True)
    tmp = WORKBOOK + ".tmp.xlsx"
    wb.save(tmp)
    os.replace(tmp, WORKBOOK)
    return WORKBOOK, len(rows)


def months_available():
    """所有有数据的月份：逐日采集 json + 历史导入 json。"""
    ms = set()
    if os.path.isdir(OUT_DIR):
        for name in os.listdir(OUT_DIR):
            m = DAILY_JSON_RE.match(name)
            if m:
                ms.add(f"{m.group(1)}-{m.group(2)}")
    if os.path.isdir(IMPORT_DIR):
        for name in os.listdir(IMPORT_DIR):
            if name.endswith(".json"):
                ms.add(name[:-5])
    return sorted(ms)


def build_all(months=None):
    """一次性重建所有月份 tab（历史导入 + 已采集），返回 (路径, {月: 行数})。"""
    from openpyxl import Workbook, load_workbook

    months = months or months_available()
    if os.path.exists(WORKBOOK):
        wb = load_workbook(WORKBOOK)
    else:
        wb = Workbook()
        wb.remove(wb.active)

    counts = {}
    for m in months:
        rows, status = collect_month(m)
        counts[m] = len(rows)
        if m in wb.sheetnames:
            wb.remove(wb[m])
        ws = wb.create_sheet(m, 0)
        _write_sheet(ws, rows, m, status)

    wb._sheets = [wb[n] for n in sorted(wb.sheetnames, reverse=True)]  # noqa: SLF001
    os.makedirs(OUT_DIR, exist_ok=True)
    tmp = WORKBOOK + ".tmp.xlsx"
    wb.save(tmp)
    os.replace(tmp, WORKBOOK)
    return WORKBOOK, counts


def main():
    ap = argparse.ArgumentParser(description="重建月度汇总表")
    ap.add_argument("--date", default=datetime.now().strftime("%Y-%m-%d"),
                    help="以该日期所在的月份为准，默认今天")
    ap.add_argument("--all", action="store_true", help="重建全部月份 tab（含历史导入）")
    args = ap.parse_args()
    if args.all:
        path, counts = build_all()
        total = sum(counts.values())
        print(f"[monthly] 重建 {len(counts)} 个月共 {total} 条 -> {path}")
        for m in sorted(counts, reverse=True):
            print(f"  {m}: {counts[m]} 条")
        return
    path, n = update(args.date)
    print(f"[monthly] {month_key(args.date)} 共 {n} 条 -> {path}")


if __name__ == "__main__":
    main()
