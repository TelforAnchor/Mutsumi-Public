"""发送层的预算与配额：所有出口都必须经过同一道闸门。"""

from __future__ import annotations

from typing import Any

from app.config import Settings
from app.core.ratelimit import DailyBudget
from app.qq.models import Segment
from app.qq.sender import Recipient, Sender


class FakeClient:
    def __init__(self) -> None:
        self.sent: list[tuple[str, Any]] = []

    async def send_private_msg(self, user_id: int, message: list[dict[str, Any]]) -> int:
        self.sent.append((f"private:{user_id}", message))
        return 1

    async def send_group_msg(self, group_id: int, message: list[dict[str, Any]]) -> int:
        self.sent.append((f"group:{group_id}", message))
        return 1


def _sender(tmp_path: Any, limit: int) -> tuple[Sender, FakeClient]:
    settings = Settings(  # type: ignore[call-arg]
        _env_file=None,
        data_dir=tmp_path,
        log_level="WARNING",
        typing_delay_min_ms=0,
        typing_delay_max_ms=0,
        typing_ms_per_char_min=0,
        typing_ms_per_char_max=0,
        bubble_gap_min_ms=0,
        bubble_gap_max_ms=0,
    )
    client = FakeClient()
    budget = DailyBudget(tmp_path / "budget.json", limit)
    return Sender(client, settings, budget), client  # type: ignore[arg-type]


class TestSegmentBudget:
    async def test_send_segments_respects_daily_budget(self, tmp_path: Any) -> None:
        """表情包走 send_segments，也必须计入每日发送上限。

        这是一条额外的 QQ 消息；早先它绕过 `_deliver`，于是配额为 0 时
        文字被拦、表情包照样发出去——防风控的硬上限形同虚设。
        """
        sender, client = _sender(tmp_path, limit=0)

        sent = await sender.send_segments(
            Recipient(user_id=100), [Segment("text", {"text": "😊"})], typing=False
        )

        assert sent is False
        assert client.sent == []
        assert sender.stats["budgetBlocked"] == 1

    async def test_send_segments_consumes_one_unit(self, tmp_path: Any) -> None:
        sender, client = _sender(tmp_path, limit=5)

        sent = await sender.send_segments(
            Recipient(user_id=100), [Segment("text", {"text": "😊"})], typing=False
        )

        assert sent is True
        assert len(client.sent) == 1
        assert sender.budget.stats()["used"] == 1


async def test_partial_delivery_reports_only_successful_bubbles(tmp_path):
    sender, client = _sender(tmp_path, limit=20)
    original = client.send_private_msg

    async def fail_second(user_id, message):
        if client.sent:
            raise RuntimeError("connection lost")
        return await original(user_id, message)

    client.send_private_msg = fail_second
    delivered = []
    ok = await sender.send_bubbles(
        Recipient(user_id=100), ["雨停了。", "出去走走。"], typing=False, delivered=delivered,
    )
    assert ok is False
    assert delivered == ["雨停了。"]


async def test_explicit_long_reply_limit_reaches_sender(tmp_path):
    sender, client = _sender(tmp_path, limit=20)
    sender.settings.max_bubbles = 2
    delivered = []
    assert await sender.send_bubbles(
        Recipient(user_id=100), ["一", "二", "三"], typing=False,
        max_bubbles=3, delivered=delivered,
    )
    assert delivered == ["一", "二", "三"]
    assert len(client.sent) == 3
