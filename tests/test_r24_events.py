import asyncio
from datetime import datetime
from types import SimpleNamespace

from test_coordination import ctx as coordination_context

from app.companion.events import EventCenter

ctx = coordination_context


async def test_due_reminder_interrupts_slow_game_and_rechecks(ctx):
    enter=asyncio.Event()
    release=asyncio.Event()
    async def observe(**kwargs):
        enter.set()
        await release.wait()
        return {"seen":True,"description":"old","at":"before"}
    ctx.screen.look.side_effect=observe
    job=asyncio.create_task(ctx._job_game_screen())
    await enter.wait()
    center=ctx.coordinator.events
    with center.open("准时提醒",1) as reminder:
        assert not reminder.interrupted
    release.set()
    assert "优先处理" in await job
    ctx.models.chat.assert_not_awaited()
    ctx.screen.look.side_effect=None
    ctx.screen.look.return_value={"seen":False,"reason":"new"}
    assert await ctx._job_game_screen()=="new"
    assert ctx.screen.look.await_count==2
    assert any(r["resumed"] for r in center.history)
    assert any(r["by"]==reminder.number for r in center.history)


async def test_foreground_interrupts_nested_decisions():
    center=EventCenter(SimpleNamespace(ctx=SimpleNamespace(clock=datetime),note=lambda *a:None))
    async def chat():
        with center.open("对话"):
            await asyncio.sleep(0)
    with center.open("自主活动") as parent, center.open("主动联系") as child:
        assert child.parent==parent.number
        await asyncio.create_task(chat())
        assert child.interrupted and parent.interrupted
    assert not center.active and not center.current()
    with center.open("自主活动") as resumed:
        assert resumed.resumed==parent.number


async def test_cancel_cleanup_and_delivery_receipt():
    center=EventCenter(SimpleNamespace(ctx=SimpleNamespace(clock=datetime),note=lambda *a:None))
    async def contact():
        with center.open("指定联系"):
            await asyncio.sleep(5)
    task=asyncio.create_task(contact())
    await asyncio.sleep(0)
    task.cancel()
    await asyncio.gather(task,return_exceptions=True)
    assert not center.active and center.history[0]["status"]=="已中止"
    with center.open("主动联系") as event:
        center.checkpoint("待核对")
        async def foreground():
            with center.open("对话"):
                pass
        await asyncio.create_task(foreground())
        assert not event.interrupted
    assert center.history[0]["status"]=="待核对"


async def test_scene_change_invalidates_only_old_snapshot(ctx):
    from test_coordination import move
    owner = ctx.access.owner()
    center = ctx.coordinator.events
    initial = ctx.memory.role_snapshot()
    center.observe(initial)
    with center.open("游戏陪伴") as event:
        ctx.coordinator.plan("游戏陪伴",ctx.memory,owner.key,initial)
        move(ctx)
        center.observe(ctx.memory.role_snapshot())
        assert event.interrupted=="现场变化"
    with center.open("游戏陪伴") as event:
        ticket=ctx.coordinator.plan("游戏陪伴",ctx.memory,owner.key,ctx.memory.role_snapshot())
        center.observe(ctx.memory.role_snapshot())
        assert ticket.valid() and not event.interrupted
