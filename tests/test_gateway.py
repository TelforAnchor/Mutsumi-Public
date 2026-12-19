"""事件网关：防抖归并的单位必须是「会话里的这一个人」。

真人连发几条要等他说完再回，这是防抖的意义；但群里的两个人前后脚说话
**不能**并成一条——那会把 B 的话算到 A 头上（`user_id` 取的是第一条），
回复身份和「群里读谁的私人记忆」的判定都会跟着串。
"""

from __future__ import annotations

import asyncio
from typing import Any

from app.config import Settings
from app.qq.gateway import Gateway
from app.qq.models import IncomingMessage


class FakeClient:
    """网关只用到 `on()` 和 `self_id`。"""

    def __init__(self) -> None:
        self.self_id = 0
        self.handlers: dict[str, Any] = {}

    def on(self, event: str, handler: Any) -> None:
        self.handlers[event] = handler


def _settings(tmp_path: Any, debounce: float = 0.05) -> Settings:
    return Settings(  # type: ignore[call-arg]
        _env_file=None,
        data_dir=tmp_path,
        debounce_seconds=debounce,
        log_level="WARNING",
    )


def _payload(*, user_id: int, group_id: int | None, text: str, message_id: int = 1) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "post_type": "message",
        "message_type": "group" if group_id else "private",
        "user_id": user_id,
        "self_id": 0,
        "message_id": message_id,
        "time": 1_760_000_000,
        "message": [{"type": "text", "data": {"text": text}}],
    }
    if group_id:
        payload["group_id"] = group_id
    return payload


async def _collect(gateway: Gateway) -> list[IncomingMessage]:
    received: list[IncomingMessage] = []

    async def handler(message: IncomingMessage) -> None:
        received.append(message)

    gateway.bind(handler)
    return received


async def _settle(seconds: float = 0.2) -> None:
    await asyncio.sleep(seconds)


class TestDebounceMerge:
    async def test_same_user_messages_merge(self, tmp_path: Any) -> None:
        gateway = Gateway(FakeClient(), _settings(tmp_path))  # type: ignore[arg-type]
        received = await _collect(gateway)

        await gateway._on_message(_payload(user_id=111, group_id=None, text="在吗", message_id=1))
        await gateway._on_message(_payload(user_id=111, group_id=None, text="那个", message_id=2))
        await _settle()

        assert len(received) == 1
        assert received[0].text == "在吗\n那个"
        assert gateway.stats["merged"] == 1

    async def test_group_messages_never_enter_the_buffer(self, tmp_path: Any) -> None:
        """群聊在协议入口丢弃。"""
        gateway = Gateway(FakeClient(), _settings(tmp_path))  # type: ignore[arg-type]
        received = await _collect(gateway)

        await gateway._on_message(_payload(user_id=111, group_id=100000003, text="我先说", message_id=1))
        await gateway._on_message(_payload(user_id=222, group_id=100000003, text="我接着说", message_id=2))
        await _settle()

        assert received == []
        # 跨人归并等于把 B 的话算给 A，这条统计必须保持 0
        assert gateway.stats["merged"] == 0

    async def test_different_users_in_private_never_merge(self, tmp_path: Any) -> None:
        gateway = Gateway(FakeClient(), _settings(tmp_path))  # type: ignore[arg-type]
        received = await _collect(gateway)

        await gateway._on_message(_payload(user_id=111, group_id=None, text="A", message_id=1))
        await gateway._on_message(_payload(user_id=222, group_id=None, text="B", message_id=2))
        await _settle()

        assert [m.user_id for m in received] == [111, 222]

    async def test_flush_dispatches_each_pending_bucket(self, tmp_path: Any) -> None:
        """关停时不能吞消息：每个待合并桶都要交出去。"""
        gateway = Gateway(FakeClient(), _settings(tmp_path, debounce=5.0))  # type: ignore[arg-type]
        received = await _collect(gateway)

        await gateway._on_message(_payload(user_id=111, group_id=None, text="A", message_id=1))
        await gateway._on_message(_payload(user_id=222, group_id=None, text="B", message_id=2))
        assert received == []

        await gateway.flush()
        assert sorted(m.text for m in received) == ["A", "B"]
