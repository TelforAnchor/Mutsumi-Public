"""TTS：触发条件、参考音频、合成、语音模式。"""

from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace

import httpx
import pytest

from app.memory.db import Database
from app.tts import (
    TTSResult,
    TTSService,
    set_voice_mode,
    should_speak,
    voice_mode,
    wants_voice,
)


class FakeReply:
    def __init__(self, emotion="calm", signal=0, text="嗯。", bubbles=None):
        self.emotion = emotion
        self.affection_signal = signal
        self.text = text
        self.bubbles = bubbles or []


class TestVoiceIntent:
    def test_on_phrases(self) -> None:
        assert wants_voice("后面几句用语音说吧") is True
        assert wants_voice("给我发语音") is True

    def test_off_phrases(self) -> None:
        assert wants_voice("别发语音了，打字吧") is False

    def test_none_when_not_mentioned(self) -> None:
        assert wants_voice("今天天气不错") is None

    def test_want_to_hear_voice(self) -> None:
        assert wants_voice("我想听小睦的声音了，好不好？") is True
        assert wants_voice("可以给我发几句语音吗") is True


class TestShouldSpeak:
    def test_voice_mode_wins(self, db: Database) -> None:
        set_voice_mode(db, True)
        assert voice_mode(db) is True
        assert should_speak(db, FakeReply("calm", 0)) is True

    def test_emotion_needs_threshold(self, db: Database) -> None:
        assert should_speak(db, FakeReply("happy", 1), min_signal=3) is False
        assert should_speak(db, FakeReply("happy", 5), min_signal=3) is True

    def test_calm_does_not_speak(self, db: Database) -> None:
        assert should_speak(db, FakeReply("calm", 9)) is False

    def test_cooldown(self, db: Database) -> None:
        now = datetime(2026, 10, 20, 12, 0)
        assert should_speak(db, FakeReply("sad", 5), cooldown_minutes=10, now=now) is True
        assert should_speak(db, FakeReply("sad", 5), cooldown_minutes=10, now=now) is False


class TestSynthesize:
    async def test_japanese_reference_with_chinese_target(self, db, tmp_path):
        import json

        ref = tmp_path / "normal" / "生日快乐.wav"
        ref.parent.mkdir()
        ref.write_bytes(b"RIFF")
        ref.with_suffix(".json").write_text(json.dumps(
            {"language":"ja","text":"誕生日、おめでとう。"}),encoding="utf-8")
        (tmp_path/"voice_profile.json").write_text(json.dumps(
            {"default":"normal/生日快乐.wav","emotions":{},
             "inference":{"text_split_method":"cut0","parallel_infer":False,
                          "use_cuda_graph":False,"sample_steps":32,"cfg_rate":1.3,
                          "ref_audio_path":"must-not-override"}}),encoding="utf-8")
        seen = []

        def handler(request):
            seen.append(json.loads(request.content))
            return httpx.Response(200,content=TestAudioTrim._wav([(1,.5)]))

        service = TTSService(db,SimpleNamespace(tts_enabled=True,tts_ref_dir=str(tmp_path)),
                             transport=httpx.MockTransport(handler))
        assert (await service.synthesize("生日快乐。")).ok
        assert seen[0]["text_lang"] == "zh"
        assert seen[0]["prompt_lang"] == "ja"
        assert seen[0]["prompt_text"] == "誕生日、おめでとう。"
        assert seen[0]["text_split_method"] == "cut0"
        assert seen[0]["parallel_infer"] is False
        assert seen[0]["sample_steps"] == 32
        assert seen[0]["ref_audio_path"] == str(ref.resolve())

    @pytest.mark.parametrize("text", ["……", "...！？", "💚", "\u200b"])
    async def test_non_speech_never_calls_or_starts_server(self, text, db, monkeypatch):
        service = TTSService(db, SimpleNamespace(tts_enabled=True, tts_on_demand=True))

        def unexpected(*args, **kwargs):
            pytest.fail("无台词时不应读取参考音频或连接服务")

        monkeypatch.setattr(service, "ref_audio", unexpected)
        result = await service.synthesize(text)
        assert not result.ok
        assert service.stats == {"ok": 0, "failed": 0}

    async def test_http_error_keeps_service_reason_and_success_clears_it(self, db, tmp_path):
        import json

        (tmp_path / "normal").mkdir()
        (tmp_path / "normal/a.wav").write_bytes(b"RIFF")
        calls = []

        def handler(request):
            calls.append(json.loads(request.content))
            if len(calls) == 1:
                return httpx.Response(400, json={"message": "tts failed", "Exception": "no text segments"})
            return httpx.Response(200, content=TestAudioTrim._wav([(1, .5)]))

        service = TTSService(db, SimpleNamespace(tts_enabled=True, tts_ref_dir=str(tmp_path)),
                             transport=httpx.MockTransport(handler))
        failed = await service.synthesize("晚安。")
        assert not failed.ok
        assert "HTTP 400" in failed.error and "no text segments" in failed.error
        assert (await service.synthesize("……嗯。", emotion="shy")).ok
        assert service._last_error == ""
        assert calls[-1]["text"] == "嗯。"

    def test_returns_audio_bytes(self, tmp_path, db: Database) -> None:
        ref = tmp_path / "normal"
        ref.mkdir()
        (ref / "normal1.wav").write_bytes(b"RIFF")
        settings = SimpleNamespace(
            tts_enabled=True,
            tts_api_url="http://tts.local",
            tts_ref_dir=str(tmp_path),
            tts_timeout_seconds=10,
        )

        def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.path == "/tts"
            return httpx.Response(200, content=TestAudioTrim._wav([(1, .5)]))

        service = TTSService(db, settings, transport=httpx.MockTransport(handler))
        result = asyncio.run(service.synthesize("你好。", emotion="calm"))

        assert result.ok is True
        from app.tts_audio import read_wav
        parsed = read_wav(result.audio)
        assert parsed.first / parsed.rate >= .749
        assert (parsed.count-parsed.last) / parsed.rate >= .749

    def test_disabled_returns_error(self, db: Database) -> None:
        service = TTSService(db, SimpleNamespace(tts_enabled=False))
        assert asyncio.run(service.synthesize("你好")).ok is False

    def test_emotion_maps_to_folder(self, tmp_path, db: Database) -> None:
        for folder in ("normal", "excited", "cold"):
            (tmp_path / folder).mkdir()
            (tmp_path / folder / "a.wav").write_bytes(b"x")
        settings = SimpleNamespace(
            tts_enabled=True, tts_api_url="http://x", tts_ref_dir=str(tmp_path)
        )
        service = TTSService(db, settings)

        assert service.ref_audio("happy").parent.name == "normal"
        assert service.ref_audio("calm").parent.name == "cold"


