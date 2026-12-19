"""Offline regressions for overlapping foreground and background decisions."""
import asyncio
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio

from app.companion.state import update
from app.config import Settings
from app.llm.client import ChatResult
from app.services import build
from clients.sync.control import Control
from clients.sync.host import HostedChannels


@pytest_asyncio.fixture
async def ctx(tmp_path):
    c = build(Settings(_env_file=None, data_dir=tmp_path, allowed_users=[812345],
                       resource_game_mode=True, screen_watch_enabled=True,
                       companion_enabled=True, proactive_enabled=True, llm_chat_api_key="isolated"))
    c.clock.now = lambda: datetime(2026, 12, 1, 19, tzinfo=c.clock.tz)
    c._can_deliver = Mock(return_value=True)
    c._next_game_look = 0
    c.screen.look = AsyncMock(return_value={"seen": True, "description": "一座桥", "at": "fixture"})
    c.models.chat = AsyncMock(return_value=ChatResult(text='{"text":"桥上有只鸟。"}'))
    c.sender.send_text = AsyncMock(return_value=True)
    c.client.send_private_msg = AsyncMock(return_value=17)
    try:
        yield c
    finally:
        await c.llm_client.close()
        await c.memory.stop()


def move(c):
    update(c.memory, {"location": "音乐教室", "activity": "在整理乐谱"}, source="web", now=c.clock.now())


def attach(c, tmp_path):
    control = Control(tmp_path / "pair.sqlite")
    channels = HostedChannels.__new__(HostedChannels)
    channels.link = SimpleNamespace(control=control)
    channels.closed = False
    c.channels = channels
    return control


@pytest.mark.asyncio
async def test_game_waits_for_debounce(ctx, tmp_path):
    control = attach(ctx, tmp_path)
    control.enqueue("input", {"role": "user", "text": "等等"})
    for _ in range(2):
        await ctx._job_game_screen()
        ctx.screen.look.assert_not_awaited()
        assert ctx._next_game_look == 0
        control.claim()


@pytest.mark.asyncio
async def test_game_rejects_same_presence_after_move(ctx):
    async def look(**kwargs):
        assert not ctx._dialog_lock.locked()
        move(ctx)
        return {"seen": True, "description": "一座桥", "at": "fixture"}

    ctx.screen.look.side_effect = look
    await ctx._job_game_screen()
    ctx.screen.look.assert_awaited_once()
    ctx.models.chat.assert_not_awaited()
    ctx.sender.send_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_stale_pass_cannot_defer(ctx, monkeypatch):
    from app.companion.autonomy import check

    ctx.settings.resource_game_mode = False
    async def decide(*args, **kwargs):
        move(ctx)
        return {"action": "pass", "reason": "还在原来的教室"}
    monkeypatch.setattr("app.life.director.ask", decide)
    assert await check(ctx) == "时机已变更"
    assert ctx.memory.db.get_meta(f"autonomy:{ctx.memory.world_id}") in ("{}", "", None)


@pytest.mark.asyncio
async def test_ownership_and_foreground_changes_are_sticky(ctx, tmp_path):
    from app.companion.coordination import dispatch
    control = attach(ctx, tmp_path)
    owner = ctx.access.owner()

    def draft():
        return ctx.coordinator.plan("测试", ctx.memory, owner.key, ctx.memory.role_snapshot())

    previous = draft()
    control.force_pc_takeover()
    assert not previous.valid()
    with control.transaction() as db:
        db.execute("UPDATE control SET phase='transferring'")
    assert not draft().valid()
    control.force_pc_takeover()
    first, second = draft(), draft()
    async with dispatch(first) as ready:
        assert ready and first.valid()
        async with dispatch(second) as other:
            assert not other
        ctx.coordinator.foreground()
        assert not first.valid()
    assert not second.valid() and not ctx._dialog_lock.locked()
    assert draft().valid()


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["during_model", "during_typing", "reschedule", "pass", "success", "unknown"])
async def test_manual_contact_commit_boundary(ctx, when):
    import json

    from app.proactive.contact import run, schedule_manual, snapshot

    now = ctx.clock.now()
    owner = ctx.access.owner()
    stack = ctx.memory.for_world(owner.world_id)
    schedule_manual(stack, owner.key, now, now, 0)
    original = snapshot(stack, owner.key)
    stack.db.execute("INSERT INTO contact_followups(world_id,conversation_id,at,topic,operation_id,quote,created_at) VALUES(?,?,?,?,'test','fixture','now')",
                     (owner.world_id, owner.key, now.timestamp(), "书签"))
    async def generate(*args, **kwargs):
        assert not ctx._dialog_lock.locked()
        if when in {"during_model", "pass"}:
            move(ctx)
        return ChatResult(text=json.dumps({"text": "书签放在桌上了。", "emotion": "calm",
            "contact": {"send": when != "pass", "next_at": now.replace(hour=21).isoformat(), "reason": "练习后"}}))

    async def send(*args, preflight, **kwargs):
        assert ctx._dialog_lock.locked() and preflight()
        if when in {"during_typing", "reschedule"}:
            if when == "reschedule":
                schedule_manual(stack, owner.key, now, now.replace(hour=22), 0)
            else:
                move(ctx)
            assert not preflight()
            ctx.sender._delivery_status.set("cancelled")
            return False
        if when == "unknown":
            ctx.sender._delivery_status.set("unknown")
            return False
        return True

    ctx.models.chat.side_effect = generate
    ctx.sender.send_text.side_effect = send
    outcome = await run(ctx.proactive, stack, owner.key, send=True, source="manual")
    after = snapshot(stack, owner.key)
    assert not after["lease"] and not ctx._dialog_lock.locked(), outcome.blocked_reason
    if when in ("success", "unknown"):
        assert outcome.sent == (when == "success"), outcome.blocked_reason
        assert after["last_sent"] == now.timestamp() and after["next_at"] > now.timestamp(), outcome.blocked_reason
        assert not outcome.details.get("superseded")
    else:
        assert outcome.details.get("superseded") and not outcome.sent, outcome.blocked_reason
        if when == "reschedule":
            assert after["next_at"] == now.replace(hour=22).timestamp()
            assert after["last_sent"] == original["last_sent"]
        else:
            assert after == original
        assert stack.db.scalar("SELECT status FROM contact_followups") == "pending"
        assert ctx.sender.send_text.await_count == int(when in {"during_typing", "reschedule"})


