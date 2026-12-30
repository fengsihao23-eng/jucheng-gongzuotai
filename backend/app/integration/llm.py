"""大模型适配器：OpenAI 兼容 Chat Completions（腾讯混元 / DeepSeek / 通义等均兼容）。

- 配置：LLM_BASE_URL / LLM_API_KEY / LLM_MODEL（只来自环境变量）
- DeepSeek V4.1 Flash：模型名形如 deepseek-v4.1-flash-1017；LLM_THINKING_MODE=disabled 可关闭默认思考
- 扫描件/图片：vision() / vision_multi() 走同一个网关和密钥，模型优先取 LLM_VISION_MODEL，留空沿用 LLM_MODEL
- 未配置或调用失败一律返回 None，调用方必须有规则引擎兜底（DEV_GUIDE 约定）
- 不记录 prompt 原文、图片内容与密钥，只记录耗时、体积与错误类型
"""
import base64
import logging
import time

import httpx

from app.core.config import settings

log = logging.getLogger("llm")
TIMEOUT_SECONDS = 60
VISION_MAX_IMAGE_BYTES = 8 * 1024 * 1024  # 单张已压缩图片；更大会被网关拒绝，调用方应先压缩
VISION_MAX_MULTI_IMAGES = 8
VISION_MAX_TOTAL_BYTES = 24 * 1024 * 1024


def enabled() -> bool:
    return bool(settings.llm_api_key and settings.llm_base_url and settings.llm_model)


def vision_model() -> str:
    return (settings.llm_vision_model or settings.llm_model).strip()


def vision_is_dedicated() -> bool:
    """判断是否独立配置了专用视觉模型 LLM_VISION_MODEL（区分于沿用主对话模型）。"""
    dedicated = (settings.llm_vision_model or "").strip()
    return bool(dedicated and settings.llm_api_key and settings.llm_base_url)


def vision_enabled() -> bool:
    """视觉识别与文本模型共用 LLM_BASE_URL / LLM_API_KEY；模型未配置时视为不可用。"""
    return bool(settings.llm_api_key and settings.llm_base_url and vision_model())


def _use_anthropic() -> bool:
    proto = (getattr(settings, "llm_protocol", "auto") or "auto").strip().lower()
    if proto == "anthropic":
        return True
    if proto == "openai":
        return False
    base = (settings.llm_base_url or "").strip().lower().rstrip("/")
    return base.endswith("/messages") or "ai.ctaigw.cn" in base


def _endpoint() -> str:
    base = settings.llm_base_url.rstrip("/")
    if _use_anthropic():
        if base.endswith("/chat/completions"):
            base = base[:-len("/chat/completions")]
        return base if base.endswith("/messages") else f"{base}/messages"
    if base.endswith("/messages"):
        base = base[:-len("/messages")]
    return base if base.endswith("/chat/completions") else f"{base}/chat/completions"


def _headers() -> dict[str, str]:
    if _use_anthropic():
        return {
            "x-api-key": settings.llm_api_key,
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        }
    return {
        "Authorization": f"Bearer {settings.llm_api_key}",
        "Content-Type": "application/json",
    }


def _extract_text_and_finish(body: dict) -> tuple[str | None, str | None]:
    if _use_anthropic() or (isinstance(body.get("content"), list) and "choices" not in body):
        blocks = body.get("content") or []
        parts = [
            b.get("text", "") for b in blocks
            if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)
        ]
        joined = "\n".join(p for p in parts if p).strip()
        stop_reason = body.get("stop_reason")
        return (joined or None), ("length" if stop_reason == "max_tokens" else stop_reason)
    choice = (body.get("choices") or [{}])[0]
    text = (choice.get("message") or {}).get("content")
    if isinstance(text, list):
        text = "\n".join(b.get("text", "") for b in text if isinstance(b, dict) and b.get("type") == "text")
    return (text.strip() if isinstance(text, str) and text.strip() else None), choice.get("finish_reason")


