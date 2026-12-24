import json
from datetime import datetime, timedelta
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

from app.config import Settings
from app.life import appointments as a
from app.life.templates import get_plan, plan_revision
from app.llm.client import ChatResult
from app.services import build
from clients.sync.host import HostedChannels
from clients.sync.link import Link


def setup_day(db, today, world="default"):
    rows = [
        ("rehearsal", "15:00", "17:00", "乐队排练", "排练室", False),
        ("return", "17:00", "17:30", "回公寓", "回家路上", False),
        ("evening", "17:30", "18:30", "晚饭", "家里", True),
        ("night", "18:30", "23:00", "看书", "家里", True),
    ]
    day = today.date().isoformat()
    plan = dict(date=day, template_id="fixture", seed=1, conditions={},
                phases=[dict(phase_id=k, start=s, end=e, event=t, location=p, label="", is_free=f)
                        for k, s, e, t, p, f in rows])
    db.execute("INSERT OR REPLACE INTO life_day_plans VALUES('default',?,'fixture',1,?,'','')",
               (day, json.dumps(plan)))
    settings = NS(life_schedule_enabled=True, life_schedule_templates_enabled=True,
                  life_appointments_enabled=True, timezone="Asia/Shanghai")
    return NS(db=db, settings=settings, world_id=world, clock=NS(now=lambda: today))


NOW = datetime(2026, 12, 12, 12, tzinfo=ZoneInfo("Asia/Shanghai"))


def book(now=NOW, **kwargs):
    return a.Proposal(op="book", day=now.date().isoformat(), slots=[
        a.Slot(start="17:30", end="18:00", activity="去书店", location="去书店的路上"),
        a.Slot(start="18:00", end="19:30", activity="等碰面和吃晚饭", location="书店附近"),
        a.Slot(start="19:30", end="21:30", activity="听演出", location="剧场", busy=True)
    ], **kwargs)


def change(s, proposal, aid, now=NOW, quote="好，一起去"):
    plan = a._plan(s, now)
    return a.apply(s, proposal, a.active(s.db, now), {plan["date"]: plan_revision(plan)},
                   now, [aid-1, aid], quote)


def test_replaces_return_and_spans_slots_without_touching_rehearsal(db):
    s = setup_day(db, NOW)
    change(s, book(), 2)
    change(s, book(), 2)
    slots = get_plan(db, s.world_id, NOW.date())["phases"]
    assert [r["start"] for r in slots] == ["15:00", "17:00", "18:00", "19:30", "21:30"]
    assert [r["event"] for r in slots] == ["乐队排练", "去书店", "等碰面和吃晚饭", "听演出", "看书"]
    assert len(a.active(db, NOW)) == 3
    same = book(replace="2")
    same.slots[0].start = "17:00"
    assert change(s, same, 3) == "约定没有变化"
    assert db.scalar("SELECT COUNT(*) FROM life_adjustments") == 3
    newer = book(replace="2")
    newer.slots[1].location = "餐厅"
    change(s, newer, 4)
    assert a.groups(a.active(db, NOW))[1]["location"] == "餐厅"
    change(s, a.Proposal(op="cancel", replace="4"), 6, NOW.replace(hour=18, minute=15), "取消今晚的约定")
    assert not a.active(db, NOW.replace(hour=19))
    slots = get_plan(db, s.world_id, NOW.date())["phases"]
    assert slots[1]["event"] == "去书店" and slots[2]["end"] == "18:15"
    assert slots[-1]["event"] == "看书"


def test_conflict_rolls_back_entire_replacement(db):
    s = setup_day(db, NOW)
    change(s, book(), 2)
    old = a.active(db, NOW)
    proposal = book(replace="2")
    proposal.slots[0].start = "16:50"
    with pytest.raises(ValueError, match="固定"):
        change(s, proposal, 4)
    assert a.active(db, NOW) == old
    with pytest.raises(ValueError, match="取消依据"):
        change(s, a.Proposal(op="cancel", replace="2"), 6)
    assert a.active(db, NOW) == old


@pytest.mark.parametrize("question,response,delivery", [
    ("今晚一起去书店吗？", "不行，没空。", "confirmed"),
    ("今晚一起去书店吗？", "好呀", "unknown"),
    ("假如今晚一起去书店呢？", "好", "confirmed"),
    ("今天过得怎么样？", "还好。", "confirmed"),
])
async def test_no_booking_without_confirmation(db, question, response, delivery):
    s = setup_day(db, NOW)
    ids = []
    for who, text in [("user", question), ("assistant", response)]:
        ids.append(db.execute("INSERT INTO messages(world_id,conversation_id,role,content,epoch,iso,meta_json) "
                              "VALUES ('default','one',?,?,?,?,?)",
                              (who, text, NOW.timestamp(), NOW.isoformat(), json.dumps({"delivery_status":delivery}))).lastrowid)
    models = NS(chat_director=AsyncMock())
    await a.reconcile(s, models, "one", *ids)
    models.chat_director.assert_not_awaited()
    assert not a.active(db, NOW)


