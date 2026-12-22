"""小聚语音输入。音频只在当前请求中处理，识别结果只返回给发起人。"""
import io
import re
import threading
import wave
from functools import lru_cache
from importlib.util import find_spec

from app.core.config import settings
from app.core.response import BizError, bad_request

SAMPLE_RATE = 16_000
MAX_SECONDS = 60
MAX_BYTES = SAMPLE_RATE * 2 * MAX_SECONDS + 4096
NO_SPEECH = "没有听清语音，请靠近麦克风再说一次。"
UNAVAILABLE = "工作台语音转写暂时不可用，请使用键盘听写或稍后重试。"
_slot = threading.BoundedSemaphore(1)


def available():
    root = settings.assistant_voice_model_dir
    return (all((root / name).is_file() for name in ("model.int8.onnx", "tokens.txt"))
            and find_spec("sherpa_onnx") is not None and find_spec("numpy") is not None)


def _pcm(payload):
    if len(payload) > MAX_BYTES:
        raise bad_request("请将录音控制在 60 秒内。")
    try:
        with wave.open(io.BytesIO(payload), "rb") as reader:
            if (reader.getframerate() != SAMPLE_RATE or reader.getnchannels() != 1
                    or reader.getsampwidth() != 2 or reader.getcomptype() != "NONE"):
                raise bad_request("请使用 16 kHz 单声道、16 位 PCM 格式的 WAV 录音。")
            frames = reader.getnframes()
            if frames > MAX_SECONDS * SAMPLE_RATE:
                raise bad_request("请将录音控制在 60 秒内。")
            if frames < SAMPLE_RATE // 5:
                raise bad_request("录音太短，请说完后再停止。")
            pcm = reader.readframes(frames)
            if len(pcm) != frames * 2:
                raise bad_request("录音不完整，请重新录制。")
            return pcm
    except (wave.Error, EOFError, ValueError, RuntimeError, OSError, OverflowError):
        raise bad_request("无法读取这段录音，请重新录制。") from None


@lru_cache(maxsize=1)
def _recognizer(root):
    import sherpa_onnx
    return sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=str(root / "model.int8.onnx"), tokens=str(root / "tokens.txt"),
        language="zh", use_itn=True, num_threads=2, provider="cpu")


def _speech(pcm):
    import numpy as np
    samples = np.frombuffer(pcm, dtype="<i2").astype("float32") / 32768
    if np.max(np.abs(samples)) < 0.002:
        raise bad_request(NO_SPEECH)
    recognizer = _recognizer(settings.assistant_voice_model_dir)
    step = SAMPLE_RATE // 10
    result = []
    while samples.size:
        # 长语音在低能量处切分，限制单段时长和推理内存。每个片段使用独立流。
        end = samples.size
        if end > 25 * SAMPLE_RATE:
            quiet = samples[17 * SAMPLE_RATE:22 * SAMPLE_RATE].reshape(-1, step)
            at = int(np.argmin(np.mean(quiet ** 2, axis=1)))
            end = 17 * SAMPLE_RATE + at * step + step // 2
        segment, samples = samples[:end], samples[end:]
        if np.max(np.abs(segment)) < 0.002:
            continue
        stream = recognizer.create_stream()
        stream.accept_waveform(SAMPLE_RATE, segment)
        recognizer.decode_stream(stream)
        value = stream.result.text.strip()
        if value:
            result.append(value)
    return "".join(result)


def transcribe(payload):
    pcm = _pcm(payload)
    if not available():
        raise BizError(50301, UNAVAILABLE)
    if not _slot.acquire(timeout=2):
        raise BizError(42901, "语音转写繁忙，请稍后重试。")
    try:
        text = _speech(pcm)
    except BizError:
        raise
    except Exception:
        raise BizError(50301, UNAVAILABLE) from None
    finally:
        _slot.release()
    if not re.search(r"[\u3400-\u9fffA-Za-z0-9]", text):
        raise bad_request(NO_SPEECH)
    # 仅处理开头明确唤醒助手的同音词，不替换正文中的联系人。
    return re.sub(r"^((?:你好|您好)[，, ]*)小[菊局橘](?=[，, ]*请帮我)", r"\1小聚", text)