def complete(system: str, user: str, temperature: float = 0.3, max_tokens: int | None = None,
             timeout_seconds: float = TIMEOUT_SECONDS, json_mode: bool = False,
             model: str | None = None) -> str | None:
    """单轮补全（自动兼容 OpenAI Chat Completions 与 Anthropic Messages）。返回模型文本；失败 → None。"""
    resolved_model = (model or settings.llm_model or "").strip()
    if not (settings.llm_api_key and settings.llm_base_url and resolved_model):
        return None
    if _use_anthropic():
        payload: dict = {
            "model": resolved_model,
            "system": system,
            "messages": [{"role": "user", "content": user}],
            "max_tokens": max_tokens or 4096,
            "temperature": temperature,
            "stream": False,
        }
        if json_mode:
            payload["system"] = (system or "") + "\n请严格仅输出合法 JSON 对象，不要包含 Markdown 代码围栏或额外说明。"
    else:
        payload = {
            "model": resolved_model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": temperature,
            "stream": False,
        }
        if max_tokens:
            payload["max_tokens"] = max_tokens
        if settings.llm_thinking_mode:
            payload["thinking"] = {"type": settings.llm_thinking_mode}
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
    t0 = time.perf_counter()
    try:
        with httpx.Client(timeout=timeout_seconds) as c:
            r = c.post(_endpoint(), json=payload, headers=_headers())
        r.raise_for_status()
        text, _ = _extract_text_and_finish(r.json())
        log.info("llm ok model=%s proto=%s cost=%.0fms",
                 resolved_model, "anthropic" if _use_anthropic() else "openai", (time.perf_counter() - t0) * 1000)
        return text
    except Exception as exc:  # noqa: BLE001  任何失败都交给规则兜底
        log.warning("llm failed: %s (%.0fms)", exc.__class__.__name__, (time.perf_counter() - t0) * 1000)
        return None


def image_mime(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"GIF8"):
        return "image/gif"
    return "image/jpeg"


def _normalize_vision_items(images) -> list[tuple[str, bytes, str]]:
    """标准化多图输入为 [(label, raw_bytes, mime), ...]。"""
    normalized: list[tuple[str, bytes, str]] = []
    for idx, entry in enumerate(images or [], 1):
        label = ""
        mime = ""
        data = b""
        if isinstance(entry, (bytes, bytearray)):
            data = bytes(entry)
        elif isinstance(entry, (tuple, list)) and len(entry) == 2:
            first, second = entry
            if isinstance(second, (bytes, bytearray)):
                data = bytes(second)
                if isinstance(first, str) and first.lower().startswith("image/"):
                    mime = first.lower()
                elif isinstance(first, str):
                    label = first.strip()[:80]
        elif isinstance(entry, (tuple, list)) and len(entry) >= 3:
            first, second, third = entry[0], entry[1], entry[2]
            if isinstance(second, (bytes, bytearray)):
                label = str(first or "").strip()[:80]
                data = bytes(second)
                mime = str(third or "").strip().lower()
        if not data or len(data) > VISION_MAX_IMAGE_BYTES:
            return []
        normalized.append((label or f"图片 {idx}", data, mime or image_mime(data)))
    return normalized


def _call_vision_endpoint(payload: dict, *, image_count: int, total_bytes: int, timeout_seconds: float) -> str | None:
    t0 = time.perf_counter()
    model_name = payload.get("model", "")
    try:
        with httpx.Client(timeout=timeout_seconds) as c:
            r = c.post(_endpoint(), json=payload, headers=_headers())
        elapsed_ms = (time.perf_counter() - t0) * 1000
        if r.status_code >= 400:
            log.warning(
                "llm vision http %s model=%s proto=%s images=%d total_kb=%d cost=%.0fms",
                r.status_code, model_name, "anthropic" if _use_anthropic() else "openai",
                image_count, total_bytes // 1024, elapsed_ms,
            )
            return None
        text, finish_reason = _extract_text_and_finish(r.json())
        log.info(
            "llm vision ok model=%s proto=%s images=%d total_kb=%d cost=%.0fms",
            model_name, "anthropic" if _use_anthropic() else "openai",
            image_count, total_bytes // 1024, elapsed_ms,
        )
        if finish_reason == "length":
            log.warning("llm vision hit max_tokens model=%s images=%d", model_name, image_count)
        return text
    except httpx.TimeoutException:
        log.warning(
            "llm vision timeout model=%s images=%d total_kb=%d timeout=%ss cost=%.0fms",
            model_name, image_count, total_bytes // 1024, timeout_seconds, (time.perf_counter() - t0) * 1000,
        )
        return None
    except Exception as exc:  # noqa: BLE001  任何失败都交给上层保留原件、提示重试
        log.warning(
            "llm vision failed: %s model=%s images=%d cost=%.0fms",
            exc.__class__.__name__, model_name, image_count, (time.perf_counter() - t0) * 1000,
        )
        return None


