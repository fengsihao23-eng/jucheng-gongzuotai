"""小聚语音输入。音频只在当前请求中处理，识别结果只返回给发起人。

升级特性：
- 维护聚成业务专有名词热词纠偏词典（HOTWORD_CORRECTIONS），仅修正常见粤普/同音误识，严格避免误改人名地名；
- 长语音采用滑动窗口连续低能量静音谷底切分与段间文本平滑拼接；
- 提供 voice_capabilities() 汇总支持的热词数、最大时长与可用状态。
"""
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
SEGMENT_TRIGGER_SECONDS = 25
SEGMENT_MIN_SECONDS = 16
SEGMENT_MAX_SECONDS = 23
NO_SPEECH = "没有听清语音，请靠近麦克风再说一次。"
UNAVAILABLE = "工作台语音转写暂时不可用，请使用键盘听写或稍后重试。"
ENGINE_LABEL = "SenseVoiceSmall · FunAudioLLM / FunASR, Alibaba Group · sherpa-onnx"
_slot = threading.BoundedSemaphore(1)

# 聚成业务高频专有名词纠偏词典（有序应用：长词组优先于短词组，严格排除可能碰撞人名地名的短词）
HOTWORD_CORRECTIONS: tuple[tuple[str, str], ...] = (
    # 公司、产品与集成平台
    ("聚城数智", "聚成数智"),
    ("巨成数智", "聚成数智"),
    ("聚诚数智", "聚成数智"),
    ("智慧小园", "智慧校园"),
    ("智慧消园", "智慧校园"),
    ("智慧孝园", "智慧校园"),
    ("校富通", "校付通"),
    ("校副通", "校付通"),
    ("笑付通", "校付通"),
    ("海康微视", "海康威视"),
    ("海康未视", "海康威视"),
    ("海康卫士", "海康威视"),
    ("海康寻检", "海康巡检"),
    ("海康勋检", "海康巡检"),
    ("海康巡建", "海康巡检"),
    ("企业微心", "企业微信"),
    ("企业微新", "企业微信"),
    ("企微心", "企业微信"),
    ("柠檬匀", "柠檬云"),
    ("柠檬运", "柠檬云"),
    ("柠檬允", "柠檬云"),
    ("腾讯乐想", "腾讯乐享"),
    ("腾讯乐响", "腾讯乐享"),
    ("工作抬", "工作台"),
    ("工做台", "工作台"),
    # 财务与回款
    ("回宽核销", "回款核销"),
    ("回款核消", "回款核销"),
    ("回款合销", "回款核销"),
    ("回宽", "回款"),
    ("应收账宽", "应收账款"),
    ("应受账款", "应收账款"),
    ("发票河验", "发票核验"),
    ("发票合验", "发票核验"),
    ("毛利律", "毛利率"),
    ("利润标", "利润表"),
    ("报销但", "报销单"),
    # 招投标、商机与项目运营
    ("招投表", "招投标"),
    ("招头标", "招投标"),
    ("朝投标", "招投标"),
    ("标树文件", "标书文件"),
    ("做标树", "做标书"),
    ("写标树", "写标书"),
    ("商击跟进", "商机跟进"),
    ("商击管理", "商机管理"),
    ("客户商击", "客户商机"),
    ("项目验受", "项目验收"),
    ("验受单", "验收单"),
    ("审批流成", "审批流程"),
    ("审批留程", "审批流程"),
    ("月度计画", "月度计划"),
    ("知识酷", "知识库"),
    ("代办事项", "待办事项"),
    ("待办世项", "待办事项"),
    ("技术派但", "技术派单"),
    ("客服公单", "客服工单"),
    ("技术公单", "技术工单"),
    ("巡建记录", "巡检记录"),
    ("设备巡建", "设备巡检"),
    ("考琴记录", "考勤记录"),
    ("考琴统计", "考勤统计"),
)

