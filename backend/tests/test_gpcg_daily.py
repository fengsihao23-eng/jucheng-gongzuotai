"""阳江政府采购日报云端自动化测试：推理、分段、选人推送配置、双渠道发布与定时任务。"""
from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import patch

import docx
from sqlalchemy import select

from app.integration.wecom import mock as wecom_mock
from app.jobs import load_all, registry
from app.models import LogOperation, SysNotify, SysUser
from app.services.gpcg import config_store, pipeline, reasoner


def _make_fake_client():
    class _Client:
        base = "https://gdgpo.czt.gd.gov.cn"
        stats = {"list_requests": 0, "detail_requests": 0, "attachment_requests": 0}

        def query(self, region_code, notice_type, start_time, end_time):
            if region_code == "441701" and notice_type == "00101":
                return ([
                    {
                        "noticeId": "N-BID-1",
                        "title": "阳江市某单位信息化设备采购项目招标公告（项目编号：YJ-2026-01）",
                        "agency": "阳江市公共资源交易中心",
                        "purchaser": "阳江市市本级政务服务中心",
                        "regionName": "阳江市市本级",
                        "noticeTime": "2026-10-19 10:00:00",
                        "budget": "1500000.00",
                        "purchaseNature": "1",
                        "purchaseManner": "1",
                        "openTenderCode": "YJ-2026-01",
                    },
                    {
                        "noticeId": "N-BLACK-1",
                        "title": "阳江市某学校认e云平台采购公告",
                        "agency": "阳江市公共资源交易中心",
                        "purchaser": "阳江市某中学",
                        "regionName": "阳江市市本级",
                        "noticeTime": "2026-10-19 11:00:00",
                        "budget": "500000.00",
                        "purchaseNature": "3",
                        "purchaseManner": "6",
                        "openTenderCode": "YJ-2026-02",
                    },
                ], 2)
            if region_code == "441702" and notice_type == "00102":
                return ([
                    {
                        "noticeId": "N-WIN-1",
                        "title": "江城区某项目结果公告",
                        "agency": "广东某代理有限公司",
                        "purchaser": "江城区某局",
                        "regionName": "江城区",
                        "noticeTime": "2026-10-19 16:00:00",
                        "budget": "800000.00",
                        "purchaseNature": "3",
                        "purchaseManner": "6",
                        "openTenderCode": "YJ-2026-03",
                    },
                ], 1)
            return ([], 0)

        def fetch_detail(self, notice_id):
            if notice_id == "N-BID-1":
                return {
                    "content": "<p>公开招标，预算150万元，交货期30天。</p>",
                    "attchList": [{"fileName": "招标文件.docx", "fileUrl": "https://example.invalid/bid.docx"}],
                }
            if notice_id == "N-BLACK-1":
                return {"content": "<p>本项目须对接认e云平台。</p>", "attchList": []}
            if notice_id == "N-WIN-1":
                return {
                    "content": (
                        "<table><thead><tr><th>供应商名称</th><th>中标（成交）金额</th></tr></thead>"
                        "<tbody><tr><td>阳江某科技公司</td><td>790,000.00元</td></tr></tbody></table>"
                    ),
                    "attchList": [],
                }
            return {}

        def download(self, url, dest):
            Path(dest).parent.mkdir(parents=True, exist_ok=True)
            d = docx.Document()
            d.add_paragraph("一、项目概况：预算150万元，交货期30天。")
            d.add_paragraph("二、供应商资格要求：须具备营业执照及质量管理体系认证证书。")
            d.add_paragraph("三、评分办法：商务20分、技术50分、价格30分。")
            d.save(dest)
            return True, ""

        def human_link(self, notice_id):
            return f"https://gdgpo.czt.gd.gov.cn/maincms-web/articleGd?type=article&id={notice_id}"

        def _sleep(self, *args, **kwargs):
            return None

    return _Client()


