"""私聊「正在输入」的 OneBot 调用。"""

from __future__ import annotations

from typing import Any

from app.qq.client import OneBotClient


class TestSetInputStatus:
    async def test_typing_on_maps_to_event_type_one(self) -> None:
        client = OneBotClient(mode="reverse")
        captured: dict[str, Any] = {}

        async def fake_call(action: str, params: dict[str, Any] | None = None, **kwargs: Any):
            captured.update({"action": action, "params": params})
            return {}

        client.call = fake_call  # type: ignore[method-assign]

        assert await client.set_input_status(1000000001, True) is True
        assert captured["action"] == "set_input_status"
        assert captured["params"] == {"user_id": "1000000001", "event_type": 1}

    async def test_typing_off_maps_to_zero(self) -> None:
        client = OneBotClient(mode="reverse")
        captured: dict[str, Any] = {}

        async def fake_call(action: str, params: dict[str, Any] | None = None, **kwargs: Any):
            captured.update(params or {})
            return {}

        client.call = fake_call  # type: ignore[method-assign]

        await client.set_input_status(1, False)
        assert captured["event_type"] == 0

    async def test_failure_is_swallowed(self) -> None:
        client = OneBotClient(mode="reverse")

        async def boom(*args: Any, **kwargs: Any):
            raise RuntimeError("napcat down")

        client.call = boom  # type: ignore[method-assign]

        assert await client.set_input_status(1, True) is False
