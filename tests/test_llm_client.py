"""LLM 客户端：整次调用的总超时与重试边界。

两个都是「看起来没事、真出事时很贵」的点：
  · 只有 httpx 的分项超时 → 上游每秒吐一个字节时永远读不完，主动消息任务卡在
    `running`，调度器从此不再进入下一轮；
  · 最后一次失败后仍然 backoff → 用户已经在等回复了，进程白睡几秒。
"""

from __future__ import annotations

import asyncio
import time

import httpx
import pytest

from app.config import LLMSlot
from app.llm.client import LLMClient, LLMError


def _slot() -> LLMSlot:
    return LLMSlot(base_url="http://127.0.0.1:9/v1", api_key="k", model="fake-model")


def _messages() -> list[dict[str, str]]:
    return [{"role": "user", "content": "在吗"}]


class TestTotalTimeout:
    async def test_hung_request_is_cut_off(self, monkeypatch: pytest.MonkeyPatch) -> None:
        client = LLMClient()

        async def hung(*args: object, **kwargs: object) -> object:
            await asyncio.sleep(30)

        monkeypatch.setattr(client._client, "post", hung)  # noqa: SLF001
        try:
            with pytest.raises(LLMError, match="超时"):
                await asyncio.wait_for(
                    client.chat(_slot(), _messages(), timeout=0.05, retries=2), timeout=2.0
                )
        finally:
            await client.close()

    async def test_without_timeout_it_still_works(self) -> None:
        client = LLMClient()

        class _Response:
            status_code = 200
            text = ""

            def json(self) -> dict[str, object]:
                return {
                    "model": "fake-model",
                    "choices": [{"message": {"content": "嗯"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1},
                }

        async def ok(*args: object, **kwargs: object) -> _Response:
            return _Response()

        client._client.post = ok  # type: ignore[method-assign]  # noqa: SLF001
        try:
            result = await client.chat(_slot(), _messages())
        finally:
            await client.close()
        assert result.text == "嗯"


class TestRetryBoundary:
    async def test_no_backoff_after_the_last_attempt(self, monkeypatch: pytest.MonkeyPatch) -> None:
        client = LLMClient()
        calls: list[int] = []

        async def fail(*args: object, **kwargs: object) -> object:
            calls.append(1)
            raise httpx.ConnectError("boom")

        monkeypatch.setattr(client._client, "post", fail)  # noqa: SLF001
        started = time.perf_counter()
        try:
            with pytest.raises(LLMError):
                await client.chat(_slot(), _messages(), retries=0)
        finally:
            await client.close()
        elapsed = time.perf_counter() - started

        assert len(calls) == 1
        # 旧实现在最后一次失败后还会 sleep 1.5s
        assert elapsed < 1.0, f"最后一次失败后不该再等（用了 {elapsed:.2f}s）"