def test_split_markdown_chunks_respects_utf8_bytes():
    cards = [
        f"> **阳江市某部门第{i}批信息化设备及安全巡航监测系统采购项目招标公告**\n"
        f"> <font color=\"warning\">{100 + i}.00 万</font>\n"
        f"> 市本级 · 阳江市某机关单位 · 公开招标 · 2026-10-19 ｜ [查看详情](https://gdgpo.czt.gd.gov.cn/a?id={i})"
        for i in range(1, 20)
    ]
    md = "## 阳江政府采购日报 2026-10-19\n昨日新增 20 条 · 符合筛选条件 19 条\n\n" + "\n\n".join(cards)
    chunks = pipeline.split_markdown_chunks(md, max_bytes=1950, continuation_title="阳江政府采购日报 2026-10-19")
    assert len(chunks) >= 2
    for c in chunks:
        assert len(c.encode("utf-8")) <= 1950
    assert "第1批" in chunks[0]
    assert "第19批" in chunks[-1]
    assert "续 2/" in chunks[1]


def test_reasoner_uses_deepseek_model_and_falls_back(tmp_path):
    doc_path = tmp_path / "data" / "attachments" / "2026-10-19" / "bid.docx"
    doc_path.parent.mkdir(parents=True, exist_ok=True)
    d = docx.Document()
    d.add_paragraph("最高限价：150万元，服务期1年。评分办法：商务30/技术50/价格20。")
    d.save(doc_path)

    projects = [
        {
            "id": "P1",
            "title": "测试信息化项目",
            "notice_type": "采购公告",
            "region": "江城区",
            "purchaser": "江城区某局",
            "budget": "1500000.00",
            "attachments": [{"name": "招标文件.docx", "path": "data/attachments/2026-10-19/bid.docx"}],
            "qualification": {"verdict": "pass", "note": "资格要求 1 项均在能力范围内"},
        },
        {
            "id": "P2",
            "title": "测试结果公告",
            "notice_type": "采购中标（成交）结果公告",
            "region": "阳春市",
            "purchaser": "阳春某单位",
            "budget": "500000.00",
            "win_org": "某公司",
            "win_amount": "495,000.00元",
            "attachments": [],
        },
    ]

    called_models: list[str] = []
    prompts_seen: list[str] = []

    def fake_complete(system, user, **kwargs):
        called_models.append(kwargs.get("model"))
        prompts_seen.append(user)
        if "测试信息化项目" in user:
            return "江城信息化项目预算150万、服务期1年，商务30/技术50/价20，资质达标建议重点跟进。"
        return None

    with patch("app.services.gpcg.reasoner.llm.complete", side_effect=fake_complete):
        stats = reasoner.enrich_reasons(projects, base_dir=tmp_path, model_name="deepseek-v4.1-flash-1214")

    assert called_models == ["deepseek-v4.1-flash-1214", "deepseek-v4.1-flash-1214"]
    assert "商务30/技术50/价格20" in prompts_seen[0]
    assert stats["llm_ok"] == 1
    assert stats["fallback"] == 1
    assert "预算150万" in projects[0]["reason"]
    assert "某公司" in projects[1]["reason"]


