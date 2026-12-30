#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
流水线编排入口。两个阶段，配合 WorkBuddy 每日自动化使用：

  --stage crawl    采集+校验，产出 data/output/<日期>.json
                   （随后由 WorkBuddy AI 读取，为每个项目补写 reason 推荐理由）
  --stage publish  读取 JSON -> 写入企业微信智能表格（按本地台账幂等）-> 群机器人推送
  --stage all      无 AI 环节的直连模式（调试用，reason 为空）
"""
import argparse
import json
import os
import sys
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(BASE_DIR, "scripts"))

import gdgpo_spider  # noqa: E402
import wecom_client  # noqa: E402


def _out_path(cfg, label):
    return os.path.join(BASE_DIR, cfg["output"]["json_dir"], f"{label}.json")


def stage_crawl(date_str, start=None, end=None):
    cfg = gdgpo_spider.load_config()
    label, s_dt, e_dt = gdgpo_spider.resolve_window(
        argparse.Namespace(date=date_str, start=start, end=end))
    result = gdgpo_spider.run_collect(label, cfg, start_dt=s_dt, end_dt=e_dt)
    out_path = _out_path(cfg, label)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    st = result["stats"]
    print(f"[crawl] 命中 {st['fetched']} 条 → 有效 {st['passed']} / 淘汰 {st['rejected']} / "
          f"错误 {st['errors']} -> {out_path}")
    for e in result["errors"]:
        print(f"  [error] {e}", file=sys.stderr)
    unchecked = [p for p in result["projects"] if not p.get("keyword_checked")]
    if unchecked:
        print(f"  [warn] {len(unchecked)} 条未完成关键字校验（详情/附件缺失，已在 JSON 里标记）",
              file=sys.stderr)
    return out_path


def stage_publish(date_str):
    cfg = wecom_client.load_config()
    json_path = _out_path(cfg, date_str)
    if not os.path.exists(json_path):
        raise FileNotFoundError(f"未找到当日数据文件: {json_path}，请先执行 --stage crawl")
    with open(json_path, encoding="utf-8") as f:
        data = json.load(f)
    projects = data.get("projects", [])
    rejected_count = len(data.get("rejected", []))

    client = wecom_client.WeComClient(cfg)
    md = wecom_client.build_daily_markdown(date_str, projects, rejected_count,
                                           client.sheet_url)

    # 未配置 webhook：只打印简报预览
    if not client.webhook_ready:
        print("[publish] 未配置群机器人 webhook，跳过推送。以下为简报预览：\n")
        print(md)
        print("\n请在 scripts/config.yaml 填入 bot_webhook_key 后重跑 --stage publish")
        return

    # 写表：需要自建应用四项配置齐全，否则自动进入轻量模式
    if client.smartsheet_ready:
        ledger = wecom_client.load_ledger()
        fresh = wecom_client.filter_unwritten(projects, ledger)
        if len(fresh) != len(projects):
            print(f"[publish] 台账去重：{len(projects) - len(fresh)} 条此前已写入，跳过")
        rows = [wecom_client.project_to_row(p, date_str, seq=i + 1)
                for i, p in enumerate(fresh)]
        res = client.add_records(rows)
        wecom_client.save_ledger(
            wecom_client.mark_written(fresh, ledger, date_str))
        print(f"[publish] 智能表格写入 {res['added']} 条"
              + (f"，跳过空行 {len(res['skipped'])} 条" if res.get("skipped") else ""))
    else:
        print("[publish] 未配置自建应用/智能表格，进入轻量模式：仅推送群消息")

    md = wecom_client.build_daily_markdown(date_str, projects, rejected_count,
                                           client.sheet_url)
    print("[publish] 日报正文如下（同时用于群推送）：\n")
    print(md)
    print()
    client.push_markdown(md)
    print("[publish] 群消息已推送")

    # 附加推送当日 Excel（产物文件），失败不影响主消息
    if cfg.get("wecom", {}).get("push_excel", True) and projects:
        try:
            import export_xlsx
            xlsx_path, n = export_xlsx.export(date_str)
            client.push_file(xlsx_path)
            print(f"[publish] Excel 已推送（{n} 条 -> {os.path.basename(xlsx_path)}）")
        except Exception as exc:  # noqa: BLE001
            print(f"  [warn] Excel 生成/推送失败（不影响简报）: {exc}", file=sys.stderr)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", choices=["crawl", "publish", "all"], required=True)
    ap.add_argument("--date", default=datetime.now().strftime("%Y-%m-%d"))
    ap.add_argument("--start", help="补采区间开始 YYYY-MM-DD（与 --end 配套）")
    ap.add_argument("--end", help="补采区间结束 YYYY-MM-DD")
    args = ap.parse_args()

    if args.stage in ("crawl", "all"):
        stage_crawl(args.date, args.start, args.end)
    if args.stage in ("publish", "all"):
        stage_publish(args.date)


if __name__ == "__main__":
    main()