class TestPipelineVoice:
    async def test_silent_turn_skips_tts_without_consuming_voice_request(self, db):
        from app.llm.output import CharacterReply
        from app.llm.pipeline import DialogPipeline
        from app.qq.models import IncomingMessage

        class FakeTTS:
            enabled = True

            async def synthesize(self, *args, **kwargs):
                pytest.fail("纯省略号不应触发合成")

        pipeline = DialogPipeline.__new__(DialogPipeline)
        pipeline.tts = FakeTTS()
        pipeline.settings = SimpleNamespace()
        message = IncomingMessage(message_id=1, user_id=100, self_id=200,
                                  message_type="private", text="发语音", segments=[], images=[],
                                  sender_name="测试", timestamp=0)
        stack = SimpleNamespace(db=db, world_id="test")
        audio = await pipeline._maybe_voice(CharacterReply(text="……", emotion="silent"), message, stack)
        assert audio == b""
        from app.voice_policy import for_turn
        assert for_turn(stack, message).state()["remaining"] == 1

    async def test_explicit_request_turns_on_voice_mode(self, tmp_path) -> None:
        from app.llm.output import CharacterReply
        from app.llm.pipeline import DialogPipeline
        from app.qq.models import IncomingMessage

        class FakeTTS:
            enabled = True

            async def synthesize(self, text, *, emotion="calm"):
                return TTSResult(ok=True, audio=b"WAV")

        pipeline = DialogPipeline.__new__(DialogPipeline)
        pipeline.tts = FakeTTS()
        pipeline.settings = SimpleNamespace(
            tts_emotion_min_signal=3, tts_cooldown_minutes=10
        )
        db = Database(tmp_path / "voice.db")
        try:
            message = IncomingMessage(
                message_id=1, user_id=100, self_id=200, message_type="private",
                text="后面用语音说吧", segments=[], images=[], sender_name="小林", timestamp=0,
            )
            stack = SimpleNamespace(db=db, world_id="w1")
            audio = await pipeline._maybe_voice(CharacterReply(text="嗯。"), message, stack)

            assert audio == b"WAV"
            from app.voice_policy import for_turn
            assert for_turn(stack, message).active_request(__import__("datetime").datetime.now())
        finally:
            db.close()

    async def test_off_phrase_disables(self, tmp_path) -> None:
        from app.llm.output import CharacterReply
        from app.llm.pipeline import DialogPipeline
        from app.qq.models import IncomingMessage

        pipeline = DialogPipeline.__new__(DialogPipeline)
        pipeline.tts = SimpleNamespace(enabled=True)
        pipeline.settings = SimpleNamespace(
            tts_emotion_min_signal=3, tts_cooldown_minutes=10
        )
        db = Database(tmp_path / "voice2.db")
        try:
            set_voice_mode(db, True)
            message = IncomingMessage(
                message_id=1, user_id=100, self_id=200, message_type="private",
                text="别发语音了，打字吧", segments=[], images=[], sender_name="小林", timestamp=0,
            )
            stack = SimpleNamespace(db=db, world_id="w1")
            audio = await pipeline._maybe_voice(CharacterReply(text="嗯。"), message, stack)

            assert audio == b""
            from app.voice_policy import for_turn
            assert for_turn(stack, message).state()["mode"] == "text_only"
        finally:
            db.close()