def test_admin_gpcg_config_api_masks_webhooks_and_audit(client, db, login):
    # 普通非管理员应被拒绝
    staff_headers = login("chenjing")
    r_deny = client.get("/api/v1/admin/gpcg/config", headers=staff_headers)
    assert r_deny.status_code == 403

    admin_headers = login("admin")
    users = list(db.scalars(select(SysUser).where(SysUser.status == 1, SysUser.workbench_enabled.is_(True)).limit(3)))
    assert len(users) >= 2
    selected_ids = [users[0].id, users[1].id]

    secret_key = "test-secret-webhook-9988"
    r_put = client.put(
        "/api/v1/admin/gpcg/config",
        headers=admin_headers,
        json={
            "group_enabled": True,
            "workbench_enabled": True,
            "push_excel": True,
            "llm_model": "deepseek-v4.1-flash-1214",
            "recipient_user_ids": selected_ids,
            "groups": [{"name": "社会投标项目群", "key": secret_key, "enabled": True}],
        },
    )
    assert r_put.status_code == 200, r_put.text
    data = r_put.json()["data"]
    assert data["recipient_user_ids"] == selected_ids
    assert len(data["groups"]) == 1
    assert data["groups"][0]["key_hint"] == "尾号 9988"
    assert secret_key not in json.dumps(data, ensure_ascii=False)

    # 校验文件权限为 0600 且包含真实 key
    wh_path = config_store.webhooks_path()
    assert (os.stat(wh_path).st_mode & 0o777) == 0o600
    assert config_store.load_webhook_groups()[0].key == secret_key

    # 留空 key 保存时应保留原 key
    gid = data["groups"][0]["id"]
    r_put2 = client.put(
        "/api/v1/admin/gpcg/config",
        headers=admin_headers,
        json={
            "group_enabled": True,
            "workbench_enabled": True,
            "push_excel": True,
            "llm_model": "deepseek-v4.1-flash-1214",
            "recipient_user_ids": [selected_ids[0]],
            "groups": [{"id": gid, "name": "社会投标项目群(主)", "key": "", "enabled": True}],
        },
    )
    assert r_put2.status_code == 200, r_put2.text
    assert config_store.load_webhook_groups()[0].key == secret_key
    assert config_store.load_webhook_groups()[0].name == "社会投标项目群(主)"

    # 审计日志中绝不能出现 webhook 明文 key
    audit = db.scalar(select(LogOperation).where(LogOperation.action == "gpcg.config.update").order_by(LogOperation.id.desc()))
    assert audit is not None
    assert secret_key not in json.dumps(audit.after or {}, ensure_ascii=False)


def test_pipeline_end_to_end_dual_channel_push(db):
    users = list(db.scalars(select(SysUser).where(SysUser.status == 1, SysUser.workbench_enabled.is_(True)).limit(2)))
    assert len(users) == 2
    config_store.update_config(db, {
        "group_enabled": True,
        "workbench_enabled": True,
        "push_excel": True,
        "llm_model": "deepseek-v4.1-flash-1214",
        "recipient_user_ids": [u.id for u in users],
        "groups": [{"name": "社会投标项目群", "key": "mock-group-key-1234", "enabled": True}],
    })
    db.commit()

    pushed_groups: list[tuple[str, str, str]] = []

    def fake_push_md(self, content):
        pushed_groups.append((self.webhook_key, "markdown", content))
        return {"errcode": 0}

    def fake_push_file(self, path, filename=None):
        pushed_groups.append((self.webhook_key, "file", os.path.basename(path)))
        return {"errcode": 0}

    before_outbox = len(wecom_mock.read_outbox(limit=500))

    with pipeline._vendor_runtime(config_store.data_root()) as mods:
        wecom_cls = mods["wecom"].WeComClient

    with (
        patch("app.services.gpcg.reasoner.llm.complete", return_value="市本级信息化设备招标预算150万、交货期30天，商务20/技术50/价30，资质达标建议跟进。"),
        patch.object(wecom_cls, "push_markdown", fake_push_md),
        patch.object(wecom_cls, "push_file", fake_push_file),
    ):
        res = pipeline.run_daily_pipeline(
            db,
            date_str="2026-10-19",
            dry_run=False,
            force_reason=True,
            crawl_client=_make_fake_client(),
        )

    assert res["status"] == "success"
    assert res["rows"] == 2  # 采购公告1 + 中标结果1（认e云已被 F5 淘汰）
    assert res["full_count"] == 3  # 全量表包含全部 3 条
    assert res["reason_stats"]["llm_ok"] == 2
    assert Path(res["xlsx_path"]).is_file()
    assert Path(res["xlsx_path"]).name == "招标信息汇总.xlsx"

    # 日报正文只推采购公告，不推中标结果，不出现推荐理由
    assert "阳江市某单位信息化设备采购项目招标公告" in res["markdown"]
    assert "江城区某项目结果公告" not in res["markdown"]
    assert "商务20/技术50/价30" not in res["markdown"]

    # 渠道 A：群机器人收到 1 条 markdown + 1 份 Excel
    assert len(pushed_groups) == 2
    assert pushed_groups[0][0] == "mock-group-key-1234"
    assert pushed_groups[0][1] == "markdown"
    assert pushed_groups[1] == ("mock-group-key-1234", "file", "招标信息汇总.xlsx")

    # 渠道 B：聚成工作台自建应用给选定 2 人发了 markdown + file
    outbox = wecom_mock.read_outbox(limit=500)[before_outbox:]
    expected_uids = [u.wecom_userid for u in users]
    assert any(m["type"] == "markdown" and m["to"] == expected_uids and "阳江政府采购日报 2026-10-19" in m["content"] for m in outbox)
    assert any(m["type"] == "file" and m["to"] == expected_uids and m["filename"] == "招标信息汇总.xlsx" for m in outbox)

    # 站内通知与企微通知留痕
    inapp = list(db.scalars(select(SysNotify).where(
        SysNotify.msg_type == pipeline.MSG_TYPE,
        SysNotify.ref_id == "2026-10-19",
        SysNotify.channel == "inapp",
    )))
    assert {n.user_id for n in inapp} == {u.id for u in users}
    assert "<font" not in inapp[0].content