# 仅处理句首明确唤醒助手的同音词，绝不替换正文中的联系人姓名（如“给小菊布置任务”）
_WAKEWORD_PATTERNS: tuple[tuple[re.Pattern, str], ...] = (
    (
        re.compile(r"^((?:你好|您好|嗨|喂)[，, ]*)小[菊局橘居](?=[，, ]*(?:请帮我|帮我|请问|查一下|查下|看看|统计|整理|生成|导出|核对|打开|安排))"),
        r"\1小聚",
    ),
    (
        re.compile(r"^小[菊局橘居](?=[，, ]+(?:请帮我|帮我|请问|查一下|查下|看看|统计|整理|生成|导出|核对|打开|安排))"),
        "小聚",
    ),
)


def available():
    root = settings.assistant_voice_model_dir
    return (all((root / name).is_file() for name in ("model.int8.onnx", "tokens.txt"))
            and find_spec("sherpa_onnx") is not None and find_spec("numpy") is not None)


def voice_capabilities() -> dict:
    """返回语音转写能力元数据：可用状态、最大时长、采样率、业务热词词条数与分段策略。"""
    return {
        "available": available(),
        "max_seconds": MAX_SECONDS,
        "sample_rate": SAMPLE_RATE,
        "hotword_count": len(HOTWORD_CORRECTIONS),
        "segment_trigger_seconds": SEGMENT_TRIGGER_SECONDS,
        "segment_window_seconds": [SEGMENT_MIN_SECONDS, SEGMENT_MAX_SECONDS],
        "engine": ENGINE_LABEL,
    }


def apply_hotword_corrections(text: str) -> str:
    """对语音识别文本执行句首唤醒词与聚成业务专有名词纠偏，不误伤正文人名与地名。"""
    if not text:
        return ""
    result = text
    for pattern, repl in _WAKEWORD_PATTERNS:
        result = pattern.sub(repl, result, count=1)
    for wrong, right in HOTWORD_CORRECTIONS:
        if wrong in result:
            result = result.replace(wrong, right)
    return result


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


def _find_split_point(samples, sample_rate: int = SAMPLE_RATE) -> int:
    """在 [16s, 23s] 搜索窗口内寻找连续 300ms 能量最低的静音谷底作为切分点，降低跨字截断风险。"""
    import numpy as np

    total = samples.size
    if total <= SEGMENT_TRIGGER_SECONDS * sample_rate:
        return total
    step = sample_rate // 10  # 100ms 帧
    win_start = SEGMENT_MIN_SECONDS * sample_rate
    win_end = min(total, SEGMENT_MAX_SECONDS * sample_rate)
    usable = ((win_end - win_start) // step) * step
    if usable < step * 3:
        return min(total, 20 * sample_rate)
    frames = samples[win_start:win_start + usable].reshape(-1, step)
    energies = np.mean(frames ** 2, axis=1)
    # 3 帧（300ms）滑动平均寻找最平稳的静音谷底，避免在字词中间极短辅音停顿处误切
    smooth = np.convolve(energies, np.ones(3, dtype="float32") / 3.0, mode="valid")
    best_idx = int(np.argmin(smooth)) + 1  # 对应 3 帧静音谷底的中心帧
    return win_start + best_idx * step + step // 2


def _join_segments(parts: list[str]) -> str:
    """平滑拼接长语音分段识别结果，去除边界重复标点或多余空格。"""
    joined = ""
    for part in parts:
        chunk = part.strip()
        if not chunk:
            continue
        if joined and joined[-1] in "，。！？,.!?" and chunk[0] == joined[-1]:
            chunk = chunk[1:]
        joined += chunk
    return joined


def _speech(pcm):
    import numpy as np
    samples = np.frombuffer(pcm, dtype="<i2").astype("float32") / 32768
    if np.max(np.abs(samples)) < 0.002:
        raise bad_request(NO_SPEECH)
    recognizer = _recognizer(settings.assistant_voice_model_dir)
    result = []
    while samples.size:
        # 长语音在连续低能量静音谷底处切分，限制单段时长和推理内存。每个片段使用独立流。
        end = _find_split_point(samples, SAMPLE_RATE)
        segment, samples = samples[:end], samples[end:]
        if np.max(np.abs(segment)) < 0.002:
            continue
        stream = recognizer.create_stream()
        stream.accept_waveform(SAMPLE_RATE, segment)
        recognizer.decode_stream(stream)
        value = stream.result.text.strip()
        if value:
            result.append(value)
    return _join_segments(result)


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
    return apply_hotword_corrections(text)