def _vision_image_block(data: bytes, mime: str) -> dict:
    b64 = base64.b64encode(data).decode()
    if _use_anthropic():
        return {"type": "image", "source": {"type": "base64", "media_type": mime, "data": b64}}
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}}


def _build_vision_payload(system: str, user_content: list[dict], *, model: str, max_tokens: int, temperature: float) -> dict:
    if _use_anthropic():
        return {
            "model": model,
            "system": system,
            "messages": [{"role": "user", "content": user_content}],
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
    payload: dict = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user_content},
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    if settings.llm_thinking_mode:
        payload["thinking"] = {"type": settings.llm_thinking_mode}
    return payload


def vision(system: str, prompt: str, image: bytes, mime: str | None = None, model: str | None = None,
           max_tokens: int = 8192, timeout_seconds: float | None = None) -> str | None:
    """把一张图片交给多模态模型转录/理解。返回模型文本；未配置、超时、HTTP 错误、空响应 → None。

    与 complete() 使用同一套 LLM_BASE_URL / LLM_API_KEY，仅模型名可单独用 LLM_VISION_MODEL 指定。
    """
    if not vision_enabled() or not image or len(image) > VISION_MAX_IMAGE_BYTES:
        return None
    resolved_mime = mime or image_mime(image)
    user_content = [
        {"type": "text", "text": prompt},
        _vision_image_block(image, resolved_mime),
    ]
    payload = _build_vision_payload(
        system, user_content, model=model or vision_model(), max_tokens=max_tokens, temperature=0.1,
    )
    return _call_vision_endpoint(
        payload,
        image_count=1,
        total_bytes=len(image),
        timeout_seconds=timeout_seconds or settings.llm_vision_timeout_seconds,
    )


def vision_multi(
    system: str,
    prompt: str,
    images: list,
    *,
    model: str | None = None,
    max_tokens: int = 8192,
    timeout_seconds: float | None = None,
    temperature: float = 0.1,
) -> str | None:
    """单次多图视觉推理（最多 8 张图）。支持并排核对发票、合同条款、表格截图、架构图与白板照片。

    images 每项可为 bytes、(filename_or_mime, bytes) 或 (filename, bytes, mime)。
    未配置、图片超限、超时或网关错误时一律返回 None（绝不记录图片原文或凭证）。
    """
    if not vision_enabled() or not images or len(images) > VISION_MAX_MULTI_IMAGES:
        return None
    normalized = _normalize_vision_items(images)
    if not normalized:
        return None
    total_bytes = sum(len(data) for _, data, _ in normalized)
    if total_bytes > VISION_MAX_TOTAL_BYTES:
        log.warning("llm vision_multi rejected: total_kb=%d exceeds limit", total_bytes // 1024)
        return None

    user_content: list[dict] = [{"type": "text", "text": prompt}]
    for idx, (label, data, mime) in enumerate(normalized, 1):
        user_content.append({"type": "text", "text": f"[图 {idx}：{label}]"})
        user_content.append(_vision_image_block(data, mime))

    payload = _build_vision_payload(
        system, user_content, model=model or vision_model(), max_tokens=max_tokens, temperature=temperature,
    )
    return _call_vision_endpoint(
        payload,
        image_count=len(normalized),
        total_bytes=total_bytes,
        timeout_seconds=timeout_seconds or settings.llm_vision_timeout_seconds,
    )
