"""语音只回填文本，不能改变账号或自动创建任务。"""
import io
import os
import wave
from pathlib import Path

import pytest

from app.core.config import settings
from app.core.permissions import STARTER_ROLE
from app.services import xiaoju_voice as voice
from tests.conftest import data

BASE = "/api/v1/assistant/voice"


def wav(frames=16000, rate=16000, channels=1, amplitude=50):
    out = io.BytesIO()
    with wave.open(out, "wb") as f:
        f.setparams((channels, 2, rate, 0, "NONE", "not compressed"))
        f.writeframes(amplitude.to_bytes(2, "little") * frames * channels)
    return out.getvalue()


def send(client, headers, body):
    return client.post(BASE + "/transcribe", headers=headers, files={"file": ("voice.wav", body, "audio/wav")})


def test_voice_permission(client, db):
    from tests.test_business_owner_access import make_user
    assert client.get(BASE + "/status").status_code == 401
    assert send(client, {}, wav()).status_code == 401
    user, limited = make_user(db, "基础员工", role=STARTER_ROLE, menus=["operations"])
    assert client.get(BASE + "/status", headers=limited).status_code == 200
    user.workbench_enabled = False
    db.commit()
    assert client.get(BASE + "/status", headers=limited).status_code == 403
    assert send(client, limited, wav()).status_code == 403
    _, grant = make_user(db, "已开通语音", role=STARTER_ROLE, menus=["xiaoju"])
    assert data(client.get(BASE + "/status", headers=grant))["max_seconds"] == 60


def test_unavailable_is_explicit(client, login, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "assistant_voice_model_dir", tmp_path)
    headers = login("admin")
    assert not data(client.get(BASE + "/status", headers=headers))["available"]
    assert send(client, headers, wav()).status_code == 503


@pytest.mark.parametrize("body", [b"invalid", wav(500), wav(rate=48000), wav(channels=2),
                                  wav()[:-2], wav(16000 * 60 + 1), bytes(voice.MAX_BYTES + 1)])
def test_invalid_audio_cannot_start_engine(client, login, monkeypatch, body):
    monkeypatch.setattr(voice, "_speech", lambda _: pytest.fail("不应启动识别"))
    assert send(client, login("admin"), body).status_code == 400


def test_text_only_without_sending_or_changing_names(client, login, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "storage_dir", tmp_path / "files")
    monkeypatch.setattr(voice, "available", lambda: True)
    monkeypatch.setattr(voice, "_speech", lambda _: "你好，小菊，请帮我给小菊布置一个任务。")
    reply = send(client, login("admin"), wav())
    assert data(reply) == {"text": "你好，小聚，请帮我给小菊布置一个任务。"}
    assert "no-store" in reply.headers["cache-control"]
    assert not (tmp_path / "xiaoju/tasks").exists()


def test_busy_and_recognition_error(client, login, monkeypatch):
    monkeypatch.setattr(voice, "available", lambda: True)
    monkeypatch.setattr(voice._slot, "acquire", lambda timeout: False)
    assert send(client, login("admin"), wav()).status_code == 429
    monkeypatch.undo()
    monkeypatch.setattr(voice, "available", lambda: True)
    def fail(_):
        raise RuntimeError("private audio error")
    monkeypatch.setattr(voice, "_speech", fail)
    reply = send(client, login("admin"), wav())
    assert reply.status_code == 503 and "private audio" not in reply.text


def test_local_model_silence_and_mandarin(client, login):
    if not voice.available():
        pytest.skip("未安装本地模型")
    headers = login("chenjing")
    assert send(client, headers, wav(amplitude=0)).status_code == 400
    if sample := os.environ.get("VOICE_TEST_WAV"):
        result = data(send(client, headers, Path(sample).read_bytes()))
        assert "本月" in result["text"] and "回款" in result["text"]
