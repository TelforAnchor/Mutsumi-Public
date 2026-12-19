"""电脑媒体音：静音过滤、节流、文字印象、prompt 注入。"""

from __future__ import annotations

import struct
import wave
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from app.media_listen import MediaListener


def _wav(path: Path, *, amplitude: int = 8000, seconds: int = 1) -> Path:
    frames = b"".join(struct.pack("<h", amplitude if i % 2 else -amplitude) for i in range(8000 * seconds))
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(8000)
        handle.writeframes(frames)
    return path


def _settings(**overrides):
    base = {
        "media_listen_enabled": True,
        "media_listen_seconds": 5,
        "media_listen_interval_minutes": 30,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


class FakeTagger:
    def __init__(self, text: str = "钢琴；像一段音乐") -> None:
        self.text = text
        self.calls: list[Path] = []

    async def describe(self, path: Path) -> str:
        self.calls.append(path)
        return self.text


class TestObserve:
    async def test_disabled_returns_empty(self, tmp_path, db) -> None:
        listener = MediaListener(
            _settings(media_listen_enabled=False), tmp_path, db=db, capture=lambda _s: _wav(tmp_path / "a.wav")
        )
        assert await listener.observe() == ""

    async def test_impression_is_stored(self, tmp_path, db) -> None:
        tagger = FakeTagger()
        listener = MediaListener(
            _settings(), tmp_path, db=db, tagger=tagger,
            capture=lambda _s: _wav(tmp_path / "a.wav"),
        )

        line = await listener.observe()

        assert "钢琴" in line
        assert db.query("SELECT description FROM media_observations")
        assert listener.last_line()

    async def test_silence_is_ignored(self, tmp_path, db) -> None:
        tagger = FakeTagger()
        listener = MediaListener(
            _settings(), tmp_path, db=db, tagger=tagger,
            capture=lambda _s: _wav(tmp_path / "silent.wav", amplitude=0),
        )

        assert await listener.observe() == ""
        assert tagger.calls == []

    async def test_throttled(self, tmp_path, db) -> None:
        calls = {"n": 0}

        def capture(_seconds):
            calls["n"] += 1
            return _wav(tmp_path / "a.wav")

        db.set_meta("media_last_at", datetime.now().isoformat(timespec="seconds"))
        listener = MediaListener(_settings(), tmp_path, db=db, tagger=FakeTagger(), capture=capture)

        await listener.observe()

        assert calls["n"] == 0


class TestPrompt:
    def test_dynamic_block_mentions_media(self, tmp_path, db) -> None:
        from datetime import time as dt_time

        from app.core.clock import Clock
        from app.llm.pipeline import DialogPipeline
        from app.qq.models import IncomingMessage

        listener = MediaListener(_settings(), tmp_path, db=db, tagger=FakeTagger())
        listener._last_line = "他电脑里在放：钢琴；像一段音乐"
        db.set_meta("media_last_at", datetime.now().isoformat(timespec="seconds"))

        pipeline = DialogPipeline.__new__(DialogPipeline)
        pipeline.clock = Clock("Asia/Shanghai", dt_time(0, 30), dt_time(7, 30))
        pipeline.media = listener
        pipeline.screen = None
        pipeline.weather = None

        class FakeHistory:
            def last_user_at(self, _cid):
                return None

        message = IncomingMessage(
            message_id=1, user_id=100, self_id=200, message_type="private",
            text="在吗", segments=[], images=[], sender_name="小林", timestamp=0,
        )
        block = pipeline._dynamic_block(
            message, recalled="", history=FakeHistory(), recent=[]
        )

        assert "你听到" in block
        assert "钢琴" in block


class FakeASR:
    async def transcribe(self, _path):
        from app.asr import ASRResult

        return ASRResult(text="视频里说今天吃火锅")

    def available(self):
        return True


class FakeVision:
    async def describe_bytes(self, _data):
        return SimpleNamespace(ok=True, description="画面里是一口正在冒热气的锅")


class LabelTagger:
    async def labels(self, _path):
        return [
            {"label": "Speech", "score": 0.8},
            {"label": "Music", "score": 0.4},
        ]


class TestAudioVideoPair:
    async def test_audio_and_frame_are_combined(self, tmp_path, db) -> None:
        listener = MediaListener(
            _settings(),
            tmp_path,
            db=db,
            tagger=LabelTagger(),
            asr=FakeASR(),
            vision=FakeVision(),
            capture=lambda _s: _wav(tmp_path / "a.wav"),
            frame=lambda: b"jpeg",
        )

        line = await listener.observe()

        assert "声音里" in line
        assert "火锅" in line
        assert "画面" in line
        assert "锅" in line
