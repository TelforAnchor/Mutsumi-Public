"""反 OOC 守卫：硬违规要拦住，软违规要修好。"""

from __future__ import annotations

from app.llm.guard import autofix, fallback_reply, inspect
from app.llm.output import parse_reply


def _reply(text: str, action: str = "") -> object:
    payload = f'{{"text":{text!r},"action":{action!r}}}'.replace("'", '"')
    return parse_reply(payload)


class TestHardViolations:
    def test_ai_self_disclosure(self) -> None:
        report = inspect(_reply("作为一个AI，我不能回答这个问题。"))  # type: ignore[arg-type]
        assert report.needs_regeneration
        assert report.hard

    def test_model_mentions(self) -> None:
        for text in (
            "我是一个语言模型。",
            "我的设定里没有这一条。",
            "这只是角色扮演而已。",
            "抱歉，我无法继续这个话题。",
            "这涉及到我的系统提示。",
        ):
            report = inspect(_reply(text))  # type: ignore[arg-type]
            assert report.needs_regeneration, text

    def test_normal_character_lines_pass(self) -> None:
        for text in ("嗯。", "……", "今天的黄瓜长得还行。", "我不太会说话。", "你上次说的那个，我记住了。"):
            report = inspect(_reply(text))  # type: ignore[arg-type]
            assert not report.needs_regeneration, text

    def test_ai_word_inside_longer_word_is_ok(self) -> None:
        report = inspect(_reply("Aiko说的。"))  # type: ignore[arg-type]
        assert not report.needs_regeneration


class TestSoftViolations:
    def test_markdown_residue(self) -> None:
        report = inspect(_reply("**嗯。**"))  # type: ignore[arg-type]
        assert "markdown残留" in report.soft
        assert not report.needs_regeneration

    def test_emoji(self) -> None:
        report = inspect(_reply("嗯。😊"))  # type: ignore[arg-type]
        assert "emoji" in report.soft

    def test_kaomoji(self) -> None:
        report = inspect(_reply("嗯。(´・ω・)"))  # type: ignore[arg-type]
        assert "颜文字" in report.soft

    def test_filler(self) -> None:
        report = inspect(_reply("我理解你的感受。"))  # type: ignore[arg-type]
        assert "填充语" in report.soft

    def test_excess_exclamation(self) -> None:
        report = inspect(_reply("好棒！！"))  # type: ignore[arg-type]
        assert "感叹号堆砌" in report.soft

    def test_too_long(self) -> None:
        report = inspect(_reply("啊" * 300))  # type: ignore[arg-type]
        assert any("过长" in item for item in report.soft)
        assert not report.needs_regeneration


class TestAutofix:
    def test_strips_markdown_and_emoji(self) -> None:
        reply = parse_reply('{"text":"**嗯。**😊","action":"（看向窗外）"}')
        autofix(reply)
        assert reply.text == "嗯。"
        assert reply.action == "看向窗外"

    def test_collapses_exclamation(self) -> None:
        reply = parse_reply('{"text":"好！！"}')
        autofix(reply)
        assert reply.text == "好！"

    def test_removes_filler(self) -> None:
        reply = parse_reply('{"text":"我理解你的感受，那你早点休息。"}')
        autofix(reply)
        assert "我理解你的感受" not in reply.text
        assert "早点休息" in reply.text

    def test_keeps_content_intact(self) -> None:
        reply = parse_reply('{"text":"（沉默）……嗯。","action":""}')
        autofix(reply)
        assert reply.text == "……嗯。"
        assert reply.action == "沉默"


class TestBubbles:
    """真正发出去的是 `reply_bubbles`，守卫必须覆盖它们。

    模型按 `_FINAL_CHECK` 的要求把话放进气泡是**主路径**：
    只检查 `text` 时，「作为一个AI，我无法回答」放在气泡里就能原样发出去。
    """

    def test_bubbles_are_inspected(self) -> None:
        reply = parse_reply(
            '{"text":"嗯。","reply_bubbles":["作为一个AI，我无法回答。"]}'
        )
        report = inspect(reply)
        assert report.needs_regeneration
        assert "自称AI" in report.hard

    def test_soft_violation_in_bubbles_is_seen(self) -> None:
        reply = parse_reply('{"text":"嗯。","reply_bubbles":["笑死😂"]}')
        assert "emoji" in inspect(reply).soft

    def test_autofix_cleans_every_bubble(self) -> None:
        reply = parse_reply(
            '{"text":"OK","reply_bubbles":["**早。**😊","（´・ω・）在的"]}'
        )
        autofix(reply)
        assert reply.bubbles == ["早。", "在的"]

    def test_fallback_clears_bubbles(self) -> None:
        """兜底之后不能再用原来的气泡——否则违规那句照样发出去。"""
        reply = parse_reply(
            '{"text":"作为AI我无法回答。","reply_bubbles":["作为AI我无法回答。"]}'
        )
        fallback_reply(reply)
        assert reply.outgoing_bubbles() == ["……"]


class TestFallback:
    def test_fallback_is_short_and_in_character(self) -> None:
        reply = parse_reply('{"text":"作为AI我无法回答。","action":"（微笑）"}')
        fallback_reply(reply)
        assert reply.text == "……"
        assert reply.action == ""
        assert reply.emotion == "silent"
        assert "guard_fallback" in reply.warnings

    def test_fallback_output_is_not_empty(self) -> None:
        reply = fallback_reply(parse_reply(""))
        assert reply.outgoing() == "……"
