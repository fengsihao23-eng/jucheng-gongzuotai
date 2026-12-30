"""阳江政府采购项目推荐理由推理模块（调用小聚 DeepSeek V4 Flash 模型）。

设计原则：
- 结合公告元数据、F6 资质判定结果与已下载招标附件关键文本（资格要求/评分表/预算限价/工期），
  调用 `app.integration.llm.complete(..., model=llm_model)` 生成 2~3 句简洁务实的推荐理由。
- 仅写入每个 project 的 `reason` 字段（供 Excel 月表与台账备注使用，不写进群推送正文）。
- 单条推理失败或未配置模型时自动降级为结构化规则摘要，绝不阻断日报推送。
"""
from __future__ import annotations

import io
import logging
import os
import re
import zipfile
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.integration import llm
from app.services.gpcg.config_store import DEFAULT_LLM_MODEL

log = logging.getLogger("gpcg.reasoner")

MAX_EXCERPT_CHARS = 5500
DOC_PRIORITY_HINTS = ("招标文件", "磋商文件", "谈判文件", "询价文件", "采购文件", "需求", "报价", "结果")

SECTION_ANCHORS = (
    "项目概况",
    "采购需求",
    "最高限价",
    "预算金额",
    "资格要求",
    "特定资格要求",
    "分值构成",
    "评分办法",
    "评分标准",
    "评分细则",
    "评审办法",
    "商务评分",
    "技术评分",
    "价格分",
    "工期",
    "服务期",
    "付款方式",
    "专门面向中小企业",
)

SYSTEM_PROMPT = """你是广东聚成数智科技有限公司的政采投标分析助手，负责为每日抓取的阳江市政府采购有效公告撰写简洁、专业、可直接放进 Excel《招标信息汇总》备注列的「推荐理由」。

写作硬性要求：
1. 输出 2~3 句中文，总字数控制在 120~260 字，必须为单段纯文本（不要 Markdown 标题、不要序号列表、不要引号包裹、不要写“推荐理由：”前缀）。
2. 采购公告 / 采购需求：提炼项目核心标的、预算与工期/服务期（附件有则写明，无则不编造）、关键资格门槛与是否面向中小企业、评分分值构成或核心加分点，最后给出一句客观的跟进建议。
3. 中标（成交）结果公告：点明预算与成交金额、节资率（可计算时写出百分比）、中标供应商、项目类型特征及对后续同类项目报价/竞争格局的参考。
4. 严禁编造附件与元数据里没有出现的数字、证书名或历史关联；若附件为扫描件或无 Word 招标文件，基于已有字段如实分析即可。"""


def _safe_attachment_path(base_dir: Path, rel_path: str) -> Path | None:
    if not rel_path:
        return None
    normalized = rel_path.replace("\\", "/").lstrip("/")
    candidate = (base_dir / normalized).resolve()
    try:
        candidate.relative_to(base_dir.resolve())
    except ValueError:
        return None
    return candidate if candidate.is_file() else None


def _read_docx_full(source: Any) -> str:
    import docx
    doc = docx.Document(source)
    parts: list[str] = []
    for p in doc.paragraphs:
        t = p.text.strip()
        if t:
            parts.append(t)
    for tbl in doc.tables:
        rows_txt = []
        for row in tbl.rows[:40]:
            cells = [re.sub(r"\s+", " ", c.text).strip() for c in row.cells]
            if any(cells):
                rows_txt.append(" | ".join(cells))
        if rows_txt:
            parts.append("[表格]\n" + "\n".join(rows_txt))
    return "\n".join(parts)