class TestServerControl:
    def test_status_has_server_fields(self, db) -> None:
        service = TTSService(db, SimpleNamespace(tts_enabled=False, tts_port=59999))
        status = service.status()
        assert status["serverRunning"] is False
        assert status["portOpen"] is False
        assert status["port"] == 59999

    async def test_start_without_python_fails_fast(self, db, tmp_path) -> None:
        service = TTSService(
            db,
            SimpleNamespace(
                tts_python=str(tmp_path / "nope.exe"),
                tts_workdir=str(tmp_path),
                data_dir=tmp_path,
                tts_port=59999,
            ),
        )
        result = await service.start_server()
        assert result["ok"] is False
        assert "找不到 python" in result["error"]

    async def test_stop_when_not_running(self, db) -> None:
        service = TTSService(db, SimpleNamespace(tts_port=59999))
        result = await service.stop_server()
        assert result["ok"] is True


class TestVoiceModeBounded:
    def test_request_gives_three_turns_then_off(self, db) -> None:
        from app.tts import consume_voice_turn

        set_voice_mode(db, True)
        assert voice_mode(db) is True
        consume_voice_turn(db)
        consume_voice_turn(db)
        consume_voice_turn(db)
        assert voice_mode(db) is False

    def test_persistent_stays_on(self, db) -> None:
        from app.tts import consume_voice_turn

        set_voice_mode(db, True, persistent=True)
        for _ in range(10):
            consume_voice_turn(db)
        assert voice_mode(db) is True

    def test_text_request_turns_off(self, db) -> None:
        set_voice_mode(db, True)
        assert wants_voice("要求发文字即可") is False
        assert wants_voice("打字吧") is False


class TestAudioTrim:
    @staticmethod
    def _wav(parts: list[tuple[int, float]]) -> bytes:
        import io
        import math
        import wave

        chunks = []
        for kind, seconds in parts:
            frames = int(32000 * seconds)
            for index in range(frames):
                value = int(12000 * math.sin(2 * math.pi * 220 * index / 32000)) if kind else 0
                chunks.append(value)
        import struct

        data = b"".join(struct.pack("<h", value) for value in chunks)
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(32000)
            handle.writeframes(data)
        return buffer.getvalue()

    def test_trailing_silence_is_removed(self) -> None:
        from app.tts import trim_trailing_silence

        raw = self._wav([(1, 1.0), (0, 6.0)])
        trimmed = trim_trailing_silence(raw)

        assert len(trimmed) < len(raw) / 2

    def test_long_internal_gap_and_later_speech_are_preserved(self) -> None:
        from app.tts import trim_trailing_silence

        raw = self._wav([(1, 1.0), (0, 5.0), (1, 1.0)])
        trimmed = trim_trailing_silence(raw)

        assert len(trimmed) == len(raw)

    def test_short_clip_is_unchanged(self) -> None:
        from app.tts import trim_trailing_silence

        raw = self._wav([(1, 1.0)])
        assert len(trim_trailing_silence(raw)) <= len(raw)


class TestVoiceDenialGuard:
    def test_denial_is_not_spoken_and_request_is_retained(self, db) -> None:
        import asyncio
        from types import SimpleNamespace

        from app.llm.output import CharacterReply
        from app.llm.pipeline import DialogPipeline
        from app.qq.models import IncomingMessage
        from app.voice_policy import for_turn

        class FakeTTS:
            enabled = True

            def __init__(self) -> None:
                self.calls = []

            async def synthesize(self, text, *, emotion="calm"):
                self.calls.append(text)
                return SimpleNamespace(ok=True, audio=b"wav")

        class FakeStack:
            def __init__(self, database) -> None:
                self.db = database

        pipeline = DialogPipeline.__new__(DialogPipeline)
        pipeline.tts = FakeTTS()
        pipeline.settings = SimpleNamespace(tts_emotion_min_signal=3, tts_cooldown_minutes=10)
        message = IncomingMessage(
            message_id=1,
            user_id=100,
            self_id=200,
            message_type="private",
            text="现在呢，小睦能发语音了吗，我修了一下",
            segments=[],
            images=[],
            sender_name="小林",
            timestamp=0,
        )
        reply = CharacterReply(text="不行，还是发不了", bubbles=["不行，还是发不了"])

        stack = FakeStack(db)
        audio = asyncio.run(pipeline._maybe_voice(reply, message, stack))

        assert audio == b""
        assert not pipeline.tts.calls
        assert for_turn(stack, message).active_request(__import__("datetime").datetime.now())
