"""Isolated shared activities, handoffs, and clock-driven decisions."""

import json
from datetime import timedelta
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from test_contact_chain import NOW, decision
from test_contact_chain import rig as _fixture


from app.admin.life_templates_api import SharedEdit, edit_shared
from app.companion import state
from app.life import appointments as a
from app.life import shared
from app.life.timeline import settle
from app.llm.client import ChatResult
from app.proactive.contact import initialize

setup = _fixture


def day(setup):
    stack, models, planner, sender = setup
    stack.settings.life_schedule_enabled = True
    stack.settings.life_appointments_enabled = True
    stack.settings.life_schedule_templates_enabled = True
    phases = [
        ("00:00", "15:00", "自由活动", "家中"),
        ("15:00", "15:30", "整理房间", "卧室"),
        ("15:30", "16:00", "通学", "通学路上"),
        ("16:00", "17:00", "上课", "月之森教室"),
        ("17:00", "22:00", "晚餐", "家中"),
    ]
    plan = dict(
        date=NOW.date().isoformat(),
        template_id="fixture",
        phases=[
            dict(start=start, end=end, event=event, location=location, phase_id=f"p{idx}")
            for idx, (start, end, event, location) in enumerate(phases)
        ],
    )
    stack.db.execute(
        "INSERT OR REPLACE INTO life_day_plans VALUES('default',?,'fixture',1,?,'','')",
        (plan["date"], json.dumps(plan)),
    )
    stack.clock.now = lambda: NOW
    owner = NS(key="private:1")
    access = NS(owner=lambda: owner, proactive_targets=lambda: [owner], proactive_quota=lambda _: 100)
    return NS(
        memory=stack,
        models=models,
        clock=stack.clock,
        settings=stack.settings,
        gateway=NS(busy=False),
        proactive=planner,
        _can_deliver=lambda: True,
        access=access,
    )


def book(ctx, start="14:00", end="15:30", group=30, **kw):
    now = ctx.clock.now()
    stack = ctx.memory
    day = now.date().isoformat()
    p = a.Proposal(
        op="book", day=day, slots=[a.Slot(start=start, end=end, activity="一起做饭", location="厨房")], **kw
    )
    return a.apply(
        stack,
        p,
        a.active(stack.db, now),
        {day: a.plan_revision(a._plan(stack, now))},
        now,
        [group - 1, group],
        "一起做饭",
    )


def message(ctx, role, text):
    now = ctx.clock.now()
    return ctx.memory.db.execute(
        "INSERT INTO messages(world_id,conversation_id,role,content,epoch,iso,meta_json)"
        " VALUES(?,?,?,?,?,?,?)",
        (
            ctx.memory.world_id,
            "private:1",
            role,
            text,
            now.timestamp(),
            now.isoformat(),
            '{"delivery_status":"confirmed"}',
        ),
    ).lastrowid


def move(ctx, minutes):
    current = NOW + timedelta(minutes=minutes)
    ctx.clock.now = lambda: current
    return current


async def test_expired_slot_resumes_and_silent_action_updates_without_rebooking(setup):
    ctx = day(setup)
    book(ctx, end="14:30")
    now = move(ctx, 40)
    s = ctx.memory
    assert not a.active(s.db, now)
    uid = message(ctx, "user", "先放着，晚上蒸")
    aid = message(ctx, "assistant", "嗯，我切姜。")
    prop = dict(
        op="book",
        day=now.date().isoformat(),
        replace="30",
        progress="食材处理好了",
        slots=[dict(start="17:00", end="18:30", activity="蒸鱼", location="厨房")],
    )
    ctx.models.chat_director = AsyncMock(return_value=ChatResult(text=json.dumps(prop)))
    await a.reconcile(s, ctx.models, "private:1", uid, aid)
    assert s.role_snapshot(now).character.activity == "自由活动"
    assert s.role_snapshot(move(ctx, 182)).character.activity == "蒸鱼"
    uid = message(ctx, "user", "（把盘子放进蒸锅）")
    ctx.models.chat_director.return_value = ChatResult(
        text=json.dumps(dict(op="progress", replace=str(aid), progress="已放入锅中"))
    )
    await a.reconcile(s, ctx.models, "private:1", uid, None)
    assert "放进蒸锅" in str(ctx.models.chat_director.call_args)
    assert shared.load(s)["30"]["progress"] == "食材处理好了；把盘子放进蒸锅"
    assert len(a.active(s.db, ctx.clock.now())) == 1


