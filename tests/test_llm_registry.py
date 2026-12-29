"""模型槽位：vision 复用 chat 的 Key。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

from app.config import Settings
from app.llm.registry import ModelRegistry


def _settings(tmp_path: Path, **overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "_env_file": None,
        "data_dir": tmp_path,
        "llm_chat_base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "llm_chat_api_key": "sk-chat-key",
        "llm_chat_model": "qwen-plus-character",
        "llm_vision_base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "llm_vision_api_key": "",
        "llm_vision_model": "qwen3.7-flash",
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


def _registry(settings: Settings) -> ModelRegistry:
    return ModelRegistry(settings, cast(Any, None))


class TestVisionKeyInheritance:
    def test_same_provider_inherits_chat_key(self, tmp_path: Path) -> None:
        """识图没单独填 Key 时沿用聊天的 Key（同一供应商，Key 是账号级的）。

        早先 vision 必须单独配 Key：只配了聊天的人发图片永远只得到
        「（发来一张图片）」这个占位符，界面上还看不出哪里没配。
        """
        registry = _registry(_settings(tmp_path))

        slot = registry.slot("vision")

        assert slot.api_key == "sk-chat-key"
        assert registry.is_available("vision") is True

    def test_own_key_wins(self, tmp_path: Path) -> None:
        registry = _registry(_settings(tmp_path, llm_vision_api_key="sk-vision-key"))

        assert registry.slot("vision").api_key == "sk-vision-key"

    def test_different_provider_does_not_inherit(self, tmp_path: Path) -> None:
        """不同供应商不继承，免得把 A 家的 Key 发到 B 家去。"""
        registry = _registry(
            _settings(tmp_path, llm_vision_base_url="https://api.deepseek.com/v1")
        )

        assert registry.slot("vision").api_key == ""
        assert registry.is_available("vision") is False


class TestInheritLogging:
    def test_logs_only_once_per_process(self, tmp_path: Path, caplog: Any) -> None:
        """继承提示只播报一次。

        `slot("vision")` 会被状态轮询、`is_available()`、每次识图反复调用；
        逐次打 INFO 会把控制台刷满，看着像在反复重试。
        """
        import logging

        registry = _registry(_settings(tmp_path))

        with caplog.at_level(logging.INFO, logger="mutsumi.llm.registry"):
            for _ in range(5):
                registry.slot("vision")

        records = [item for item in caplog.records if "沿用 chat 槽位" in item.getMessage()]
        assert len(records) == 1

    def test_no_log_when_own_key_is_set(self, tmp_path: Path, caplog: Any) -> None:
        import logging

        registry = _registry(_settings(tmp_path, llm_vision_api_key="sk-vision"))

        with caplog.at_level(logging.INFO, logger="mutsumi.llm.registry"):
            registry.slot("vision")

        assert not [item for item in caplog.records if "沿用 chat 槽位" in item.getMessage()]


class TestNonQwenThinkingNormalization:
    async def test_glm_chat_clears_qwen_thinking_flags(self, tmp_path: Path) -> None:
        from unittest.mock import AsyncMock

        from app.llm.client import ChatResult

        settings = _settings(
            tmp_path,
            llm_chat_model="glm-5.3",
            llm_chat_thinking_mode="on",
            llm_chat_reasoning_effort="high",
            llm_chat_thinking_budget=4096,
        )
        client = AsyncMock()
        client.chat.return_value = ChatResult(text='{"text":"嗯。"}', model="glm-5.3")
        registry = ModelRegistry(settings, client)

        await registry.chat("chat", [{"role": "user", "content": "在吗"}])
        slot = client.chat.await_args.args[0]
        assert slot.model == "glm-5.3"
        assert slot.enable_thinking is None
        assert slot.thinking_budget is None
        assert slot.reasoning_effort == ""

    async def test_deepseek_director_uses_enable_thinking_without_budget(self, tmp_path: Path) -> None:
        from unittest.mock import AsyncMock

        from app.llm.client import ChatResult

        settings = _settings(
            tmp_path,
            llm_chat_model="qwen3.8-flash",
            llm_chat_thinking_mode="on",
            llm_chat_reasoning_effort="high",
            llm_director_model="deepseek-v4.1-flash-1214",
            llm_director_escalation_model="deepseek-v4.1-flash-1214",
        )
        client = AsyncMock()
        client.chat.return_value = ChatResult(text="{}", model="deepseek-v4.1-flash-1214")
        registry = ModelRegistry(settings, client)

        await registry.chat_director([{"role": "user", "content": "hi"}], escalate=False)
        slot_short = client.chat.await_args.args[0]
        assert slot_short.enable_thinking is False
        assert slot_short.thinking_budget is None
        assert slot_short.reasoning_effort == ""

        await registry.chat_director([{"role": "user", "content": "hi"}], escalate=True)
        slot_review = client.chat.await_args.args[0]
        assert slot_review.enable_thinking is True
        assert slot_review.thinking_budget is None
        assert slot_review.reasoning_effort == ""


class TestCompanionChatModelRouting:
    async def test_switches_chat_model_only_during_companion_or_game_mode(self, tmp_path: Path) -> None:
        from unittest.mock import AsyncMock

        from app.llm.client import ChatResult

        settings = _settings(
            tmp_path,
            llm_chat_model="qwen3.8-flash",
            llm_companion_chat_model="qwen4-35b-a3b",
            llm_director_model="deepseek-v4.1-flash-1214",
            llm_director_escalation_model="qwen4-max",
            companion_watch_enabled=False,
            resource_game_mode=False,
        )
        client = AsyncMock()
        client.chat.return_value = ChatResult(text='{"text":"嗯。"}', model="ok")
        registry = ModelRegistry(settings, client)

        # Daily mode -> C4 (qwen3.8-flash)
        await registry.chat("chat", [{"role": "user", "content": "日常"}])
        assert client.chat.await_args.args[0].model == "qwen3.8-flash"

        # Companion watch enabled -> C6 (qwen4-35b-a3b) for chat, director unchanged
        settings.companion_watch_enabled = True
        await registry.chat("chat", [{"role": "user", "content": "看视频"}])
        assert client.chat.await_args.args[0].model == "qwen4-35b-a3b"
        await registry.chat_director([{"role": "user", "content": "看视频"}], escalate=False)
        assert client.chat.await_args.args[0].model == "deepseek-v4.1-flash-1214"
        await registry.chat_director([{"role": "user", "content": "看视频"}], escalate=True)
        assert client.chat.await_args.args[0].model == "qwen4-max"

        # Game mode also uses companion chat model
        settings.companion_watch_enabled = False
        settings.resource_game_mode = True
        await registry.chat("chat", [{"role": "user", "content": "玩游戏"}])
        assert client.chat.await_args.args[0].model == "qwen4-35b-a3b"

        # Empty override falls back cleanly to llm_chat_model
        settings.llm_companion_chat_model = ""
        await registry.chat("chat", [{"role": "user", "content": "玩游戏"}])
        assert client.chat.await_args.args[0].model == "qwen3.8-flash"