def _read_attachment_text(path: Path) -> tuple[str, bool]:
    """返回 (提取文本, 是否疑似扫描件PDF)。"""
    low = path.name.lower()
    try:
        if low.endswith(".docx"):
            return _read_docx_full(str(path)), False
        if low.endswith(".zip"):
            chunks: list[str] = []
            with zipfile.ZipFile(path) as zf:
                names = [n for n in zf.namelist()
                         if n.lower().endswith((".docx", ".pdf")) and not os.path.basename(n).startswith("~$")]
                names.sort(key=lambda n: (0 if n.lower().endswith(".docx") else 1,
                                          0 if any(h in n for h in DOC_PRIORITY_HINTS) else 1))
                for name in names[:3]:
                    raw = zf.read(name)
                    if name.lower().endswith(".docx"):
                        chunks.append(_read_docx_full(io.BytesIO(raw)))
                    elif name.lower().endswith(".pdf"):
                        from pypdf import PdfReader
                        reader = PdfReader(io.BytesIO(raw))
                        text = "\n".join((pg.extract_text() or "") for pg in reader.pages[:25]).strip()
                        if text:
                            chunks.append(text)
            return "\n".join(chunks), False
        if low.endswith(".pdf"):
            from pypdf import PdfReader
            reader = PdfReader(str(path))
            pages = reader.pages[:25]
            text = "\n".join((pg.extract_text() or "") for pg in pages).strip()
            return text, (len(pages) > 0 and len(text) < 40)
        if low.endswith((".txt", ".csv", ".md")):
            raw = path.read_bytes()[:200_000]
            return raw.decode("utf-8", errors="ignore") or raw.decode("gbk", errors="ignore"), False
    except Exception as exc:  # noqa: BLE001
        log.warning("attachment extract failed path=%s err=%s", path.name, exc)
    return "", False


def _pick_relevant_snippets(full_text: str, budget_chars: int = MAX_EXCERPT_CHARS) -> str:
    """从长招标文件中抽取开头概况 + 资格要求/评分表/限价/工期周边片段，控制总字数。"""
    text = re.sub(r"\n{3,}", "\n\n", (full_text or "").strip())
    if len(text) <= budget_chars:
        return text

    segments: list[str] = [text[:1200]]
    used_ranges: list[tuple[int, int]] = [(0, 1200)]
    total = 1200

    for anchor in SECTION_ANCHORS:
        if total >= budget_chars:
            break
        idx = text.find(anchor)
        if idx < 0:
            continue
        start = max(0, idx - 80)
        end = min(len(text), idx + 850)
        if any(s <= start <= e or s <= end <= e for s, e in used_ranges):
            continue
        chunk = text[start:end].strip()
        if not chunk:
            continue
        remaining = budget_chars - total
        if len(chunk) > remaining:
            chunk = chunk[:remaining]
        segments.append(f"【片段·{anchor}】\n{chunk}")
        used_ranges.append((start, end))
        total += len(chunk)

    return "\n\n".join(segments)


def extract_project_attachment_summary(project: dict[str, Any], base_dir: Path) -> str:
    attachments = project.get("attachments") or []
    if not attachments:
        return "（无附件）"

    ordered = sorted(
        attachments,
        key=lambda a: (
            0 if any(h in str(a.get("name") or "") for h in DOC_PRIORITY_HINTS) else 1,
            0 if str(a.get("name") or "").lower().endswith((".docx", ".zip")) else 1,
        ),
    )

    notes: list[str] = []
    gathered: list[str] = []
    scanned_pdfs: list[str] = []
    for att in ordered[:4]:
        name = str(att.get("name") or "")
        path = _safe_attachment_path(base_dir, str(att.get("path") or ""))
        if not path:
            continue
        text, is_scanned = _read_attachment_text(path)
        if is_scanned:
            scanned_pdfs.append(name)
        elif text.strip():
            gathered.append(f"--- 附件：{name} ---\n{text}")

    if gathered:
        notes.append(_pick_relevant_snippets("\n\n".join(gathered), MAX_EXCERPT_CHARS))
    if scanned_pdfs:
        notes.append(f"（以下 PDF 附件为扫描件，未提取到文字层：{'、'.join(scanned_pdfs)}）")
    return "\n".join(notes) if notes else "（附件未能提取纯文本，请基于公告基础信息与资质判定分析）"


def _format_wan(raw: Any) -> str:
    try:
        num = float(str(raw).replace(",", "").replace("元", "").strip())
    except (TypeError, ValueError):
        return str(raw or "未注明")
    if num >= 10000:
        return f"{num / 10000:.2f}万元（{num:,.2f}元）"
    return f"{num:,.2f}元"


