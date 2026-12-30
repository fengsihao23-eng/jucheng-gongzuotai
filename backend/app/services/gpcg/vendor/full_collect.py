#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""表格数据集采集器 —— 只按「范围（7 个区县）+ 类型（3 类公告）」取数。

为什么要单独跑一遍
    scripts/ 的原厂采集在抓取阶段就把「指定品牌」「资质不达标」等条件一并应用了，
    被淘汰的记录只留下 id + 标题（详见各日 JSON 的 rejected[]），字段不全、无法进表。
    本脚本用同一套采集库（gdgpo_spider）再跑一遍，但把业务过滤全部关掉、且不下载附件，
    得到「范围 + 类型」全集，单独存到 data/output/full/<日期>.json。

两套数据互不影响
    data/output/<日期>.json        推送数据集（地区→类型→附件→品牌→资质 全链路过滤后）
    data/output/full/<日期>.json   表格数据集（仅范围 + 类型，不做品牌/资质判断）
    推送只读前者，月表只读后者（缺失时回退前者）。

用法：
    python full_collect.py --date 2026-10-20
    python full_collect.py --start 2026-09-01 --end 2026-09-30
"""
import argparse
import copy
import json
import os
import sys
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(BASE_DIR, "scripts"))

import gdgpo_spider as g  # noqa: E402

OUT_DIR = os.path.join(BASE_DIR, "data", "output", "full")


def table_config():
    """在原配置基础上关掉所有业务过滤，只保留「区划 × 公告类型」两个查询条件。"""
    cfg = copy.deepcopy(g.load_config())
    cfg["keywords"] = []                      # 不做认e云等品牌关键字过滤
    cfg.setdefault("filter", {}).update({
        "region_keyword": "",                 # 地区已由接口 regionCode 精确限定
        "agency_required": False,             # 不做代理机构过滤
        "agency_required_for_result": False,
        "no_attachment": "keep",              # 没有附件也保留
        "download_failure": "keep",           # 附件下载失败也保留
    })
    cfg.setdefault("qualification", {})["enabled"] = False   # 不做资质判定
    return cfg


def collect(date=None, start=None, end=None, verbose=False):
    """采集某天/某区间 -> data/output/full/<label>.json，返回 (路径, 条数)。"""
    label, s_dt, e_dt = g.resolve_window(argparse.Namespace(
        date=date or datetime.now().strftime("%Y-%m-%d"), start=start, end=end))
    result = g.run_collect(label, table_config(), start_dt=s_dt, end_dt=e_dt,
                           download_attachments=False, verbose=verbose)
    os.makedirs(OUT_DIR, exist_ok=True)
    path = os.path.join(OUT_DIR, f"{label}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    n = len(result["projects"])
    print(f"[table] {label} 范围+类型内 {n} 条 -> {path}")
    return path, n


def main():
    ap = argparse.ArgumentParser(description="表格数据集采集（仅范围+类型）")
    ap.add_argument("--date", default=None)
    ap.add_argument("--start")
    ap.add_argument("--end")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()
    collect(args.date, args.start, args.end, args.verbose)


if __name__ == "__main__":
    main()
