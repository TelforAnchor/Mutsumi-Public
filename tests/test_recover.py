"""思考草稿恢复链（照桌宠的标准）。

桌宠的判定与话术见 var/tmp/pet_literals.txt：
    [Reasoning回退] content为空，reasoning_content长度=
    [Reasoning回退] content为空，但从reasoning_content中提取到了JSON内容 (
    (content_and_reasoning_empty：reasoning_content也为空) / (reasoning_only：reasoning_content有…)
    【空回复短重试】/【空回复短重试成功】/【空回复短重试仍无可用回复】/【空回复本地兜底】
"""

from __future__ import annotations

from app.config import LLMSlot
from app.llm.client import ChatResult, LLMClient
from app.llm.output import PASS_SENTINEL, parse_reply
from app.llm.recover import (
    EMPTY_RETRY_EVENT,
    inspect_empty,
    recover_from_reasoning,
    usable,
)

# 一段典型的散文式思考草稿：里面有 JSON，但同时有大量推理文字
THINKING_WITH_JSON = (
    "他问我早上好。我需要保持若叶睦的克制语气，不要热情过头。"
    "先想想她此刻在做什么——应该在院子里照看黄瓜。"
    '那么最终输出：{"text":"……早。","emotion":"calm","action":"（抬眼看了看他）"} '
    "这样应该符合人设。"
)
THINKING_ONLY = "他问我早上好。我该怎么回答呢。要保持克制。嗯，还是先沉默一下比较好。"


class TestClassification:
    def test_both_empty(self) -> None:
        report = inspect_empty("", "")
        assert report.kind == "content_and_reasoning_empty"
        assert report.content_empty and report.reasoning_empty

    def test_reasoning_only(self) -> None:
        """只想不答 —— 正是能救回来的那一类。"""
        report = inspect_empty("   ", THINKING_ONLY)
        assert report.kind == "reasoning_only"
        assert report.reasoning_chars == len(THINKING_ONLY)

    def test_ok_when_content_present(self) -> None:
        report = inspect_empty('{"text":"嗯。"}', "")
        assert not report.content_empty
        assert report.kind == "ok"


class TestUsable:
    def test_pass_is_usable(self) -> None:
        """`[PASS]` 是她**主动选择不开口**，是明确的决定，不是空回复。

        实测踩过：把它当空回复送去重试，重试拿回「嗯。」就把她的沉默推翻了。
        """
        assert usable(parse_reply(PASS_SENTINEL)) is True

    def test_empty_is_not_usable(self) -> None:
        assert usable(parse_reply('{"text":"","action":""}')) is False

    def test_plain_text_is_usable(self) -> None:
        # 模型偶尔回纯文本也是合法回复，不该被当成空回复去重试
        assert usable(parse_reply("嗯。")) is True


class TestReasoningRecovery:
    def test_extracts_json_from_thinking(self) -> None:
        reply = recover_from_reasoning(THINKING_WITH_JSON)
        assert reply is not None
        assert reply.text == "……早。"
        assert "recovered_from_reasoning" in reply.warnings

    def test_prose_without_json_returns_none(self) -> None:
        assert recover_from_reasoning(THINKING_ONLY) is None

    def test_empty_thinking_returns_none(self) -> None:
        assert recover_from_reasoning("") is None
        assert recover_from_reasoning("   ") is None

    def test_json_without_content_is_not_recovery(self) -> None:
        # 抠出来的 JSON 本身是空的，等于没救回来
        assert recover_from_reasoning('想了半天。。。{"text":"","action":""}') is None

    def test_pass_inside_thinking_is_not_recovery(self) -> None:
        assert recover_from_reasoning(f"我觉得不该开口。{PASS_SENTINEL}") is None


class TestRetryEvent:
    def test_event_carries_the_lessons(self) -> None:
        """桌宠那条 System Event 有三个要点，缺一个都会让重试再次失败。"""
        assert "短重试" in EMPTY_RETRY_EVENT          # 让它知道这是自动重试
        assert "reasoning_content" in EMPTY_RETRY_EVENT  # 明确别再只想不答
        assert '"text"' in EMPTY_RETRY_EVENT          # 把 JSON 骨架摆出来
        assert "json" in EMPTY_RETRY_EVENT            # 显式带上 json 关键词


class TestChatResultCarriesReasoning:
    def test_reasoning_is_a_separate_field(self) -> None:
        """思考草稿必须**单独**带出来，不能塞进 text。

        旧代码是 `if content is None: content = reasoning_content`，
        等于把散文式草稿当正文，下游纯文本兜底会把她的「心里话」发出去。
        """
        result = ChatResult(text="", reasoning=THINKING_ONLY)
        assert result.text == ""
        assert result.reasoning == THINKING_ONLY


class TestParseChatKeepsDraftOutOfText:
    """直接锁住出过问题的那一行：正文与思考草稿必须分开。

    以前是 `if content is None: content = message.get("reasoning_content")`，
    于是 content 为 null 时草稿变成了正文。更早还漏了 `content: ""` 这种情形
    （现实里推理模型返回的就是空字符串，不是 null），整轮回复因此退化。
    """

    @staticmethod
    def _slot() -> LLMSlot:
        return LLMSlot(base_url="https://example.invalid/v1", api_key="k", model="m")

    def _parse(self, message: dict[str, object]) -> ChatResult:
        return LLMClient._parse_chat(
            {"choices": [{"message": message}], "model": "m"}, 1, self._slot()
        )

    def test_null_content_does_not_become_text(self) -> None:
        result = self._parse({"content": None, "reasoning_content": THINKING_ONLY})
        assert result.text == "", "草稿不能冒充正文"
        assert result.reasoning == THINKING_ONLY

    def test_empty_string_content_keeps_reasoning_separate(self) -> None:
        # 推理型模型的真实形态：content 是空字符串
        result = self._parse({"content": "", "reasoning_content": THINKING_WITH_JSON})
        assert result.text == ""
        assert result.reasoning == THINKING_WITH_JSON

    def test_normal_content_is_untouched(self) -> None:
        result = self._parse({"content": '{"text":"嗯。"}', "reasoning_content": "想了半天"})
        assert result.text == '{"text":"嗯。"}'
        assert result.reasoning == "想了半天"

    def test_missing_reasoning_defaults_to_empty(self) -> None:
        assert self._parse({"content": "嗯。"}).reasoning == ""

    def test_array_content_is_joined(self) -> None:
        result = self._parse({"content": [{"text": "嗯"}, {"text": "。"}]})
        assert result.text == "嗯。"
