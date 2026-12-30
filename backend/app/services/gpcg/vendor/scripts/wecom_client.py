#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
企业微信对接模块（标准库 urllib 实现，零第三方依赖）：
1) 自建应用 access_token 获取与缓存
2) 智能表格（SmartSheet）记录写入：列名 -> field_id 自动映射，分批追加
3) 本地写入台账（企微当前不开放"读表"能力，故用本地台账实现幂等，避免重复写入）
4) 群机器人 webhook markdown 推送

接口事实（官方文档核对）：
  - gettoken:        GET  /cgi-bin/gettoken
  - get_fields:      POST /cgi-bin/wedoc/smartsheet/get_fields   -> {"fields":[{"field_id","field_title"}]}
  - add_records:     POST /cgi-bin/wedoc/smartsheet/add_records
       body: {"docid","sheet_id","key_type":"CELL_VALUE_KEY_TYPE_FIELD_ID",
              "records":[{"values":{FIELD_ID:[{"type":"text","text":"..."}]}}]}
       key_type 必须是上述枚举字符串，不能传 0
  - 群机器人:        POST /cgi-bin/webhook/send?key=KEY
"""
import json
import os
import re
import time
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener, urlopen

import yaml

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(BASE_DIR, "scripts", "config.yaml")
TOKEN_CACHE = os.path.join(BASE_DIR, "data", ".wecom_token.json")
LEDGER_PATH = os.path.join(BASE_DIR, "data", ".written_ids.json")

QYAPI = "https://qyapi.weixin.qq.com"

# 与采集层一致：默认绕开环境变量代理（~/.zshrc 里的 HTTP_PROXY 会随 WorkBuddy
# 继承进来，代理未运行时企微接口会直接 ECONNREFUSED）。设 GDGPO_USE_ENV_PROXY=1
# 可恢复标准行为（走系统/环境代理）。
_NO_PROXY_OPENER = None
if os.environ.get("GDGPO_USE_ENV_PROXY", "") not in ("1", "true", "True"):
    _NO_PROXY_OPENER = build_opener(ProxyHandler({}))


def load_config(path=CONFIG_PATH):
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def _http(url, data=None, method="GET", timeout=30):
    """最小的 HTTP 调用：data 为 dict 时按 JSON POST。"""
    body = None
    headers = {"User-Agent": "gdgpo-pipeline/1.0"}
    if data is not None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
        method = "POST"
    req = Request(url, data=body, headers=headers, method=method)
    opener = _NO_PROXY_OPENER
    if opener is not None:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "ignore")
    else:
        with urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "ignore")
    try:
        return json.loads(raw)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"响应不是合法 JSON: {exc} | 原始: {raw[:200]}")


class WeComClient:
    def __init__(self, cfg):
        w = cfg["wecom"]
        self.corpid = str(w.get("corpid", ""))
        self.corpsecret = str(w.get("corpsecret", ""))
        sm = w.get("smartsheet") or {}
        self.docid = str(sm.get("docid", ""))
        self.sheet_id = str(sm.get("sheet_id", ""))
        self.sheet_url = sm.get("url", "")
        self.webhook_key = str(w.get("bot_webhook_key", ""))
        # 演练模式：设了环境变量 WECOM_DRY_RUN=1 时，所有外发动作只打印不真发。
        # 自测（selftest.py）必须开启，否则会把测试样本推进正式群（2026-10-19 踩过）。
        self.dry_run = str(os.environ.get("WECOM_DRY_RUN", "")).strip().lower() in ("1", "true", "yes")

    # ---------- 占位判定 ----------
    @staticmethod
    def _is_placeholder(v):
        return (not v) or str(v).startswith("YOUR_")

    @property
    def webhook_ready(self):
        return not self._is_placeholder(self.webhook_key)

    @property
    def smartsheet_ready(self):
        return not any(self._is_placeholder(x)
                       for x in (self.corpid, self.corpsecret, self.docid, self.sheet_id))

    # ---------- token ----------
    def access_token(self):
        if os.path.exists(TOKEN_CACHE):
            try:
                cache = json.load(open(TOKEN_CACHE, encoding="utf-8"))
                if cache.get("expires_at", 0) > time.time() + 60 and cache.get("access_token"):
                    return cache["access_token"]
            except Exception:  # noqa: BLE001
                pass
        r = _http(f"{QYAPI}/cgi-bin/gettoken?" + urlencode(
            {"corpid": self.corpid, "corpsecret": self.corpsecret}))
        if r.get("errcode") != 0:
            raise RuntimeError(f"gettoken 失败: {r}")
        token = r["access_token"]
        os.makedirs(os.path.dirname(TOKEN_CACHE), exist_ok=True)
        with open(TOKEN_CACHE, "w", encoding="utf-8") as f:
            json.dump({"access_token": token,
                       "expires_at": time.time() + int(r.get("expires_in", 7200))}, f)
        return token

    def _post(self, path, payload, auth=True):
        url = f"{QYAPI}{path}"
        if auth:
            url += "?" + urlencode({"access_token": self.access_token()})
        r = _http(url, data=payload)
        if r.get("errcode") not in (0, None):
            raise RuntimeError(f"{path} 失败: {r}")
        return r

    # ---------- 智能表格 ----------
    def get_field_map(self):
        """列名 -> field_id"""
        r = self._post("/cgi-bin/wedoc/smartsheet/get_fields",
                       {"docid": self.docid, "sheet_id": self.sheet_id})
        fields = r.get("fields") or r.get("field_list") or []
        return {f.get("field_title"): f.get("field_id") for f in fields if f.get("field_id")}

    def add_records(self, rows, batch_size=100):
        """rows: list[dict]，key 为表格列名。返回 {"added": n, "skipped": [...]}"""
        if not rows:
            return {"added": 0, "skipped": []}
        fmap = self.get_field_map()
        if not fmap:
            raise RuntimeError("智能表格字段读取为空：请检查 docid / sheet_id 是否为"
                               "目标子表，且自建应用已开通文档 API 权限")
        records, skipped = [], []
        for row in rows:
            values = {}
            for col, val in row.items():
                fid = fmap.get(col)
                if not fid:
                    continue
                text = "" if val is None else str(val)
                values[fid] = [{"type": "text", "text": text}]
            if not values:
                skipped.append(row.get("项目ID", ""))
                continue
            records.append({"values": values})
        added = 0
        for i in range(0, len(records), batch_size):
            batch = records[i:i + batch_size]
            self._post("/cgi-bin/wedoc/smartsheet/add_records",
                       {"docid": self.docid, "sheet_id": self.sheet_id,
                        "key_type": "CELL_VALUE_KEY_TYPE_FIELD_ID",
                        "records": batch})
            added += len(batch)
        return {"added": added, "skipped": skipped}

    # ---------- 群机器人 ----------
    def push_markdown(self, content):
        if not self.webhook_ready:
            raise RuntimeError("未配置群机器人 webhook key")
        if self.dry_run:
            print(f"[dry-run] 跳过群消息推送（{len(content)} 字）")
            return {"errcode": 0, "dry_run": True}
        url = f"{QYAPI}/cgi-bin/webhook/send?" + urlencode({"key": self.webhook_key})
        r = _http(url, data={"msgtype": "markdown", "markdown": {"content": content}})
        if r.get("errcode") != 0:
            raise RuntimeError(f"webhook 推送失败: {r}")
        return r

    def upload_media(self, path, timeout=60):
        """上传本地文件到群机器人素材库，返回 media_id（有效期 3 天）。"""
        import mimetypes
        import uuid
        filename = os.path.basename(path)
        ctype = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        boundary = "----gdgpo" + uuid.uuid4().hex
        with open(path, "rb") as f:
            payload = f.read()
        body = b"".join([
            f"--{boundary}\r\n".encode(),
            f'Content-Disposition: form-data; name="media"; filename="{filename}"\r\n'.encode("utf-8"),
            f"Content-Type: {ctype}\r\n\r\n".encode(),
            payload,
            f"\r\n--{boundary}--\r\n".encode(),
        ])
        url = f"{QYAPI}/cgi-bin/webhook/upload_media?" + urlencode(
            {"key": self.webhook_key, "type": "file"})
        req = Request(url, data=body, method="POST", headers={
            "User-Agent": "gdgpo-pipeline/1.0",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        })
        if _NO_PROXY_OPENER is not None:
            with _NO_PROXY_OPENER.open(req, timeout=timeout) as resp:
                r = json.loads(resp.read().decode("utf-8", "ignore"))
        else:
            with urlopen(req, timeout=timeout) as resp:
                r = json.loads(resp.read().decode("utf-8", "ignore"))
        if r.get("errcode") != 0:
            raise RuntimeError(f"素材上传失败: {r}")
        return r["media_id"]

    def push_file(self, path, filename=None):
        """把本地文件作为群文件消息推送（≤20MB）。"""
        if not self.webhook_ready:
            raise RuntimeError("未配置群机器人 webhook key")
        if not os.path.exists(path):
            raise FileNotFoundError(f"文件不存在: {path}")
        if self.dry_run:
            print(f"[dry-run] 跳过文件推送：{os.path.basename(path)}")
            return {"errcode": 0, "dry_run": True}
        size_mb = os.path.getsize(path) / 1024 / 1024
        if size_mb > 20:
            raise RuntimeError(f"文件 {size_mb:.1f}MB 超过群机器人 20MB 上限")
        media_id = self.upload_media(path)
        url = f"{QYAPI}/cgi-bin/webhook/send?" + urlencode({"key": self.webhook_key})
        r = _http(url, data={"msgtype": "file", "file": {"media_id": media_id}})
        if r.get("errcode") != 0:
            raise RuntimeError(f"文件推送失败: {r}")
        return r


# ------------------------------------------------------------------ 本地台账

def load_ledger(path=LEDGER_PATH):
    if not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def save_ledger(ledger, path=LEDGER_PATH):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(ledger, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def filter_unwritten(projects, ledger):
    """过滤掉台账里已写过的公告（按项目ID）。"""
    return [p for p in projects if str(p.get("id") or "") and str(p["id"]) not in ledger]


def mark_written(projects, ledger, date_str):
    for p in projects:
        pid = str(p.get("id") or "")
        if pid:
            ledger[pid] = date_str
    return ledger


# ------------------------------------------------------------------ 表格行 / 简报

def qualification_note(p):
    """F6 资质判定的简短说明，附在 Excel「备注」列（AI 推荐理由之后）。"""
    q = p.get("qualification") or {}
    v = q.get("verdict")
    if v == "pass":
        n = len(q.get("score_covered") or [])
        return "资质：通过" + (f"（评分项可得分点 {n} 个）" if n else "")
    if v == "unknown":
        return "资质：未判定"
    if v == "reject":
        return "资质：不达标"
    return ""


def project_to_row(p, date_str, seq=None):
    """项目 dict -> 智能表格一行，列名对齐《招标信息汇总.xlsx》：
    序号/区县/采购单位/项目名称/项目分类/类型/发布日期/预算金额/代理机构/中标金额/中标单位/备注/网页连接
    （另加隐藏列 采集日期/项目ID 用于审计去重）
    """
    reason = p.get("reason", "") or ""
    qn = qualification_note(p)
    return {
        "序号": seq if seq is not None else "",
        "区县": p.get("region", ""),
        "采购单位": p.get("purchaser", ""),
        "项目名称": p.get("title", ""),
        "项目分类": p.get("category", ""),
        "类型": p.get("notice_type", ""),
        "发布日期": p.get("publish_time", ""),
        "预算金额": p.get("budget", ""),
        "代理机构": p.get("agency", ""),
        "中标金额": p.get("win_amount", ""),
        "中标单位": p.get("win_org", ""),
        "备注": (reason + (" ｜ " + qn if qn else "")).strip(" ｜"),
        "网页连接": p.get("url", ""),
        "采集日期": date_str,
        "项目ID": p.get("id", ""),
    }


def _wan(value):
    """预算/中标金额的展示：转成万元，保留 2 位小数。"""
    try:
        num = float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return str(value)
    if num >= 10000:
        return f"{num / 10000:.2f} 万"
    return f"{num:.2f}"


def _display_region(region):
    """'阳江市市本级' -> '市本级'，其余保留。"""
    r = (region or "").strip()
    return r.replace("阳江市", "", 1) if r.startswith("阳江市") else r


def _meta_place(region, purchaser):
    """卡片第一格：区县 + 采购单位。采购单位名里已含区县时不重复显示区县。"""
    r = _display_region(region)
    pu = (purchaser or "").strip()
    if not pu:
        return [r]
    if r and r in pu:
        return [pu]
    return [r, pu]


_TITLE_CODE_RE = re.compile(
    r"[（(]\s*(?:项目编号|采购编号|项目编码|项目代码)\s*[:：][^）)]*[）)]")


def clean_title(title):
    """去掉标题里的「（项目编号：xxx）」等标识括号，让卡片标题更好读（编号在详情页与附表里都有）。

    编号可能出现在标题任意位置（例："…项目（26-5） （项目编号：0724-…）招标公告"），
    故不锚定结尾；同时压掉因此产生的多余空格。
    """
    t = _TITLE_CODE_RE.sub("", (title or "").strip())
    t = re.sub(r"\s{2,}", " ", t)
    t = re.sub(r"(?<=[\u4e00-\u9fff）)])\s+(?=[\u4e00-\u9fff(（])", "", t)
    return t.strip()


DEFAULT_PUSH_TYPES = ("采购公告", "采购需求")


def split_push_groups(projects, push_cfg=None):
    """按推送规则切分：(类型, [项目]) 列表。

    只保留 include_types 里的公告类型（中标/成交结果等不进推送正文，仅进 Excel 与在线表格）；
    组间顺序由 group_order 决定（= 业务优先级），组内按发布日期倒序（新的在前）。
    """
    push = push_cfg if push_cfg is not None else (load_config().get("push") or {})
    include = tuple(push.get("include_types") or DEFAULT_PUSH_TYPES)
    order = tuple(push.get("group_order") or include)
    groups = []
    for t in order:
        if t not in include:
            continue
        items = [p for p in projects if (p.get("notice_type") or "") == t]
        items.sort(key=lambda p: p.get("publish_time") or "", reverse=True)
        groups.append((t, items))
    return groups


def build_daily_summary(projects):
    """一段简短总结：只讲机会面，不写执行过程与技术细节。"""
    if not projects:
        return "本期暂无新增采购公告与采购需求。"
    kinds = {}
    total = 0.0
    biggest = None
    for p in projects:
        t = p.get("notice_type") or "其他"
        kinds[t] = kinds.get(t, 0) + 1
        try:
            budget = float(str(p.get("budget", "")).replace(",", "").strip())
        except (TypeError, ValueError):
            budget = 0.0
        total += budget
        if budget and (biggest is None or budget > biggest[1]):
            biggest = (clean_title(p.get("title")), budget)
    parts = [f"本期 {len(projects)} 条（" + "、".join(f"{k} {v} 条" for k, v in kinds.items()) + "）"]
    if total:
        parts.append(f"预算合计约 {total / 10000:.2f} 万元")
    if biggest:
        parts.append(f"最大单笔为《{biggest[0]}》（{biggest[1] / 10000:.2f} 万元）")
    return "，".join(parts) + "。"


def build_daily_markdown(date_str, projects, rejected_count=0, sheet_url="", push_cfg=None):
    """日报正文（v1 markdown：标题 + 字体颜色 + 引用块）。

    排版取向「优先级卡片」：采购公告用引用块卡片 + 橙红预算数字突出；
    采购需求压成灰色紧凑清单。组间顺序 = 业务优先级（默认 采购公告 > 采购需求）。

    注意：v1 markdown 支持 <font color="info|comment|warning">，但不支持列表/表格/分割线；
    智能机器人与群机器人 webhook 都按各自文档支持的子集渲染，故此处只用 v1 语法。
    """
    groups = split_push_groups(projects, push_cfg)
    picked = [p for _, items in groups for p in items]
    # 主展示组 = 有条目的分组里优先级最高的那个。优先级组今天为空时（例如采购公告被
    # 资质判定挡掉了），不能让整篇只剩灰字，也不该给"0 条"上橙红。
    nonempty = [(t, items) for t, items in groups if items]
    lead = nonempty[0][0] if nonempty else None

    lines = [f"## 阳江政府采购日报 {date_str}"]
    if nonempty:
        lines.append(" ｜ ".join(
            f'{t} <font color="warning">{len(items)}</font> 条' if t == lead
            else f"{t} {len(items)} 条"
            for t, items in nonempty))
    lines.append("")

    if not picked:
        lines.append(build_daily_summary([]))
    else:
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
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--test-bot", action="store_true", help="发送一条测试群消息")
    ap.add_argument("--check-sheet", action="store_true", help="打印表格列名->field_id 映射")
    args = ap.parse_args()
    cfg = load_config()
    c = WeComClient(cfg)
    if args.test_bot:
        if not c.webhook_ready:
            raise SystemExit("请先在 scripts/config.yaml 填写 bot_webhook_key")
        c.push_markdown("## 测试\n阳江政府采购流水线机器人联通测试 ✅")
        print("群机器人推送成功")
    if args.check_sheet:
        if not c.smartsheet_ready:
            raise SystemExit("请先填写 wecom.corpid/corpsecret/smartsheet.docid/sheet_id")
        for name, fid in c.get_field_map().items():
            print(f"  {name:<10} {fid}")
        print(f"共 {len(c.get_field_map())} 列")
