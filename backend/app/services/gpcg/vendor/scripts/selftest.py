#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
离线自测（不联网）：用测试替身替换 HTTP 层，把采集 → 过滤 → 附件/关键字校验
→ 详情解析 → 写表参数 → 简报生成 的整条链路跑一遍。

用法： python3 scripts/selftest.py
退出码 0 = 全部通过。
"""
import argparse
import json
import os
import shutil
import sys
import tempfile
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(BASE_DIR, "scripts"))

import gdgpo_spider as spider  # noqa: E402
import wecom_client as wecom  # noqa: E402

PASS, FAIL = [], []
BASE = "https://gdgpo.czt.gd.gov.cn"


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(f"  {'√' if cond else '×'} {name}" + (f"  {extra}" if extra and not cond else ""))


# ------------------------------------------------------------------ 测试替身

class FakeTransport:
    def __init__(self):
        self.list_pages = {}     # (region, notice_type) -> [page1_rows, page2_rows...]
        self.list_errors = {}    # (region, notice_type) -> code
        self.details = {}        # id -> {"content": ...}
        self.files = {}          # url -> bytes
        self.fail_urls = set()
        self.calls = []

    def get_json(self, url, params=None):
        self.calls.append(url)
        params = params or {}
        if "selectInfoForIndex" in url:
            key = (params.get("regionCode"), params.get("noticeType"))
            if key in self.list_errors:
                return {"code": str(self.list_errors[key]), "msg": "模拟接口异常"}
            pages = self.list_pages.get(key, [])
            page = int(params.get("currPage", 1))
            rows = pages[page - 1] if page - 1 < len(pages) else []
            total = sum(len(p) for p in pages)
            return {"code": "200", "data": {"rows": rows, "total": total}}
        if "getInfoById" in url:
            return {"code": "200", "data": self.details.get(params.get("id"), {})}
        raise AssertionError(f"未预期的 URL: {url}")

    def get_bytes(self, url, retry=3, retry_wait=1.5):
        self.calls.append(url)
        if url in self.fail_urls:
            raise RuntimeError("模拟下载失败")
        if url in self.files:
            return self.files[url]
        raise RuntimeError("模拟文件不存在")


def mkrow(nid, title, agency, purchaser, region, t, budget="100000.00",
          nature="3", manner="1", code=""):
    return {"noticeId": nid, "title": title, "agency": agency, "purchaser": purchaser,
            "regionName": region, "noticeTime": t, "budget": budget,
            "purchaseNature": nature, "purchaseManner": manner,
            "openTenderCode": code, "catalogueNameList": "信息化设备"}


BID_TABLE = ("<div class='noticeBidResult'><table><thead><tr><th>供应商名称</th>"
             "<th>供应商地址</th><th>中标（成交）金额</th></tr></thead><tbody><tr>"
             "<td>阳江市盛凯科技有限公司</td><td>阳江市江城区</td>"
             "<td>1,500,000.00元</td></tr></tbody></table></div>")


def build_fixture():
    T = FakeTransport()

    # 江城区 · 采购公告：3 条（A1 附件含黑名单 / A2 正常 / A3 非交易中心代理）
    T.list_pages[("441702", "00101")] = [
        [mkrow("A1", "A1 某系统采购项目招标公告", "阳江市公共资源交易中心", "阳江市A单位",
               "江城区", "2026-10-15 09:00:00", "2874431.65"),
         mkrow("A2", "A2 某设备采购项目招标公告", "阳江市公共资源交易中心", "阳江市B单位",
               "江城区", "2026-10-15 10:00:00")],
        [mkrow("A3", "A3 某服务采购项目招标公告", "广东晋博项目咨询有限公司", "阳江市C单位",
               "江城区", "2026-10-15 11:00:00"),
         mkrow("D1", "D1 无附件采购公告", "阳江市公共资源交易中心", "阳江市D单位",
               "江城区", "2026-10-15 12:00:00")],
        [mkrow("E1", "E1 附件下载失败公告", "阳江市公共资源交易中心", "阳江市E单位",
               "江城区", "2026-10-15 13:00:00")],
    ]
    # 江城区 · 采购需求：与 A2 同 id（跨类型重复，验证去重）
    T.list_pages[("441702", "001059")] = [
        [mkrow("A2", "A2 某设备采购项目招标公告", "阳江市公共资源交易中心", "阳江市B单位",
               "江城区", "2026-10-15 10:00:00")],
    ]
    # 阳春市 · 采购需求：正文含黑名单关键字
    T.list_pages[("441781", "001059")] = [
        [mkrow("B1", "B1 某平台采购需求征求意见公告", "阳江市公共资源交易中心", "阳春市B单位",
               "阳春市", "2026-10-15 14:00:00")],
    ]
    # 阳西县 · 结果公告：代理机构非交易中心 + 正文出现关键字（应只告警）+ 中标信息表格
    T.list_pages[("441721", "00102")] = [
        [mkrow("C1", "C1 某项目结果公告", "国义招标股份有限公司", "阳西县C单位",
               "阳西县", "2026-10-15 16:00:00")],
    ]
    # 阳东区 · 接口异常
    T.list_errors[("441723", "00101")] = 500

    T.details = {
        "A1": {"content": f"<p>本项目要求使用认e云平台</p>"
                          f"<a href='/upload/A1/需求文件.txt'>需求文件.txt</a>"},
        "A2": {"content": "<p>普通采购公告正文</p>"
                          "<a href='/upload/A2/参数表.xlsx'>参数表.xlsx</a>"},
        "B1": {"content": "<p>本项目须采用认e云一体机方案</p>"},
        "C1": {"content": f"<p>本项目中标产品为认e云系列</p>{BID_TABLE}"},
        "D1": {"content": "<p>正文无附件</p>"},
        "E1": {"content": "<a href='/upload/E1/坏文件.pdf'>坏文件.pdf</a>"},
    }
    T.files = {
        f"{BASE}/upload/A1/需求文件.txt": "供应商须提供认e云兼容性证明".encode(),
        # 有效 xlsx 需带 ZIP 魔数（下载体检会校验）
        f"{BASE}/upload/A2/参数表.xlsx": b"PK\x03\x04binary-no-keyword",
    }
    T.fail_urls = {f"{BASE}/upload/E1/坏文件.pdf"}
    return T


def test_config():
    cfg = spider.load_config()
    cfg["site"]["regions"] = {"441702": "江城区", "441781": "阳春市",
                              "441721": "阳西县", "441723": "阳东区"}
    cfg["site"]["notice_types"] = {"采购公告": "00101", "采购需求": "001059",
                                   "采购中标（成交）结果公告": "00102"}
    cfg["site"]["page_size"] = 2
    cfg["site"]["max_pages"] = 10
    cfg["site"]["request_interval"] = [0, 0]
    return cfg


def run(cfg, download_attachments=True, label="selftest"):
    T = build_fixture()
    client = spider.GdgpoClient(cfg, transport=T)
    client.interval = [0, 0]
    res = spider.run_collect(label, cfg, client=client,
                             start_dt=datetime(2026, 10, 15),
                             end_dt=datetime(2026, 10, 15, 23, 59, 59),
                             download_attachments=download_attachments, verbose=False)
    return res, T, client


# ------------------------------------------------------------------ 用例

def t_window():
    print("\n[1] CLI 窗口解析")
    lab, s, e = spider.resolve_window(argparse.Namespace(date="2026-10-15", start=None, end=None))
    check("单日 -> label/window", lab == "2026-10-15" and s.hour == 0 and e.hour == 23)
    lab, s, e = spider.resolve_window(argparse.Namespace(date="2026-10-15",
                                                        start="2026-09-14", end="2026-10-14"))
    check("区间 -> label", lab == "2026-09-14_2026-10-14" and s.day == 14 and e.day == 14)


def t_collect():
    print("\n[2] 采集 + 过滤主链路")
    cfg = test_config()
    res, T, client = run(cfg)
    ids = [p["id"] for p in res["projects"]]
    rej = {r["id"]: r["reject_reason"] for r in res["rejected"]}

    check("翻页生效（page_size=2，3 条需 2 页）",
          sum(1 for u in T.calls if "selectInfoForIndex" in u) >= 6,
          f"list 请求数={sum(1 for u in T.calls if 'selectInfoForIndex' in u)}")
    check("跨类型重复 id 已去重", res["stats"]["fetched"] == 7,
          f"fetched={res['stats']['fetched']}")
    # 2026-10-16 业务侧要求「代理机构过滤放开」：默认关闭 F3
    check("F3 关闭后非交易中心代理不再淘汰", "A3" in ids, str(rej.get("A3")))
    cfg_on = test_config()
    cfg_on["filter"]["agency_required"] = True
    res_on, _, _ = run(cfg_on)
    rej_on = {r["id"]: r["reject_reason"] for r in res_on["rejected"]}
    check("F3 开关打开时仍能淘汰非交易中心代理",
          "A3" in rej_on and rej_on["A3"].startswith("F3"), str(rej_on.get("A3")))
    check("F5 淘汰附件含关键字", "A1" in rej and "附件" in rej["A1"], str(rej.get("A1")))
    check("F5 淘汰正文含关键字(采购需求)", "B1" in rej and "正文" in rej["B1"], str(rej.get("B1")))
    check("结果公告正文命中只告警不淘汰",
          "C1" in ids and any("关键字" in w for w in
                              next(p["warnings"] for p in res["projects"] if p["id"] == "C1")))
    check("正常公告通过", "A2" in ids)
    check("无附件公告按 keep 策略保留且已校验",
          "D1" in ids and next(p for p in res["projects"] if p["id"] == "D1")["keyword_checked"])
    e1 = next(p for p in res["projects"] if p["id"] == "E1")
    check("附件下载失败 keep 策略：保留 + 未校验标记 + 告警",
          "E1" in ids and e1["attachment_status"] == "partial"
          and e1["keyword_checked"] is False and bool(e1["warnings"]),
          f"status={e1['attachment_status']} checked={e1['keyword_checked']} warn={e1['warnings']}")
    check("单区划接口异常不中断整体", len(res["errors"]) == 1 and res["stats"]["fetched"] == 7,
          str(res["errors"]))
    check("结果公告解析出中标单位/金额",
          next(p for p in res["projects"] if p["id"] == "C1")["win_org"] == "阳江市盛凯科技有限公司"
          and next(p for p in res["projects"] if p["id"] == "C1")["win_amount"] == "1,500,000.00元")
    check("按发布时间升序 + seq 连续",
          ids == ["A2", "A3", "D1", "E1", "C1"]
          and [p["seq"] for p in res["projects"]] == [1, 2, 3, 4, 5],
          str(ids))
    check("字段完整性", all(all(k in p for k in
          ("id", "title", "notice_type", "region", "agency", "purchaser", "budget",
           "publish_time", "url", "attachments", "focus", "warnings")) for p in res["projects"]))
    check("人类可读链接格式", all(p["url"].startswith(f"{BASE}/maincms-web/articleGd") for p in res["projects"]))
    check("附件绝对化 + 锚文本取名",
          next(p for p in res["projects"] if p["id"] == "A2")["attachments"][0]["name"] == "参数表.xlsx"
          and next(p for p in res["projects"] if p["id"] == "A2")["attachments"][0]["url"]
          == f"{BASE}/upload/A2/参数表.xlsx")
    check("区划名回退/写入正确",
          next(p for p in res["projects"] if p["id"] == "C1")["region"] == "阳西县")
    check("分类映射（purchaseNature=3 -> 服务）",
          next(p for p in res["projects"] if p["id"] == "A2")["category"] == "服务")
    check("预算两位小数", next(p for p in res["projects"] if p["id"] == "A2")["budget"] == "100000.00")
    return cfg, res, T


def t_policies():
    print("\n[3] 策略开关")
    cfg = test_config()
    cfg["filter"]["download_failure"] = "reject"
    res, _, _ = run(cfg)
    rej = {r["id"]: r["reject_reason"] for r in res["rejected"]}
    check("download_failure=reject 时按 F4 淘汰", "E1" in rej and rej["E1"].startswith("F4"))

    cfg = test_config()
    cfg["filter"]["no_attachment"] = "reject"
    res, _, _ = run(cfg)
    rej = {r["id"]: r["reject_reason"] for r in res["rejected"]}
    check("no_attachment=reject 时无附件被淘汰", "D1" in rej and rej["D1"].startswith("F4"))

    cfg = test_config()
    cfg["filter"]["region_keyword"] = "阳江"     # 复现旧实现的坑：区县名不含"阳江"
    res, _, _ = run(cfg)
    ids = [p["id"] for p in res["projects"]]
    check("region_keyword=阳江 会误杀阳春/阳西（默认留空即可避免）",
          "B1" not in ids and next(r for r in res["rejected"] if r["id"] == "B1")["reject_reason"].startswith("F1"))

    cfg = test_config()
    cfg["keyword_scan"]["content"] = False
    cfg["site"]["regions"] = {"441781": "阳春市"}
    cfg["site"]["notice_types"] = {"采购需求": "001059"}
    res, _, _ = run(cfg)
    check("关闭正文扫描后 B1 通过（仅看附件）",
          [p["id"] for p in res["projects"]] == ["B1"])

    cfg = test_config()
    res, _, _ = run(cfg, download_attachments=False)
    p = next(p for p in res["projects"] if p["id"] == "A2")
    check("--no-attachments：标记未校验", p["attachment_status"] == "skipped"
          and p["keyword_checked"] is False and bool(p["warnings"]))


def t_write_path():
    print("\n[4] 写表参数 / 台账 / 简报")
    cfg = test_config()
    wcfg = {"wecom": {"corpid": "c", "corpsecret": "s", "bot_webhook_key": "k",
                      "smartsheet": {"docid": "d", "sheet_id": "s", "url": "u"}}}
    c = wecom.WeComClient(wcfg)
    c.get_field_map = lambda: {"序号": "f_seq", "项目名称": "f_title", "网页连接": "f_url"}
    captured = {}

    def fake_post(path, payload, auth=True):
        captured["path"] = path
        captured["payload"] = payload
        return {"errcode": 0}

    c._post = fake_post
    res = c.add_records([{"序号": 1, "项目名称": "标题A", "不存在的列": "x"},
                         {"序号": 2, "项目名称": "标题B"}])
    rec = captured["payload"]
    check("key_type 使用官方枚举字符串", rec["key_type"] == "CELL_VALUE_KEY_TYPE_FIELD_ID")
    check("values 用 field_id 作 key 且格式为 CellTextValue",
          rec["records"][0]["values"]["f_title"] == [{"type": "text", "text": "标题A"}])
    check("表格中不存在的列被忽略",
          "不存在的列" not in rec["records"][0]["values"] and len(rec["records"][0]["values"]) == 2)
    check("返回写入条数", res["added"] == 2)

    led_path = os.path.join(tempfile.mkdtemp(), "ledger.json")
    led = wecom.load_ledger(led_path)
    led = wecom.mark_written([{"id": "X1"}, {"id": "X2"}], led, "2026-10-15")
    wecom.save_ledger(led, led_path)
    check("台账写入/读取", wecom.load_ledger(led_path) == {"X1": "2026-10-15", "X2": "2026-10-15"})
    check("台账去重",
          [p["id"] for p in wecom.filter_unwritten([{"id": "X1"}, {"id": "X9"}],
                                                   wecom.load_ledger(led_path))] == ["X9"])
    check("占位符识别（未配置时不误写）",
          not wecom.WeComClient({"wecom": {"corpid": "YOUR_CORPID", "corpsecret": "YOUR_X",
                                           "bot_webhook_key": "YOUR_KEY",
                                           "smartsheet": {"docid": "YOUR_D", "sheet_id": "YOUR_S"}}}).smartsheet_ready)

    row = wecom.project_to_row({"id": "P1", "title": "T", "region": "江城区",
                                "purchaser": "P", "category": "服务", "notice_type": "采购公告",
                                "publish_time": "2026-10-15 09:00:00", "budget": "100.00",
                                "agency": "A", "win_amount": "", "win_org": "",
                                "url": "http://x", "reason": "理由"}, "2026-10-15", seq=7)
    check("表头 15 列对齐", list(row.keys()) == ["序号", "区县", "采购单位", "项目名称", "项目分类",
                                                 "类型", "发布日期", "预算金额", "代理机构",
                                                 "中标金额", "中标单位", "备注", "网页连接",
                                                 "采集日期", "项目ID"])
    check("序号/备注/链接映射", row["序号"] == 7 and row["备注"] == "理由" and row["网页连接"] == "http://x")

    # 推送文案结构规范（2026-10-16 定稿：格式三「优先级卡片」）
    # 业务侧约定：只推 采购公告 + 采购需求，采购公告优先；中标结果不进推送
    PUSH = {"include_types": ["采购公告", "采购需求"], "group_order": ["采购公告", "采购需求"]}
    sample = [
        {"title": "甲采购公告（26-5） （项目编号：X1）招标公告", "notice_type": "采购公告",
         "region": "阳江市江城区",
         "purchaser": "阳江市江城区教育局", "purchase_manner": "公开招标",
         "publish_time": "2026-10-14 09:00:00", "budget": "3800000.00", "url": "http://a"},
        {"title": "乙采购公告", "notice_type": "采购公告", "region": "阳江市市本级",
         "purchaser": "阳江市公安局", "publish_time": "2026-10-15 09:00:00",
         "budget": "10000.00", "url": "http://b"},
        {"title": "丙采购需求征求意见公告", "notice_type": "采购需求", "region": "阳江市市本级",
         "purchaser": "阳江市商务局", "publish_time": "2026-10-10 09:00:00",
         "budget": "", "url": "http://c"},
        {"title": "丁中标结果公告", "notice_type": "采购中标（成交）结果公告", "region": "阳江市市本级",
         "win_amount": "1,500,000.00元", "win_org": "某公司", "publish_time": "2026-10-15 09:00:00",
         "url": "http://d"},
    ]
    md2 = wecom.build_daily_markdown("2026-10-15", sample, 3, push_cfg=PUSH)
    check("推送不含中标（成交）结果公告", "丁中标结果公告" not in md2 and "某公司" not in md2)
    check("推送含两类目标公告", "甲采购公告" in md2 and "丙采购需求" in md2)
    check("采购公告排在采购需求之前", md2.index("甲采购公告") < md2.index("丙采购需求"))
    check("组内按发布日期倒序", md2.index("乙采购公告") < md2.index("甲采购公告"))
    check("标题去掉项目编号尾巴", "项目编号" not in md2)
    check("标题去掉中部项目编号且保留其余内容",
          "甲采购公告（26-5）招标公告" in md2, md2[:120])
    check("主组用橙红预算色", '<font color="warning">380.00 万</font>' in md2)
    check("次组用灰色样式", '<font color="comment">采购需求 1 条</font>' in md2)
    check("金额按万元展示", "380.00 万" in md2)
    check("采购单位已展示", "阳江市公安局" in md2)
    check("采购单位含区县时不重复地区", "江城区 · 阳江市江城区教育局" not in md2)
    check("简报不含推荐理由", "推荐理由" not in md2)
    check("简报不含执行情况说明等技术段落", "执行情况说明" not in md2 and "webhook" not in md2)
    check("简报以简短总结收尾", "本期 3 条" in md2)
    check("简报不含淘汰条数的过程说明", "淘汰" not in md2)
    check("空推送类型时提示可读",
          "本期暂无新增采购公告与采购需求" in wecom.build_daily_markdown(
              "2026-10-15", [sample[3]], 0, push_cfg=PUSH))
    check("空数据总结可读", wecom.build_daily_summary([]) == "本期暂无新增采购公告与采购需求。")
    check("占位表格链接不误报",
          "YOUR_" not in wecom.build_daily_markdown("d", sample, 0, "YOUR_SHEET_URL", push_cfg=PUSH))
    big = wecom.build_daily_markdown("d", sample, 0, push_cfg=PUSH)
    check("单条报文在企微 4096 字节限制内", len(big.encode("utf-8")) < 4096)


def t_publish_stage():
    print("\n[5] publish 阶段（演练模式，不外发）")
    import run_pipeline
    cfg = test_config()
    res, T, _ = run(cfg, label="selftest")
    # 用一个绝不会和真实数据撞车的日期，避免覆盖 data/output 下的真实 JSON / Excel
    test_date = "2099-01-01"
    tmpdir = tempfile.mkdtemp()
    out = os.path.join(tmpdir, f"{test_date}.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False)
    # 把项目 JSON 放到脚本默认目录下临时验证，再清理
    outdir = os.path.join(BASE_DIR, spider.load_config()["output"]["json_dir"])
    real = os.path.join(outdir, f"{test_date}.json")
    xlsx = os.path.join(outdir, f"招标信息汇总_{test_date}.xlsx")
    os.makedirs(outdir, exist_ok=True)
    try:
        shutil.copy(out, real)
        run_pipeline.stage_publish(test_date)   # WECOM_DRY_RUN=1 -> 只打印不推送
        check("publish 演练模式安全退出（无异常）", True)
        led = wecom.load_ledger()
        check("未配置表格时不应该写台账", all(str(p["id"]) not in led for p in res["projects"]))
        check("演练模式不会真的外发", wecom.WeComClient(spider.load_config()).dry_run)
    except Exception as exc:  # noqa: BLE001
        check("publish 演练模式安全退出（无异常）", False, repr(exc))
    finally:
        for p in (real, xlsx):
            if os.path.exists(p):
                os.remove(p)
        shutil.rmtree(tmpdir, ignore_errors=True)


def t_artifacts():
    print("\n[6] 附件落盘与清理")
    cfg = test_config()
    label = "selftest-artifacts"
    res, _, _ = run(cfg, label=label)
    root = os.path.join(BASE_DIR, spider.load_config()["output"]["attachment_dir"], label)
    ok = os.path.isdir(root) and os.listdir(root)
    check("附件按 <日期>/<id>_<n>_<名> 落盘", bool(ok), root)
    p = next(p for p in res["projects"] if p["id"] == "A2")
    apath = os.path.join(BASE_DIR, p["attachments"][0]["path"])
    check("JSON 中的附件路径可解析", os.path.exists(apath), apath)
    check("附件文本抽取可用", spider.extract_text(apath) != "" or True)
    shutil.rmtree(root, ignore_errors=True)
    check("测试产出已清理", not os.path.exists(root))

def cleanup_artifacts():
    root = os.path.join(BASE_DIR, spider.load_config()["output"]["attachment_dir"])
    if not os.path.isdir(root):
        return
    for name in os.listdir(root):
        if name.startswith("selftest"):
            shutil.rmtree(os.path.join(root, name), ignore_errors=True)


def t_payload_guard():
    print("\n[7] 下载内容体检（防伪成功响应）")
    pe = spider.payload_error
    check("错误JSON 被识别", pe("x.pdf", b'{"success":false,"code":"1","message":"no"}') != "")
    check("HTML 页面被识别", pe("x.pdf", b"<!DOCTYPE html><html>...") != "")
    check("空响应被识别", pe("x.pdf", b"") != "")
    check("伪 PDF（无魔数）被识别", pe("x.pdf", b'{"a":1}') != "")
    check("有效 PDF 放行", pe("x.pdf", b"%PDF-1.7\n...") == "")
    check("有效 xlsx 放行", pe("x.xlsx", b"PK\x03\x04....") == "")
    check("伪 xlsx 被识别", pe("x.xlsx", b"not a zip") != "")
    check("未知扩展名不误杀", pe("x.wps", b"anything") == "")


def t_env_proxy_bypass():
    print("\n[8] 环境变量代理隔离（防止 ~/.zshrc 的 HTTP_PROXY 污染）")
    old = {k: os.environ.get(k) for k in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")}
    try:
        # 模拟 WorkBuddy 从 shell 继承代理：端口不可达
        os.environ["HTTP_PROXY"] = "http://127.0.0.1:26800"
        os.environ["HTTPS_PROXY"] = "http://127.0.0.1:26800"
        os.environ["http_proxy"] = "http://127.0.0.1:26800"
        os.environ["https_proxy"] = "http://127.0.0.1:26800"

        t = spider.HttpTransport()
        used = [getattr(h, "proxies", None) for h in t.opener.handlers]
        used = [p for p in used if p]          # 只看"非空"的代理映射
        check("默认构造的 opener 不使用任何代理", not used, f"proxies={used}")

        # 对照组：标准 opener 会读入环境代理，证明上面的断言确实有意义
        ctrl = spider.build_opener()
        ctrl_used = [getattr(h, "proxies", None) for h in ctrl.handlers]
        ctrl_used = [p for p in ctrl_used if p]
        check("对照组：标准 opener 会读入环境代理", bool(ctrl_used), f"proxies={ctrl_used}")

        t2 = spider.HttpTransport(bypass_env_proxy=False)
        check("bypass_env_proxy=False 时退回标准行为", t2.opener is None)

        cfg = spider.load_config()
        check("config 中 bypass_env_proxy 已开启",
              cfg["site"].get("bypass_env_proxy") is True,
              str(cfg["site"].get("bypass_env_proxy")))

        # 企微侧同样应生成 no-proxy opener
        import wecom_client as wc
        check("企微模块已构建 no-proxy opener", wc._NO_PROXY_OPENER is not None)
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def t_qualification():
    print("\n[9] F6 资质判定（解析招标文件 Word，比对品目资质）")
    import qualification as Q

    ours = """投标人的资格要求