async def test_delivered_reply_schedules_on_host(tmp_path):
    settings = Settings(_env_file=None, data_dir=tmp_path, allowed_users=[812345],
                        llm_chat_api_key="isolated", qq_channel_enabled=False, typing_indicator_enabled=False,
                        sleep_start="00:00", sleep_end="08:00", debounce_seconds=0,
                        life_schedule_templates_enabled=True, life_schedule_enabled=True)
    ctx = build(settings)
    link = Link(tmp_path/"client-pair", tmp_path, host="127.0.0.1", port=0)
    host = HostedChannels(ctx, link)
    ctx.channels = host
    owner = ctx.access.owner()
    stack = ctx.memory.for_world(owner.world_id)
    now = datetime.now(ctx.clock.tz).replace(hour=12, minute=0)
    ctx.clock.now = lambda: now
    setup_day(stack.db, now, stack.world_id)

    async def director(messages, **kwargs):
        if "已送达的对话" in messages[0]["content"]:
            return ChatResult(text=book(now).model_dump_json())
        return ChatResult(text='{"intent":"商量安排","confidence":0.9}')

    async def actor(*args, **kwargs):
        return ChatResult(text='{"reply_bubbles":["好。排练后就过去。"],"emotion":"calm"}')

    ctx.models.chat_director = director
    ctx.models.chat = actor
    try:
        body = dict(role="user", scene="remote", text="晚上一起去书店吃饭再看演出，好吗？", at=int(now.timestamp()))
        link.submit_input(str(uuid4()), body)
        await host.process_batch(link.control.claim_batch())
        await ctx.pipeline.drain(timeout=8)
        assert len(a.active(stack.db, now)) == 3
        assert stack.role_snapshot(now+timedelta(hours=5, minutes=5)).character.activity == "去书店"
    finally:
        link.close()
        await ctx.llm_client.close()
        await ctx.memory.stop()


def test_appointment_for_tomorrow_then_cancel_in_web(db):
    s = setup_day(db, NOW)
    tomorrow = NOW + timedelta(days=1)
    setup_day(db, tomorrow)
    plan = a._plan(s, tomorrow)
    before = a._plan(s, NOW)
    a.apply(s, book(tomorrow), [], {plan["date"]: plan_revision(plan)}, NOW, [8, 9], "明晚看演出")
    assert a._plan(s, NOW) == before
    assert len(a.active(db, NOW)) == 3
    with db.write():
        a.retire(db, a.active(db, NOW), "9", NOW)
    assert not a.active(db, NOW)
    assert a._plan(s, tomorrow) == plan


def test_stale_edits_and_switch(db):
    s = setup_day(db, NOW)
    a.active(db, NOW)
    with pytest.raises(ValueError, match="日程版本"):
        a.apply(s, book(), [], {book().day:"stale"}, NOW, [9, 10], "晚上一起去")
    s.settings.life_appointments_enabled = False
    with pytest.raises(ValueError, match="变化"):
        change(s, book(), 2)
    assert not a.active(db, NOW)


async def test_early_finish_replaces_remaining_time_only(db):
    s = setup_day(db, NOW)
    change(s, book(), 100)
    now = NOW.replace(hour=20, minute=10)
    s.clock = NS(now=lambda: now)
    ids = []
    for who, text in [("user", "演出结束啦，先回家"), ("assistant", "嗯，走吧。")]:
        ids.append(db.execute("INSERT INTO messages(world_id,conversation_id,role,content,epoch,iso,meta_json) "
                              "VALUES ('default','one',?,?,?,?,?)",
                              (who, text, now.timestamp(), now.isoformat(), '{"delivery_status":"confirmed"}')).lastrowid)
    result = a.Proposal(op="book", replace="100", day=now.date().isoformat(), slots=[
        a.Slot(start="20:00", end="20:40", activity="回家", location="回家路上"),
        a.Slot(start="21:30", end="23:00", activity="看书", location="家里"),
    ])
    models = NS(chat_director=AsyncMock(return_value=ChatResult(text=result.model_dump_json())))
    await a.reconcile(s, models, "one", *ids)
    items = a.groups(a.active(db, now))
    assert len(items) == 1 and items[0]["start"].endswith("20:10")
    assert items[0]["activity"] == "回家"