def test_timed_lock_continues_then_leaves_for_school(setup):
    ctx = day(setup)
    s = ctx.memory
    state.update(
        s,
        dict(
            web_override=dict(
                scene="together",
                locked=True,
                location="厨房",
                co_location="厨房",
                until=(NOW + timedelta(minutes=20)).isoformat(),
            )
        ),
        source="web",
        now=NOW,
    )
    for minutes in (1, 21, 61):
        role, _ = settle(s, move(ctx, minutes))
        assert role.scene["presence"] == "together"
    assert role.character.location == "卧室"
    assert "不同室" in role.scene["proximity"]
    assert role.public()["shared"]["duty"]["at"][11:16] == "15:30"
    role, _ = settle(s, move(ctx, 90))
    assert role.scene["presence"] == "remote"


async def test_once_when_waiting_and_leave_even_when_contact_disabled(setup):
    ctx = day(setup)
    book(ctx)
    s = ctx.memory
    initialize(s, "private:1", NOW, 0)
    s.db.execute("UPDATE contact_chain SET next_at=?", ((NOW + timedelta(hours=8)).timestamp(),))
    ctx.models.chat_director = AsyncMock(return_value=ChatResult(text='{"action":"ask","reason":"等着下锅"}'))
    ctx.models.script = [decision(True, "……现在方便吗？")]
    await shared.review(ctx, move(ctx, 16))
    assert setup[-1].sent == ["……现在方便吗？"]
    await shared.review(ctx, move(ctx, 47))
    assert len(setup[-1].sent) == 1
    ctx.settings.proactive_enabled = False
    await shared.review(ctx, move(ctx, 81))
    assert len(setup[-1].sent) == 1
    assert s.role_snapshot(move(ctx, 91)).character.activity == "通学"


async def test_input_during_draft_and_manual_edit(setup):
    ctx = day(setup)
    book(ctx)
    s = ctx.memory

    async def interrupt(*args):
        message(ctx, "user", "我已经到了")
        return ChatResult(text='{"action":"ask","reason":"等人"}')

    ctx.models.chat_director = interrupt
    assert "作废" in await shared.review(ctx, move(ctx, 16))
    assert not setup[-1].sent
    item = shared.load(s)["30"]
    await edit_shared("30", SharedEdit(action="quiet", rev=item["rev"]), ctx)
    assert shared.load(s)["30"]["quiet"]
    await edit_shared("30", SharedEdit(action="pause", rev=item["rev"] + 1), ctx)
    assert not a.active(s.db, ctx.clock.now())
    await edit_shared(
        "30",
        SharedEdit(
            action="resume",
            rev=item["rev"] + 2,
            start=NOW.strftime("%Y-%m-%dT17:00"),
            end=NOW.strftime("%Y-%m-%dT18:30"),
            place="厨房",
            activity="做饭",
        ),
        ctx,
    )
    assert s.role_snapshot(move(ctx, 185)).character.activity == "做饭"


def test_no_replacing_school_or_silently_leaving_home(setup):
    ctx = day(setup)
    with pytest.raises(ValueError, match="固定"):
        book(ctx, end="16:15")
    s = ctx.memory
    state.update(
        s,
        dict(
            scene="together",
            co_location="卧室",
            binding=dict(active=True, location="卧室", started_at=NOW.isoformat()),
        ),
        source="web",
        now=NOW,
    )
    role = s.role_snapshot(NOW)
    state.user_evidence(s, role, text="我去了厨房", conversation="private:1", source="input")
    assert s.role_snapshot(NOW).scene["presence"] == "together"
    assert "不同室" in s.role_snapshot(NOW).scene["proximity"]


async def test_silent_observed_step_and_leaving_notice(setup):
    ctx = day(setup)
    book(ctx, review_minutes=180)
    s = ctx.memory
    assert shared.load(s)["30"]["check"] < shared.load(s)["30"]["end"]
    ctx.models.chat_director = AsyncMock(
        return_value=ChatResult(text='{"op":"progress","replace":"30","progress":"错误补全"}')
    )
    await a.reconcile(s, ctx.models, "private:1", None, None, seen="把盘子推到桌边")
    assert shared.load(s)["30"]["progress"] == "把盘子推到桌边"
    ctx.models.chat_director.return_value = ChatResult(text='{"action":"notice","reason":"需要出门上学"}')
    ctx.models.script = [decision(True, "我先去学校了。")]
    await shared.review(ctx, move(ctx, 82))
    assert setup[-1].sent == ["我先去学校了。"]
    await shared.review(ctx, move(ctx, 84))
    assert len(setup[-1].sent) == 1
    assert s.role_snapshot(move(ctx, 91)).character.activity == "通学"
