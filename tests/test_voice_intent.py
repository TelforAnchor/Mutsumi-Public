"""语音请求识别与“发不出来”守卫。"""

from __future__ import annotations

from app.llm.output import CharacterReply
from app.tts import wants_voice


class TestVoiceIntent:
    def test_common_explicit_requests(self) -> None:
        assert wants_voice("语音，语音午安，可以嘛") is True
        assert wants_voice("想听小睦的晚安语音") is True
        assert wants_voice("语音晚安") is True
        assert wants_voice("语音") is True
        assert wants_voice("发个语音听听") is True

    def test_off_and_unrelated(self) -> None:
        assert wants_voice("别发语音") is False
        assert wants_voice("今天用文字吧") is False
        assert wants_voice("语音识别坏了") is None
        assert wants_voice("发不出来") is None


def test_voice_denial_only_matches_explicit_voice_claim() -> None:
    from app.llm.pipeline import DialogPipeline

    denied = CharacterReply(bubbles=["语音……我发不出来。"])
    ordinary = CharacterReply(bubbles=["这个我发不出来。"])
    assert DialogPipeline._voice_denied(denied) is True
    assert DialogPipeline._voice_denied(ordinary) is False
