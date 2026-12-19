"""音频标签：标签翻译、置信度、语音印象注入。"""

from __future__ import annotations

from types import SimpleNamespace

from app.audio_tags import AudioTagger, describe_labels


def _labels(**named: float) -> list[dict]:
    return [{"label": label, "score": score} for label, score in named.items()]


class TestDescribe:
    def test_instrument_and_music(self) -> None:
        text = describe_labels(_labels(Piano=0.8, Music=0.7))
        assert "钢琴" in text
        assert "音乐" in text

    def test_singing(self) -> None:
        text = describe_labels(_labels(Singing=0.8, Guitar=0.6))
        assert "有人在唱歌" in text
        assert "吉他" in text

    def test_ambient(self) -> None:
        text = describe_labels(_labels(Rain=0.7))
        assert "雨声" in text

    def test_low_confidence_is_empty(self) -> None:
        assert describe_labels(_labels(Piano=0.1)) == ""

    def test_unmapped_labels_are_empty(self) -> None:
        assert describe_labels(_labels(Speech=0.9)) == ""


class TestTagger:
    def test_describe_uses_worker_labels(self, monkeypatch) -> None:
        tagger = AudioTagger(SimpleNamespace(audio_tags_enabled=True))

        async def fake_labels(_audio):
            return _labels(Piano=0.9, Singing=0.5)

        monkeypatch.setattr(tagger, "labels", fake_labels)

        import asyncio

        text = asyncio.run(tagger.describe("x.wav"))
        assert "钢琴" in text and "唱歌" in text

    def test_unavailable_without_model(self, tmp_path) -> None:
        tagger = AudioTagger(
            SimpleNamespace(
                audio_tags_enabled=True,
                audio_tag_python=str(tmp_path / "missing.exe"),
                audio_tag_model_dir=str(tmp_path / "missing-model"),
            )
        )
        assert tagger.available() is False


class TestPrompt:
    def test_voice_impression_is_in_message_content(self, tmp_path) -> None:
        import asyncio

        from app.asr import ASRResult
        from app.llm.pipeline import DialogPipeline
        from app.qq.models import IncomingMessage, Segment

        class FakeASR:
            async def transcribe_voice(self, _client, _data):
                return ASRResult(text="我在听歌", audio_path=str(tmp_path / "v.wav"))

        class FakeTags:
            async def describe(self, _audio):
                return "钢琴；像一段音乐"

        pipeline = DialogPipeline.__new__(DialogPipeline)
        pipeline.asr = FakeASR()
        pipeline.audio_tags = FakeTags()
        pipeline.sender = SimpleNamespace(client=SimpleNamespace())
        pipeline.vision = None
        pipeline.stats = {}

        message = IncomingMessage(
            message_id=1, user_id=100, self_id=200, message_type="private",
            text="[语音]", segments=[Segment("voice", {"file": "v.silk"})],
            images=[], sender_name="小林", timestamp=0,
        )
        content = asyncio.run(pipeline._compose_user_content(message))

        assert "我在听歌" in content
        assert "声音印象" in content
        assert "钢琴" in content