def test_cadence_skips_missed_periods():
    from app.core.scheduler import JobSpec
    job = JobSpec("test", "test", AsyncMock(), fixed_rate=True)
    assert job.next_delay(60, 11) == 49
    assert job.next_delay(60, 131) == 49
    assert job.next_delay(60, 120) == 60
    job.fixed_rate = False
    assert job.next_delay(60, 11) == 60


@pytest.mark.asyncio
async def test_input_during_media_preparation_cancels_atomic_append(ctx, tmp_path):
    from contextvars import ContextVar

    from app.companion.coordination import dispatch
    from app.qq.client import OneBotNotConnected

    control = attach(ctx, tmp_path)
    channels = ctx.channels
    channels.ctx = ctx
    channels.reply_meta = ContextVar("metadata")
    channels.reply_meta.set({"scene": "remote"})
    channels.delivery_target = ContextVar("target", default="app")
    owner = ctx.access.owner()
    ticket = ctx.coordinator.plan("提醒", ctx.memory, owner.key, ctx.memory.role_snapshot())

    def media(_):
        control.enqueue("incoming", {"role": "user", "text": "等一下"})
        return {"voice": "fixture"}
    channels.app_media = media
    async with dispatch(ticket) as ready:
        assert ready
        with pytest.raises(OneBotNotConnected, match="未写入伴侣"):
            await channels.deliver("stale", owner.peer_id, [{"type": "record", "data": {}}])
    assert not ticket.valid()
    assert [row["body"]["role"] for row in control.feed()] == ["user"]


@pytest.mark.asyncio
async def test_simultaneous_background_drafts_cannot_both_deliver(ctx):
    from app.companion.coordination import dispatch

    owner = ctx.access.owner()
    stack = ctx.memory.for_world(owner.world_id)
    first, second = [ctx.coordinator.plan(name, stack, owner.key, stack.role_snapshot())
                     for name in ("主动联系", "游戏陪伴")]
    gate = asyncio.Event()
    async def lead():
        async with dispatch(first) as ready:
            assert ready
            gate.set()
            await asyncio.sleep(0)
            stack.record_message(owner.key, "assistant", "桥上有只鸟。", is_proactive=True)

    async def follow():
        await gate.wait()
        async with dispatch(second) as ready:
            assert not ready

    await asyncio.gather(lead(), follow())
    assert not second.valid()
    assert "桥上有只鸟" not in str(ctx.coordinator.status())


@pytest.mark.asyncio
async def test_status_reports_pending_but_never_message_text(ctx, tmp_path):
    from app.admin.proactive_api import status
    from app.proactive.contact import schedule_manual

    control = attach(ctx, tmp_path)
    owner = ctx.access.owner()
    ctx.contacts.update(owner.id, proactive_override=1)
    now = ctx.clock.now()
    schedule_manual(ctx.memory.for_world(owner.world_id), owner.key, now, now, 0)
    control.enqueue("input", {"role": "user", "text": "秘密内容"})
    result = await status(ctx, owner.key)
    assert result["contactWaiting"] == result["coordination"]["waiting"] == "伴侣消息正在合并或处理"
    assert "秘密内容" not in str(result["coordination"])
