#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把历史《项目招标情况表》导入月表（只补充数据，不改抓取逻辑）。

对方的表头与本系统不同，按下表映射；对方没有的列一律留空，不做二次抓取：
    县区       -> 区县
    采购单位   -> 采购单位
    项目名称   -> 项目名称
    项目类别   -> 项目分类
    属性       -> 类型
    日期       -> 发布日期（Excel 序列号转 YYYY-MM-DD）
    预算金额   -> 预算金额（"/" 视为空）
    中标金额   -> 中标金额（"/" 视为空）
    中标单位   -> 中标单位（"/" 视为空）
    备注       -> 备注
    （对方多出的「预计采购时间」等列不进本表）
    代理机构 / 网页连接 -> 留空
    推送情况   -> 「历史导入」

数据落到 data/output/imported/<YYYY-MM>.json，月表构建时自动并入对应月份 tab。

用法：
    python import_history.py --src "D:\\Backup\\Downloads\\项目招标情况表.xlsx" --dry-run
    python import_history.py --src "...xlsx"            # 写入 json 并重建月表
"""
import argparse
import json
import os
import re
import sys
import zipfile
from datetime import datetime, timedelta
from xml.etree import ElementTree as ET

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(BASE_DIR, "scripts"))

OUT_DIR = os.path.join(BASE_DIR, "data", "output", "imported")

NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
RNS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"

# 对方表头 -> 本系统字段
HEADER_MAP = {
    "县区": "region", "区县": "region", "区域": "region",
    "采购单位": "purchaser",
    "项目名称": "title",
    "项目类别": "category", "项目分类": "category",
    "属性": "notice_type", "类型": "notice_type",
    "日期": "publish_time", "发布日期": "publish_time",
    "预算金额": "budget",
    "中标金额": "win_amount",
    "中标单位": "win_org",
    "备注": "reason",
}


def _col_index(ref):
    s = "".join(ch for ch in ref if ch.isalpha())
    n = 0
    for ch in s:
        n = n * 26 + (ord(ch.upper()) - 64)
    return n - 1


def _read_sheets(path):
    """xlsx 的样式表常被 WPS 写成 openpyxl 不认的格式，这里直接读 XML。"""
    z = zipfile.ZipFile(path)
    shared = []
    if "xl/sharedStrings.xml" in z.namelist():
        for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall(f"{NS}si"):
            shared.append("".join(t.text or "" for t in si.iter(f"{NS}t")))
    wb = ET.fromstring(z.read("xl/workbook.xml"))
    rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
    relmap = {r.get("Id"): r.get("Target") for r in rels}
    sheets = []
    for sh in wb.findall(f".//{NS}sheets/{NS}sheet"):
        target = relmap[sh.get(f"{RNS}id")]
        target = target.lstrip("/")
        if not target.startswith("xl/"):
            target = "xl/" + target
        sheets.append((sh.get("name"), target))
    return z, shared, sheets


def _rows(z, shared, target):
    out = []
    for row in ET.fromstring(z.read(target)).iter(f"{NS}row"):
        vals = {}
        for c in row.findall(f"{NS}c"):
            v = c.find(f"{NS}v")
            t = c.get("t")
            if t == "s" and v is not None:
                val = shared[int(v.text)]
            elif t == "inlineStr":
                val = "".join(x.text or "" for x in c.iter(f"{NS}t"))
            else:
                val = v.text if v is not None else ""
            vals[_col_index(c.get("r"))] = (val or "").strip()
        if vals:
            out.append([vals.get(i, "") for i in range(max(vals) + 1)])
    return out


def _date(v):
    s = str(v or "").strip()
    if not s:
        return ""
    if re.fullmatch(r"\d{8}", s):                      # 20220729
        return f"{s[:4]}-{s[4:6]}-{s[6:]}"
    if re.fullmatch(r"\d{5}(\.\d+)?", s):              # Excel 序列号 46235
        try:
            return (datetime(1899, 12, 30) + timedelta(days=float(s))).strftime("%Y-%m-%d")
        except Exception:  # noqa: BLE001
            return s
    m = re.fullmatch(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日?", s)
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    s2 = s.replace("/", "-").replace(".", "-")
    m = re.match(r"(\d{4})-(\d{1,2})-(\d{1,2})", s2)
    return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}" if m else s


def _amount(v):
    s = str(v or "").strip().replace(",", "")
    if s in ("", "/", "-", "—", "无"):
        return ""
    try:
        return f"{float(s):.2f}"
    except ValueError:
        return s


def _month_of_sheet(name):
    m = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月", name)
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}"
    m = re.search(r"(\d{4})[-_./](\d{1,2})", name)
    return f"{m.group(1)}-{int(m.group(2)):02d}" if m else ""


def collect(path):
    """返回 {month: [project, ...]}"""
    z, shared, sheets = _read_sheets(path)
    by_month, stats = {}, {"sheets": 0, "rows": 0, "skipped": 0}
    for name, target in sheets:
        month = _month_of_sheet(name)
        if not month:
            print(f"  [skip] 工作表「{name}」不是月份命名", file=sys.stderr)
            continue
        rows = _rows(z, shared, target)
        if not rows:
            continue
        header = [str(x).strip() for x in rows[0]]
        idx = {}
        for i, h in enumerate(header):
            f = HEADER_MAP.get(h)
            if f and f not in idx:
                idx[f] = i
        if "title" not in idx:
            print(f"  [skip] 「{name}」找不到项目名称列", file=sys.stderr)
            continue
        stats["sheets"] += 1
        for n, row in enumerate(rows[1:], start=2):
            def g(field):
                i = idx.get(field)
                return row[i] if i is not None and i < len(row) else ""
            title = g("title")
            if not title:
                stats["skipped"] += 1
                continue
            rec = {
                "id": f"hist:{month}:{n}",
                "title": title,
                "region": g("region"),
                "purchaser": g("purchaser"),
                "category": g("category"),
                "notice_type": g("notice_type"),
                "publish_time": _date(g("publish_time")),
                "budget": _amount(g("budget")),
                "agency": "",
                "win_amount": _amount(g("win_amount")),
                "win_org": "" if str(g("win_org")).strip() in ("/", "-") else g("win_org"),
                "reason": g("reason"),
                "url": "",
                "qualification": {},
                "_source": "import",
            }
            by_month.setdefault(month, []).append(rec)
            stats["rows"] += 1
    return by_month, stats


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True, help="历史《项目招标情况表.xlsx》路径")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    by_month, stats = collect(args.src)
    print(f"读取 {stats['sheets']} 张月份表，有效 {stats['rows']} 行，跳过空行 {stats['skipped']}")
    for m in sorted(by_month, reverse=True):
        print(f"  {m}: {len(by_month[m])} 行")
    if args.dry_run:
        return

    os.makedirs(OUT_DIR, exist_ok=True)
    for m, rows in by_month.items():
        with open(os.path.join(OUT_DIR, f"{m}.json"), "w", encoding="utf-8") as f:
            json.dump({"month": m, "projects": rows}, f, ensure_ascii=False, indent=1)
    print(f"已写入 {len(by_month)} 个月份文件 -> {OUT_DIR}")


if __name__ == "__main__":
    main()