def test_pipeline_zero_new_day_still_pushes_criteria_and_monthly_excel(db):
    users = list(db.scalars(select(SysUser).where(SysUser.status == 1, SysUser.workbench_enabled.is_(True)).limit(2)))
    config_store.update_config(db, {
        "group_enabled": True,
        "workbench_enabled": True,
        "push_excel": True,
        "llm_model": "deepseek-v4.1-flash-1214",
        "recipient_user_ids": [u.id for u in users],
        "groups": [{"name": "社会投标项目群", "key": "mock-group-key-0000", "enabled": True}],
    })
    db.commit()

    class _EmptyClient:
        base = "https://gdgpo.czt.gd.gov.cn"
        stats = {"list_requests": 0, "detail_requests": 0, "attachment_requests": 0}

        def query(self, *args, **kwargs):
            return ([], 0)

        def fetch_detail(self, *args, **kwargs):
            return {}

        def human_link(self, notice_id):
            return ""

        def _sleep(self, *args, **kwargs):
            return None

    pushed_groups: list[tuple[str, str, str]] = []
    before_outbox = len(wecom_mock.read_outbox(limit=500))

    with pipeline._vendor_runtime(config_store.data_root()) as mods:
        wecom_cls = mods["wecom"].WeComClient

    with (
        patch.object(pipeline, "_probe_connectivity", return_value=(True, "抽查正常")),
        patch.object(wecom_cls, "push_markdown", lambda self, content: pushed_groups.append((self.webhook_key, "markdown", content)) or {"errcode": 0}),
        patch.object(wecom_cls, "push_file", lambda self, path, filename=None: pushed_groups.append((self.webhook_key, "file", os.path.basename(path))) or {"errcode": 0}),
    ):
        res = pipeline.run_daily_pipeline(
            db,
            date_str="2026-10-18",
            dry_run=False,
            crawl_client=_EmptyClient(),
        )

    assert res["status"] == "success"
    assert res["rows"] == 0
    assert "收录标准" in res["markdown"]
    assert "昨天网站还没有发布新公告" in res["markdown"]
    assert len(pushed_groups) == 2
    assert pushed_groups[1][2] == "招标信息汇总.xlsx"

    outbox = wecom_mock.read_outbox(limit=500)[before_outbox:]
    expected_uids = [u.wecom_userid for u in users]
    assert any(m["type"] == "markdown" and m["to"] == expected_uids and "收录标准" in m["content"] for m in outbox)
    assert any(m["type"] == "file" and m["to"] == expected_uids and m["filename"] == "招标信息汇总.xlsx" for m in outbox)


def test_job_registered_with_daily_1430_schedule_and_idempotency():
    load_all()
    assert "yangjiang_gpcg_daily" in registry.JOBS
    jd = registry.JOBS["yangjiang_gpcg_daily"]
    assert jd.cron == {"hour": 14, "minute": 30}
    assert jd.idempotency({"date": "2026-12-29"}) == "yangjiang_gpcg_daily:2026-12-29"
    assert jd.idempotency({"date": "2026-12-29", "dry_run": True}) is None
