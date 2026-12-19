"""ASR：可用性判断、子进程解析、语音段取文件、对话注入。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

from app.asr import ASRResult, ASRService


def _settings(tmp_path: Path, *, available: bool = True, **overrides):
    python = tmp_path / "runtime" / "python.exe"
    model = tmp_path / "model"
    if available:
        python.parent.mkdir(parents=True, exist_ok=True)
        python.write_bytes(b"")
        model.mkdir()
        (model / "model.bin").write_bytes(b"")
    base = {
        "asr_enabled": True,
        "asr_python": str(python),
        "asr_model_dir": str(model),
        "asr_language": "zh",
        "asr_device": "cpu",
        "asr_compute_type": "int8",
        "asr_timeout_seconds": 30,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


class FakeProcess:
    def __init__(self, payload: dict) -> None:
        self.payload = payload

    async def communicate(self, _input=None):
        return json.dumps(self.payload, ensure_ascii=False).encode("utf-8"), b""


def test_available_requires_model_and_python(tmp_path: Path) -> None:
    assert ASRService(_settings(tmp_path / "ok")).available() is True
    assert ASRService(_settings(tmp_path / "no-model", available=False)).available() is False
    assert ASRService(_settings(tmp_path / "off", asr_enabled=False)).available() is False


def test_transcribe_parses_worker_output(tmp_path: Path, monkeypatch) -> None:
    service = ASRService(_settings(tmp_path / "ok"))
    service._proc = SimpleNamespace(returncode=None)

    async def fake_exchange(payload, *, timeout):
        assert payload["audio"].endswith("voice.wav")
        return {"text": "他说明天想去爬山", "language": "zh", "duration": 3.2, "error": ""}

    monkeypatch.setattr(service, "_exchange", fake_exchange)
    audio = tmp_path / "voice.wav"
    audio.write_bytes(b"wav")

    result = asyncio.run(service.transcribe(audio))

    assert result.ok is True
    assert result.text == "他说明天想去爬山"
    assert result.duration == 3.2


def test_transcribe_handles_worker_error(tmp_path: Path, monkeypatch) -> None:
    service = ASRService(_settings(tmp_path / "err"))
    service._proc = SimpleNamespace(returncode=None)

    async def fake_exchange(payload, *, timeout):
        return {"text": "", "error": "CUDA out of memory"}

    monkeypatch.setattr(service, "_exchange", fake_exchange)
    audio = tmp_path / "voice.wav"
    audio.write_bytes(b"wav")

    result = asyncio.run(service.transcribe(audio))

    assert result.ok is False
    assert "CUDA" in result.error


def test_transcribe_voice_uses_get_record(tmp_path: Path, monkeypatch) -> None:
    service = ASRService(_settings(tmp_path))
    audio = tmp_path / "record.wav"
    audio.write_bytes(b"wav")
    calls: list[tuple[str, dict]] = []

    class FakeClient:
        async def call(self, action, params, **_kwargs):
            calls.append((action, params))
            return {"file": str(audio)}

    async def fake_transcribe(path):
        return ASRResult(text="转写结果", language="zh")

    monkeypatch.setattr(service, "transcribe", fake_transcribe)

    result = asyncio.run(service.transcribe_voice(FakeClient(), {"file": "abc.silk"}))

    assert result.text == "转写结果"
    assert calls[0][0] == "get_record"
    assert calls[0][1]["out_format"] == "wav"


class TestCompose:
    def test_voice_segment_becomes_text(self, tmp_path: Path) -> None:
        from app.llm.pipeline import DialogPipeline
        from app.qq.models import IncomingMessage, Segment

        class FakeASR:
            async def transcribe_voice(self, _client, _data):
                return ASRResult(text="今天有点累", language="zh")

        pipeline = DialogPipeline.__new__(DialogPipeline)
        pipeline.asr = FakeASR()
        pipeline.sender = SimpleNamespace(client=SimpleNamespace())
        pipeline.vision = None
        pipeline.stats = {}

        message = IncomingMessage(
            message_id=1, user_id=100, self_id=200, message_type="private",
            text="[语音]", segments=[Segment("voice", {"file": "a.silk"})],
            images=[], sender_name="小林", timestamp=0,
        )
        content = asyncio.run(pipeline._compose_user_content(message))

        assert "今天有点累" in content
        assert "语音" in content
