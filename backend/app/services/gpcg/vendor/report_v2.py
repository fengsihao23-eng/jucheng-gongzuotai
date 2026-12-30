#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""日报正文排版 v2：解决「零新增」表达问题。

原厂 wecom_client.build_daily_markdown 在完全没有数据时只输出一句
「本期暂无新增采购公告与采购需求。」，看不出是哪个节点没有、也没给出 0 条的口径。
本模块在原版基础上改两点（其余排版逐字保持一致）：

1. 零新增：逐一列出推送类型及其条数 ——「采购公告 0 条，采购需求 0 条」
2. 有数据：表头固定列出**所有**推送类型（含 0 条），不再把 0 条的类型藏起来。

scripts/wecom_client.py 文件本身未做任何修改，由 run_daily.py 在运行时替换函数引用。
"""
import json
import os
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(BASE_DIR, "scripts"))

from wecom_client import (  # noqa: E402
    _display_region,
    _meta_place,
    _wan,
    build_daily_summary,
    clean_title,
    load_config,
    split_push_groups,
)


def _day_fetched(date_str):
    """读当天 JSON 的「站上共抓到多少条」（用于解释 0 条是"没发布"还是"没达标"）。"""
    path = os.path.join(BASE_DIR, "data", "output", f"{date_str}.json")
    try:
        with open(path, encoding="utf-8") as f:
            return int((json.load(f).get("stats") or {}).get("fetched") or 0)
    except Exception:  # noqa: BLE001
        return 0


def _criteria_block():
    """收录标准（大白话版，给群里同事看）。"""
    return [
        "收录标准：",
        "· 范围：阳江 7 个区县（市本级、江城、阳东、阳春、阳西、海陵岛、高新区）当天新发布的公告",
        "· 类型：只收采购公告、采购需求、中标结果公告三类",
        "· 业务：只收我们能接的六类——物业管理、食堂食品供应、建筑修缮、软件开发、保安服务、"
        "货物类（设备、软件、图书、家具、教学仪器）",
        "· 不收指定品牌、指定产品的项目（例如要求“认e云”）",
        "· 不收要求了我们公司没有的资质证书的项目（例如医疗器械、保险、特种行业许可）",
    ]


def _day_counts(date_str):
    """返回 (昨日新增, 符合筛选条件)：新增取「范围+类型」全量，符合条件取推送集。"""
    full_path = os.path.join(BASE_DIR, "data", "output", "full", f"{date_str}.json")
    try:
        with open(full_path, encoding="utf-8") as f:
            return len(json.load(f).get("projects") or [])
    except Exception:  # noqa: BLE001
        return _day_fetched(date_str)


def build_report(date_str, projects, rejected_count=0, sheet_url="", push_cfg=None):
    push = push_cfg if push_cfg is not None else (load_config().get("push") or {})
    groups = split_push_groups(projects, push)
    picked = [p for _, items in groups for p in items]
    nonempty = [(t, items) for t, items in groups if items]
    lead = nonempty[0][0] if nonempty else None
    push_types = {t for t, _ in groups}
    others = [p for p in projects if (p.get("notice_type") or "") not in push_types]

    new_count = _day_counts(date_str)
    passed = len(projects)
    head = f"昨日新增 {new_count} 条 · 符合筛选条件 {passed} 条"

    lines = [f"## 阳江政府采购日报 {date_str}"]

    # ---------- 零新增：逐类型写 0 条 + 说明为什么是 0 ----------
    if not picked:
        detail = "，".join(f"{t} 0 条" for t, _ in groups)
        lines.append(head + (f"（{detail}）" if detail else ""))
        lines.append("")
        fetched = new_count
        if fetched:
            lines.append(f"昨天网站共发布了 {fetched} 条公告，但都不符合下面的收录标准。")
        else:
            lines.append("昨天网站还没有发布新公告。")
        if others:
            lines.append(f"另有 {len(others)} 条中标结果公告已收入附表（日报正文不展示）。")
        lines.append("")
        lines.extend(_criteria_block())
        if sheet_url and not str(sheet_url).startswith("YOUR_"):
            lines.append(f"\n[在线表格与数据看板]({sheet_url})")
        return "\n".join(lines).strip()

    # ---------- 有数据：先给「新增 / 符合条件」，再列各类型条数 ----------
    lines.append(head)
    breakdown = " ｜ ".join(
        f'{t} <font color="warning">{len(items)}</font> 条' if t == lead
        else f"{t} {len(items)} 条"
        for t, items in groups)
    if others:
        breakdown += f" ｜ 中标结果 {len(others)} 条（仅入表）"
    lines.append(breakdown)
    lines.append("")

    for t, items in groups:
        if not items:
            continue
        if t == lead:
            for p in items[:10]:
                lines.append(f"> **{clean_title(p.get('title'))}**")
                if p.get("budget"):
                    lines.append(f"> <font color=\"warning\">{_wan(p['budget'])}</font>")
                meta = _meta_place(p.get("region"), p.get("purchaser")) + [
                    p.get("purchase_manner") or t,
                    (p.get("publish_time") or "")[:10]]
                tail = f" ｜ [查看详情]({p['url']})" if p.get("url") else ""
                lines.append("> " + " · ".join(x for x in meta if x) + tail)
                lines.append("")
        else:
            lines.append(f'<font color="comment">{t} {len(items)} 条</font>')
            for p in items[:10]:
                meta = [_display_region(p.get("region")), (p.get("publish_time") or "")[:10]]
                tail = f" ｜ [查看详情]({p['url']})" if p.get("url") else ""
                lines.append(f'<font color="comment">{clean_title(p.get("title"))} · '
                             + " · ".join(x for x in meta if x) + "</font>" + tail)
            if len(items) > 10:
                lines.append(f'<font color="comment">（其余 {len(items) - 10} 条见附表）</font>')
            lines.append("")

    lines.append(build_daily_summary(picked))

    if sheet_url and not str(sheet_url).startswith("YOUR_"):
        lines.append(f"\n[在线表格与数据看板]({sheet_url})")
    return "\n".join(lines).strip()


if __name__ == "__main__":
    # 本地预览效果（不外发）：python report_v2.py 2026-10-20
    d = sys.argv[1] if len(sys.argv) > 1 else "2026-10-20"
    with open(os.path.join(BASE_DIR, "data", "output", f"{d}.json"), encoding="utf-8") as f:
        data = json.load(f)
    print(build_report(d, data.get("projects") or [], len(data.get("rejected") or [])))
