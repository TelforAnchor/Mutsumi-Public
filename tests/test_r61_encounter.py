import json
import time as system_time
from datetime import datetime, time, timedelta
from types import SimpleNamespace as NS
from uuid import uuid4

import pytest

from app.companion.encounter import attention, movement, receive, visible
from app.config import Settings
from app.core.clock import Clock
from app.core.rest import Night
from app.llm.client import ChatResult
from app.llm.finalize import finalize_reply
from app.llm.output import CharacterReply
from app.services import build
from clients.sync.control import Control
from clients.sync.host import HostedChannels
from clients.sync.link import Link, check_event


def test_night_survives_restarts_and_does_not_roll_forever(db):
    clock = Clock("Asia/Shanghai", time(0), time(8))
    clock.night = Night(clock, db)
    bed = datetime(2026, 8, 17, tzinfo=clock.tz)
    clock.night.signal(bed - timedelta(minutes=2), "video")
    assert not clock.moment(bed + timedelta(minutes=15)).is_sleeping
    clock.night = Night(clock, db)
    for i in range(15, 76, 10):
        clock.night.signal(bed + timedelta(minutes=i), "talk")
    assert clock.moment(bed + timedelta(minutes=80)).is_sleeping
    clock.night.signal(bed + timedelta(hours=3), "wake")
    assert not clock.in_sleep_window(bed + timedelta(hours=3, minutes=4))
    assert clock.in_sleep_window(bed + timedelta(hours=3, minutes=14))
    assert not clock.in_sleep_window(bed + timedelta(hours=8))


def test_actor_retires_and_unseen_input_cannot_reopen(db):
    clock = Clock("Asia/Shanghai", time(23, 50), time(7))
    clock.night = Night(clock, db)
    now = datetime(2026, 8, 17, 23, 49, tzinfo=clock.tz)
    clock.night.signal(now, "talk")
    clock.night.signal(now + timedelta(minutes=2), "rest")
    clock.night.signal(now + timedelta(minutes=3), "talk")
    assert clock.in_sleep_window(now + timedelta(minutes=5))


def test_single_action_can_repeat():
    answer = finalize_reply(CharacterReply(action="点头"), ["（点头）"], limit=3)
    assert not answer.fallback and answer.bubbles == ["（点头）"]
    assert not answer.reply.spoken_bubbles()


def test_no_private_thought_on_wire():
    for event, scene in [("thought", "together"), ("action", "remote")]:
        body = dict(interaction=event, scene=scene, role="user", text="想法", at=123)
        with pytest.raises(ValueError):
            check_event(dict(id=str(uuid4()), body=body, state="queued"))


def test_immediate_interactions_stay_separate(tmp_path):
    control = Control(tmp_path/"queue")
    body = dict(role="user", scene="together", text="看一眼", at=int(system_time.time()))
    control.enqueue("one", {**body, "interaction":"observe"})
    control.enqueue("two", body)
    assert [x[0] for x in control.claim_batch(8)] == ["one"]
    assert not control.claim_batch(8)


@pytest.mark.asyncio
async def test_perspective_and_delayed_attention(db):
    now = datetime.now().astimezone()
    role = NS(now=now, scene=dict(scene="together", presence="together", revision=1, co_location="客厅"),
              availability="free", character=NS(activity="看书", location="客厅"))
    stack = NS(db=db, world_id="sample", role_snapshot=lambda: role)

    async def direct(messages):
        return ChatResult(text=json.dumps(dict(seen="揉眼睛", focus="你", hold=True)))

    ctx = NS(models=NS(chat_director=direct))
    outcome = await receive(ctx, stack, "test", "action", "揉眼睛，心里想着去看电影", "source")
    assert outcome.note and not outcome.seen
    assert attention(stack, role)["cue"] == "揉眼睛"
    assert "电影" not in db.get_meta("attention:sample")
    assert movement("我准备去找你") == ""
    assert movement("（走到她身边）") == "near"
    role.now += timedelta(minutes=11)
    assert not attention(stack, role)


@pytest.mark.asyncio
async def test_live_visit_sleep_and_action_pipeline(tmp_path):
    settings = Settings(_env_file=None, data_dir=tmp_path, allowed_users=[812345],
                        llm_chat_api_key="isolated", qq_channel_enabled=False, typing_indicator_enabled=False,
                        sleep_start="00:00", sleep_end="08:00", debounce_seconds=8)
    ctx = build(settings)
    link = Link(tmp_path/"client-pair", tmp_path, host="127.0.0.1", port=0)
    host = HostedChannels(ctx, link)
    ctx.channels = host
    owner = ctx.access.owner()
    stack = ctx.memory.for_world(owner.world_id)
    now = datetime(2026, 12, 20, 2, tzinfo=ctx.clock.tz)
    ctx.clock.now = lambda: now
    calls = []

    async def director(*args, **kwargs):
        calls.append("director")
        return ChatResult(text='{"seen":"把水递过去","hold":false,"focus":"你"}')

    async def actor(*args, **kwargs):
        calls.append("actor")
        assert "礼物" not in str(args[-1][-1])
        return ChatResult(text='{"action":"伸手接过来","reply_bubbles":[],"emotion":"calm"}')

    ctx.models.chat_director = director
    ctx.models.chat = actor

    async def send(kind, text="看看她"):
        body = dict(interaction=kind, role="user", scene="together", text=text, at=int(now.timestamp()))
        link.submit_input(str(uuid4()), body)
        await host.process_batch(link.control.claim_batch(8))

    try:
        await send("visit")
        assert visible(stack.role_snapshot(), owner.key)
        await send("observe")
        await send("action", "递过水")
        assert not calls and not stack.db.scalar("SELECT count(*) FROM sleeping_inputs")
        assert not stack.db.scalar("SELECT count(*) FROM messages")
        await send("away")
        assert not visible(stack.role_snapshot(), owner.key)
        await send("back")
        await send("wake", "叫醒她")
        assert not ctx.clock.moment().is_sleeping
        await send("action", "把水递过去，心里想着礼物")
        assert "director" in calls and "actor" in calls
        assert not stack.db.scalar("SELECT count(*) FROM messages WHERE content LIKE '%礼物%'")
        assert stack.db.scalar("SELECT count(*) FROM messages WHERE content LIKE '%伸手接过来%'")
        await send("leave")
        assert not visible(stack.role_snapshot(), owner.key)
    finally:
        link.close()
        await ctx.llm_client.close()
        await ctx.memory.stop()
