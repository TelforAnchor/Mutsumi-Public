"""OneBot 调用层的重试策略。

发消息和查东西的性质完全不同：查失败可以重查，发失败重发就是**用户收到重复消息**。
超时只说明「没收到回执」，不代表没发出去——NapCat 那边可能已经发出去了。
"""

from __future__ import annotations

from typing import Any

import pytest

from app.qq.client import OneBotClient


class FakeTransport:
    def __init__(self) -> None:
        self.connected = True
        self.sent: list[dict[str, Any]] = []

    async def send_raw(self, payload: dict[str, Any]) -> None:
        self.sent.append(payload)

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None


def _client() -> tuple[OneBotClient, FakeTransport]:
    client = OneBotClient(mode="forward")
    transport = FakeTransport()
    client.transport = transport  # type: ignore[assignment]
    return client, transport


@pytest.fixture(autouse=True)
def _fast_call_timeout() -> Any:
    """把 `call()` 的默认超时压到 0.05s。

    发送接口不透传 timeout（它们就该用默认值），而 15s × 用例数会把测试拖成分钟级。
    """
    defaults = OneBotClient.call.__kwdefaults__
    assert defaults is not None
    original = dict(defaults)
    defaults["timeout"] = 0.05
    try:
        yield
    finally:
        defaults.clear()
        defaults.update(original)


class TestSendDoesNotRetry:
    async def test_private_send_times_out_after_one_attempt(self) -> None:
        client, transport = _client()

        with pytest.raises(TimeoutError):
            await client.send_private_msg(100, [{"type": "text", "data": {"text": "在吗"}}])

        # 旧行为会重试 2 次 → 这段文字发 3 遍
        assert len(transport.sent) == 1
        assert transport.sent[0]["action"] == "send_private_msg"

    async def test_group_send_times_out_after_one_attempt(self) -> None:
        client, transport = _client()

        with pytest.raises(TimeoutError):
            await client.send_group_msg(100000003, [{"type": "text", "data": {"text": "嗯"}}])

        assert len(transport.sent) == 1

    async def test_retried_read_call_still_retries(self) -> None:
        """只读接口保持原有重试：它们重试不会产生副作用。"""
        client, transport = _client()

        with pytest.raises(TimeoutError):
            await client.call("get_login_info", {}, timeout=0.01, retries=2)

        assert len(transport.sent) == 3
