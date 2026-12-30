#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
把每日采集 JSON 导出为《招标信息汇总》格式的 Excel（.xlsx）。

用法：
  python scripts/export_xlsx.py --date 2026-10-15
  python scripts/export_xlsx.py --date 2026-10-15 --out /path/to/x.xlsx

列格式（与用户的招标信息汇总.xlsx 对齐）：
  序号/区县/采购单位/项目名称/项目分类/类型/发布日期/预算金额/代理机构/中标金额/中标单位/备注/网页连接
"""
import argparse
import json
import os
import sys
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(BASE_DIR, "scripts"))

COLUMNS = ["序号", "区县", "采购单位", "项目名称", "项目分类", "类型",
           "发布日期", "预算金额", "代理机构", "中标金额", "中标单位",
           "备注", "网页连接"]


def date_json_path(date_str):
    from wecom_client import load_config
    cfg = load_config()
    return os.path.join(BASE_DIR, cfg["output"]["json_dir"], f"{date_str}.json")


def export(date_str, out_path=None, with_rejected=False):
    """读取 data/output/<date>.json -> 写出 xlsx；返回 (路径, 有效行数)。"""
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
        from openpyxl.utils import get_column_letter
    except ImportError:
        raise SystemExit("缺少 openpyxl：请先 pip install openpyxl（仅导出 Excel 时需要）")

    src = date_json_path(date_str)
    if not os.path.exists(src):
        raise SystemExit(f"未找到采集数据: {src}，请先运行 --stage crawl")
    data = json.load(open(src, encoding="utf-8"))
    projects = data.get("projects", [])

    from wecom_client import project_to_row
    wb = Workbook()
    ws = wb.active
    ws.title = f"{date_str}"

    head_font = Font(bold=True, color="FFFFFF")
    head_fill = PatternFill("solid", fgColor="1F4E79")
    thin = Alignment(vertical="top", wrap_text=True)

    for col, name in enumerate(COLUMNS, start=1):
        c = ws.cell(row=1, column=col, value=name)
        c.font = head_font
        c.fill = head_fill
        c.alignment = Alignment(horizontal="center", vertical="center")
    ws.freeze_panes = "A2"

    for i, p in enumerate(projects, start=1):
        row = project_to_row(p, date_str, seq=i)
        for col, name in enumerate(COLUMNS, start=1):
            cell = ws.cell(row=i + 1, column=col)
            val = row.get(name)
            if name in ("预算金额", "中标金额") and isinstance(val, str):
                # 纯数字金额转 float 便于表格端排序/统计；带"元/折扣率"等文本保持原样
                try:
                    cell.value = float(val)
                    cell.number_format = "#,##0.00"
                except (TypeError, ValueError):
                    cell.value = val
            else:
                cell.value = val
            cell.alignment = thin

    widths = {"序号": 6, "区县": 12, "采购单位": 22, "项目名称": 46, "项目分类": 8,
              "类型": 16, "发布日期": 19, "预算金额": 14, "代理机构": 22,
              "中标金额": 15, "中标单位": 24, "备注": 30, "网页连接": 40}
    for col, name in enumerate(COLUMNS, start=1):
        ws.column_dimensions[get_column_letter(col)].width = widths.get(name, 14)

    if with_rejected and data.get("rejected"):
        ws2 = wb.create_sheet("淘汰记录")
        ws2.append(["项目名称", "淘汰原因"])
        ws2["A1"].font = ws2["B1"].font = head_font
        ws2["A1"].fill = ws2["B1"].fill = head_fill
        for r in data["rejected"]:
            ws2.append([r.get("title", ""), r.get("reject_reason", "")])
        ws2.column_dimensions["A"].width = 50
        ws2.column_dimensions["B"].width = 50

    out_path = out_path or os.path.join(
        BASE_DIR, "data", "output", f"招标信息汇总_{date_str}.xlsx")
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    wb.save(out_path)
    return out_path, len(projects)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=datetime.now().strftime("%Y-%m-%d"))
    ap.add_argument("--out", default=None)
    ap.add_argument("--with-rejected", action="store_true", help="附加淘汰记录sheet")
    args = ap.parse_args()
    path, n = export(args.date, args.out, args.with_rejected)
    print(f"[export] {n} 条有效项目 -> {path}")


if __name__ == "__main__":
    main()
