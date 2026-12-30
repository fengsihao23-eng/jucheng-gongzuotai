#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
F6 资质判定：打开招标文件的 Word 版，看"以我方资质能否达到该项目的投标条件"。

口径（2026-10-16 业务确认）：
  · 只解析 Word（.docx）——附件本身是 docx，或 zip 里含 docx；不做 PDF/OCR。
  · 宽松：在「资格要求」章节内抽到的证书，只要有一个不在我方清单里，即判定"达不到"。
  · 同时统计「评分项」章节里的证书类要求，给出可覆盖数量（评分项不淘汰，仅作参考）。

命中规则：章节内抽取证书名 → 剔除噪声（法规名/第三方资质/通用材料）→
          与 qualifications.yaml 的 covered_keywords 比对。
"""
import io
import os
import re
import zipfile

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
QUAL_PATH = os.path.join(BASE_DIR, "scripts", "qualifications.yaml")

DOC_HINT = ("招标文件", "采购文件", "磋商文件", "谈判文件", "询价文件", "招标书")

# 《XXX》里的证书名（2~30 字）
_RE_BRACKET = re.compile(r"《([^》]{2,30})》")
# 裸证书名：以 许可证 / 资质证书 / 认证证书 / 备案凭证 / 资格证 结尾
_RE_BARE = re.compile(
    r"[\u4e00-\u9fff]{2,20}(?:许可证|资质证书|认证证书|备案凭证|资格证书|资格证)")
# 抽取时要去掉的前缀动词
_RE_VERB = re.compile(
    r"^(?:有效期内的|供货前取得|承诺供货前取得|须具有|应具有|承诺|须|应|具有|持有|提供|提交|取得|"
    r"有效的|有效期|期内|内的|有效|或|及|和|与|、|的|含|拥有|具备|获得|颁发|同时)+")
# 处罚语境里的"许可证"（如"责令停产停业、吊销许可证"）不是资质门槛
_RE_PENALTY = re.compile(r"吊销|撤销|暂扣|废止|注销")


def load_rules(path=QUAL_PATH):
    import yaml
    with open(path, encoding="utf-8") as f:
        return (yaml.safe_load(f) or {}).get("matching") or {}


# ------------------------------------------------------------------ 文本读取

def read_docx_text(source):
    """读 docx 文本（段落 + 表格单元格）。source 可为路径或 bytes。"""
    import docx
    d = docx.Document(source)
    parts = [p.text for p in d.paragraphs]
    for t in d.tables:
        for row in t.rows:
            parts.extend(c.text for c in row.cells)
    return "\n".join(parts)


def docx_text_from_attachment(path):
    """从附件取 Word 正文：.docx 直读；.zip 取里面最像"招标文件"的 docx。

    返回 (text, 来源文件名)；文件里没有 Word 时返回 ("", "")。
    """
    low = (path or "").lower()
    if not os.path.exists(path):
        return "", ""
    if low.endswith(".docx"):
        try:
            return read_docx_text(path), os.path.basename(path)
        except Exception:  # noqa: BLE001
            return "", ""
    if low.endswith(".zip"):
        try:
            with zipfile.ZipFile(path) as z:
                names = [n for n in z.namelist()
                         if n.lower().endswith(".docx") and not os.path.basename(n).startswith("~$")]
                if not names:
                    return "", ""
                prefer = [n for n in names if any(h in n for h in DOC_HINT)]
                target = (prefer or names)[0]
                return read_docx_text(io.BytesIO(z.read(target))), os.path.basename(target)
        except Exception:  # noqa: BLE001
            return "", ""
    return "", ""


# ------------------------------------------------------------------ 抽取与判定

def _normalize(token):
    t = (token or "").strip().strip("《》()（）")
    prev = None
    while prev != t:                      # 反复剥前缀动词（"取得第二类…" -> "第二类…"）
        prev = t
        t = _RE_VERB.sub("", t).strip()
    return t


def _is_noise(name, ignore):
    if _RE_PENALTY.search(name):
        return True
    return any(k in name for k in ignore)


def extract_certs(text, ignore=()):
    """从一段文字里抽出"证书/资质"名称，返回去重后的列表（已剔噪声）。"""
    found = []
    for m in _RE_BRACKET.finditer(text or ""):
        found.append(m.group(1))
    for m in _RE_BARE.finditer(text or ""):
        found.append(m.group(0))
    out, seen = [], set()
    for raw in found:
        name = _normalize(raw)
        if not (2 <= len(name) <= 30):
            continue
        if _is_noise(name, ignore):
            continue
        if name in seen:
            continue
        seen.add(name)
        out.append(name)
    # 去重：某个候选被另一个候选包含时，只保留更短的那个（"或承诺供货前取得X" 与 "X" 视为同一个）
    out = [a for a in out if not any(a != b and a in b for b in out)]
    return out


def _sections_for(text, anchors, limit):
    """按锚点逐个取"首次出现"的章节，返回 [(章节文本, 锚点)]，顺序即锚点优先级。"""
    out = []
    for a in anchors:
        i = (text or "").find(a)
        if i >= 0:
            out.append((text[i:i + limit], a))
    return out


def find_section(text, anchors, limit=4000, ignore=(), require_cert=True):
    """定位章节。按锚点优先级依次试，优先返回"能抽出证书"的那一段（避开目录/泛泛提及）。

    都没抽出证书时退回第一段命中（保证仍能报告"章节存在但无证书门槛"）。
    """
    cands = _sections_for(text, anchors, limit)
    if not cands:
        return "", ""
    if require_cert:
        for sec, a in cands:
            if extract_certs(sec, ignore):
                return sec, a
    return cands[0]


def _best_score_section(text, anchors, limit, covered):
    """评分章节：在锚点里挑"我方白名单证书命中最多"的那一段。

    评分项只用白名单驱动识别——不去枚举评分表里的所有条目（表名、响应表、承诺书等噪声太多，
    枚举出来反而是干扰）。这里要回答的是"评分项里我们有哪些加分点"。
    """
    best = ("", "", [])
    for a in anchors:
        start = 0
        while True:
            i = (text or "").find(a, start)
            if i < 0:
                break
            sec = text[i:i + limit]
            hits = [k for k in covered if k in sec]
            if len(hits) > len(best[2]):
                best = (sec, a, hits)
            start = i + len(a)
    return best


def is_covered(cert, covered):
    """证书是否被我方清单覆盖：双向子串匹配（允许"第二类医疗器械经营备案凭证"这类带前缀写法）。"""
    return any(k in cert or cert in k for k in covered)


def judge_text(text, rules=None):
    """对一份招标文件正文做资质判定。"""
    rules = rules or load_rules()
    # 覆盖判断：通用条件 + 能力证书都算满足；评分项加分点只认能力证书
    common = list(rules.get("common_keywords") or [])
    ability = list(rules.get("covered_keywords") or [])
    covered = common + ability
    ignore = list(rules.get("ignore_keywords") or [])

    result = {
        "checked": False, "anchor": "", "source": text and "text" or "",
        "required": [], "covered": [], "missing": [],
        "score_found": [], "score_covered": [], "score_missing": [],
        "verdict": "unknown", "note": "",
    }
    if not (text or "").strip():
        result["note"] = "无可解析的 Word 正文"
        return result

    sec, anchor = find_section(text, rules.get("section_anchors") or ["资格要求"],
                               int(rules.get("section_chars") or 4000), ignore)
    if not sec:
        result["note"] = "未找到「资格要求」章节"
        return result

    required = extract_certs(sec, ignore)
    result["anchor"] = anchor
    result["required"] = required
    for c in required:
        (result["covered"] if is_covered(c, covered) else result["missing"]).append(c)

    ssec, sanchor, score_hits = _best_score_section(
        text, rules.get("score_anchors") or [],
        int(rules.get("score_section_chars") or 6000), ability)
    if ssec:
        result["score_anchor"] = sanchor
        result["score_found"] = score_hits
        result["score_covered"] = score_hits

    result["checked"] = True
    result["verdict"] = "reject" if result["missing"] else "pass"
    if result["missing"]:
        result["note"] = f"资格要求含我方清单外的证书：{'、'.join(result['missing'][:4])}"
    else:
        result["note"] = (f"资格要求 {len(required)} 项均在能力范围内"
                          if required else "资格章节未抽到证书类门槛")
    if score_hits:
        result["note"] += f"；评分项可得分点 {len(score_hits)} 个"
    return result


def judge_attachments(att_paths, rules=None):
    """对一组已下载附件做判定。只认 Word：docx 直读，zip 取内部 docx。"""
    rules = rules or load_rules()
    for path in att_paths or []:
        text, src = docx_text_from_attachment(path)
        if text:
            res = judge_text(text, rules)
            res["source"] = src
            return res
    return {"checked": False, "verdict": "unknown", "note": "附件中无 Word 版招标文件",
            "required": [], "covered": [], "missing": [],
            "score_found": [], "score_covered": [], "score_missing": [], "anchor": ""}