def _build_user_prompt(project: dict[str, Any], attachment_summary: str) -> str:
    q = project.get("qualification") or {}
    lines = [
        f"项目名称：{project.get('title') or ''}",
        f"公告类型：{project.get('notice_type') or ''}",
        f"所属区县：{project.get('region') or ''}",
        f"采购单位：{project.get('purchaser') or ''}",
        f"代理机构：{project.get('agency') or '未知'}",
        f"项目分类：{project.get('category') or ''}",
        f"采购方式：{project.get('purchase_manner') or ''}",
        f"发布日期：{project.get('publish_time') or ''}",
        f"预算金额：{_format_wan(project.get('budget'))}",
    ]
    if project.get("win_org") or project.get("win_amount"):
        lines.append(f"中标单位：{project.get('win_org') or '未知'}")
        lines.append(f"中标金额：{project.get('win_amount') or '未知'}")
    if q:
        lines.append(
            f"F6资质自动判定：{q.get('verdict', 'unknown')}｜{q.get('note', '')}"
            + (f"｜要求证书：{q.get('required')}" if q.get("required") else "")
            + (f"｜评分可覆盖：{q.get('score_covered')}" if q.get("score_covered") else "")
        )
    if project.get("warnings"):
        lines.append(f"校验提示：{'；'.join(str(w) for w in project['warnings'])}")
    lines.append("")
    lines.append("附件关键内容摘录：")
    lines.append(attachment_summary)
    return "\n".join(lines)


def _clean_llm_output(text: str) -> str:
    cleaned = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", (text or "").strip())
    cleaned = re.sub(r"^(?:推荐理由|分析结论)\s*[:：]\s*", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if len(cleaned) > 360:
        cleaned = cleaned[:357].rstrip("，,；; ") + "…"
    return cleaned


def fallback_reason(project: dict[str, Any]) -> str:
    """大模型不可用时的确定性规则摘要，保证 Excel 备注不留空。"""
    region = str(project.get("region") or "").replace("阳江市", "", 1) or "阳江"
    purchaser = str(project.get("purchaser") or "采购单位")
    ntype = str(project.get("notice_type") or "采购项目")
    manner = str(project.get("purchase_manner") or "")
    budget = _format_wan(project.get("budget"))
    q = project.get("qualification") or {}
    q_note = str(q.get("note") or "")

    if project.get("win_org") or "中标" in ntype or "结果" in ntype:
        win_org = str(project.get("win_org") or "中标单位见详情")
        win_amt = str(project.get("win_amount") or "金额见详情")
        return f"{region}{purchaser}项目结果公告，预算{budget}，成交金额{win_amt}，中标供应商为{win_org}，可作为后续同类项目报价参考。"

    qual_desc = f"自动核验：{q_note}。" if q_note else "请下载附件复核具体资格与评分条款。"
    manner_desc = f"（{manner}）" if manner else ""
    return f"{region}{purchaser}{ntype}{manner_desc}，预算{budget}。{qual_desc}建议结合业务匹配度评估跟进。"


def resolve_model_name(preferred_model: str | None = None) -> str:
    candidate = (preferred_model or "").strip()
    if candidate:
        return candidate
    if settings.llm_model:
        return settings.llm_model.strip()
    return DEFAULT_LLM_MODEL


def enrich_reasons(
    projects: list[dict[str, Any]],
    *,
    base_dir: Path,
    model_name: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """为 projects 原地补写 reason 字段；返回统计摘要。"""
    resolved = resolve_model_name(model_name)
    stats = {"total": len(projects), "llm_ok": 0, "fallback": 0, "skipped": 0, "model": resolved}
    if not projects:
        return stats

    for proj in projects:
        if not force and str(proj.get("reason") or "").strip():
            stats["skipped"] += 1
            continue
        excerpt = extract_project_attachment_summary(proj, base_dir)
        user_prompt = _build_user_prompt(proj, excerpt)

        reply = llm.complete(
            SYSTEM_PROMPT,
            user_prompt,
            temperature=0.2,
            max_tokens=600,
            timeout_seconds=60,
            model=resolved,
        )
        if not reply and settings.llm_model and settings.llm_model.strip() != resolved:
            reply = llm.complete(
                SYSTEM_PROMPT,
                user_prompt,
                temperature=0.2,
                max_tokens=600,
                timeout_seconds=60,
                model=settings.llm_model.strip(),
            )
        if reply:
            proj["reason"] = _clean_llm_output(reply)
            stats["llm_ok"] += 1
        else:
            proj["reason"] = fallback_reason(proj)
            stats["fallback"] += 1

    return stats
