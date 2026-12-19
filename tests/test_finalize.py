import pytest

from app.llm.finalize import finalize_reply, voice_script
from app.llm.output import CharacterReply


def test_deduped_content_cannot_reach_voice():
    reply = CharacterReply(text="雨停了。琴也收好了。", bubbles=["雨停了。", "琴也收好了。"])
    result = finalize_reply(reply, ["雨停了。"], limit=5)
    assert result.bubbles == ["琴也收好了。"]
    assert result.reply.text == "琴也收好了。"
    assert voice_script(result.reply) == "琴也收好了。"
    assert result.deduped


def test_fallback_replaces_original_reply():
    result = finalize_reply(CharacterReply(text="雨停了。"), ["雨停了。"], limit=3)
    assert result.fallback
    assert result.reply.text == "\n".join(result.bubbles)
    assert "雨停了" not in voice_script(result.reply)


def test_voice_strips_actions_and_keeps_length_cap():
    reply = CharacterReply(text="（低头）" + "今天的练习还没有结束" * 5)
    script = voice_script(reply)
    assert "低头" not in script
    assert len(script) <= 24


def test_final_reply_does_not_repeat_action():
    result = finalize_reply(CharacterReply(text="雨停了。", action="（抬头）"), [], limit=3)
    assert result.reply.outgoing_bubbles() == result.bubbles


@pytest.mark.parametrize("text", ["……", "...！？", "（低头）……", "🥒💚", "\n \u200b"])
def test_silence_is_not_a_voice_script(text):
    reply = CharacterReply(text=text, bubbles=[text])
    assert voice_script(reply) == ""
    assert reply.text == text  # 原本的文字仍保留。


@pytest.mark.parametrize("text", ["……嗯。", "晚安。", "OK。", "明天 8 点。"])
def test_short_spoken_lines_are_preserved(text):
    assert voice_script(CharacterReply(text=text)) == text
