"""反向 WS 传输层：鉴权与「只断自己这一条」。

两个都是踩过的坑：
  · 空 token 时不看来源 → 任意网页都能连本机伪装成白名单里的人；
  · 旧连接晚到的收尾把新连接掐掉 → 重连时界面「已连接 → 立刻断开」来回抖。
"""

from __future__ import annotations

import asyncio

import pytest

from app.qq.transport import ReverseTransport


class TestAuthorize:
    def test_empty_token_rejects_browser_origin(self) -> None:
        """浏览器 WebSocket 不受同源策略限制，空 token 时必须看 Origin。"""
        transport = ReverseTransport("")
        assert transport.authorize(None, origin="https://evil.example") is False

    def test_empty_token_allows_adapter_without_origin(self) -> None:
        """NapCat 不带 Origin——正常的本机适配器不受影响。"""
        transport = ReverseTransport("")
        assert transport.authorize(None) is True
        assert transport.authorize("", origin=None) is True

    def test_token_still_checked(self) -> None:
        transport = ReverseTransport("s3cret")
        assert transport.authorize("s3cret") is True
        assert transport.authorize("Bearer s3cret") is True
        assert transport.authorize("wrong") is False
        assert transport.authorize(None) is False


class FakeWS:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def receive_text(self) -> str:
        await asyncio.Event().wait()  # 永远等下去，pump 保持存活
        raise AssertionError("unreachable")

    async def send_text(self, text: str) -> None:
        self.sent.append(text)


class TestDetachIdentity:
    async def test_old_connection_detach_does_not_kill_new_one(self) -> None:
        transport = ReverseTransport("")
        first, second = FakeWS(), FakeWS()

        await transport.attach(first)
        await transport.attach(second)  # 重连：这一刻 _ws 已经是 second
        try:
            await transport.detach(first)  # 旧连接的处理协程晚一步才走到 finally

            assert transport.connected is True, "旧连接的收尾把新连接掐断了"
            assert transport._ws is second  # noqa: SLF001
        finally:
            await transport.detach(second)

    async def test_detach_without_identity_still_closes(self) -> None:
        transport = ReverseTransport("")
        await transport.attach(FakeWS())
        await transport.detach()
        assert transport.connected is False


@pytest.mark.parametrize("origin", [None, "http://127.0.0.1:8080"])
async def test_configured_token_follows_token_rule(origin: str | None) -> None:
    transport = ReverseTransport("t0ken")
    assert transport.authorize("t0ken", origin=origin) is True
    assert transport.authorize("bad", origin=origin) is False