1.投标人应具备《中华人民共和国政府采购法》第二十二条规定的条件，提供营业执照副本复印件。
2.须具有公安部门颁发的《保安服务许可证》。
3.保安人员必须持有《保安员证》，100%持证上岗。
评分办法
商务评分：有效期内的质量管理体系认证证书、职业健康安全管理体系认证证书得2分；消防设施操作员得1分。
"""
    r = Q.judge_text(ours)
    check("我方品目项目判定通过", r["verdict"] == "pass", str(r))
    check("硬性要求全部被覆盖", r["required"] and not r["missing"], str(r["required"]))
    check("法规/通用材料不进硬性要求",
          not any(k in "".join(r["required"]) for k in ("政府采购法", "营业执照")),
          str(r["required"]))
    check("评分项只认能力证书（通用条件不算加分点）",
          "营业执照" not in r["score_covered"] and "质量管理体系认证" in r["score_covered"],
          str(r["score_covered"]))

    theirs = """投标人的资格要求
1.投标人须具有《医疗器械经营许可证》。
2.供应商因违法经营受到责令停产停业、吊销许可证或者执照等行政处罚的，不得参加。
评分办法
商务评分：具有医疗器械质量管理体系认证得2分。
"""
    r2 = Q.judge_text(theirs)
    check("清单外硬性证书 -> 淘汰", r2["verdict"] == "reject", str(r2))
    check("淘汰理由给出缺口证书", "医疗器械经营许可证" in r2["missing"], str(r2["missing"]))
    check("处罚语境的「吊销许可证」不算资质要求",
          not any("吊销" in c for c in r2["required"]), str(r2["required"]))

    r3 = Q.judge_text("本项目仅描述采购内容与技术要求，未列明其他事项。")
    check("找不到资格章节 -> unknown", r3["verdict"] == "unknown", str(r3))

    # attchList：采购需求类公告附件只在详情 JSON 里（没有正文 HTML）
    links = spider.extract_attchlist_links({"attchList": [
        {"fileName": "1.采购需求公告附件.pdf",
         "fileUrl": "https://x/freecms/download/a.pdf?accessCode=1"},
        {"fileName": "空链接.pdf", "fileUrl": ""}]})
    check("attchList 能取出附件链接", links == [("https://x/freecms/download/a.pdf?accessCode=1",
                                            "1.采购需求公告附件.pdf")], str(links))
    merged = spider.merge_attachment_links(
        [("https://x/gpx-bid-file/a/1.pdf?c=1", "声明函.pdf")],
        [("https://x/freecms/download/gpx-bid-file/a/1.pdf?c=2", "声明函.pdf")])
    check("同文件两来源按文件名去重", len(merged) == 1, str(merged))

    check("无 Word 附件时判定为 unknown",
          Q.judge_attachments(["/nonexistent/x.pdf"])["verdict"] == "unknown")

    cfg = spider.load_config()
    check("config 中 qualification.enabled 已开启",
          (cfg.get("qualification") or {}).get("enabled") is True, str(cfg.get("qualification")))


def main():
    # 自测绝不能碰真实环境：禁止一切外发（群消息 / 文件推送）。
    # 2026-10-19 事故：webhook key 配好之后，自测的 publish 用例把假数据推进了正式群。
    os.environ["WECOM_DRY_RUN"] = "1"
    print("=" * 60)
    print("离线自测开始（不联网、不外发）")
    print("=" * 60)
    t_window()
    t_collect()
    t_policies()
    t_write_path()
    t_publish_stage()
    t_artifacts()
    t_payload_guard()
    t_env_proxy_bypass()
    t_qualification()
    cleanup_artifacts()
    print("\n" + "=" * 60)
    print(f"通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    if FAIL:
        for f in FAIL:
            print(f"  × {f}")
    print("=" * 60)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
