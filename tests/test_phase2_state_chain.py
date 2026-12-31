"""从日程、入站证据和角色输出到空间动态的状态链回归。"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest

from app.companion import state
from app.companion.moments import MomentsService
from app.companion.runtime import execute
from app.config import Settings
from app.core.clock import Clock
from app.core.ratelimit import Cooldown
from app.life.runtime import LifeRuntime
from app.life.templates import get_plan, template_slot
from app.life.timeline import settle
from app.llm.client import ChatResult
from app.llm.output import StateUpdate, parse_reply
from app.llm.pipeline import DialogPipeline
from app.memory.stack import build
from app.persona.loader import PersonaLoader
from app.proactive.planner import ProactivePlanner
from app.qq.models import IncomingMessage


def at(day: int, hour: int, minute: int) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=ZoneInfo("Asia/Shanghai"))


def phase(identifier, start, end, event, **extras):
    return {"phase_id": identifier, "start": start, "end": end, "event": event, **extras}


@pytest.fixture
def rig(db, tmp_path):
    settings = Settings(_env_file=None, data_dir=tmp_path, life_schedule_templates_enabled=True,
                        moments_auto_image=False, moments_daily_max=3)
    clock = Clock(settings.timezone, settings.sleep_start, settings.sleep_end)
    time = SimpleNamespace(now=at(7, 23, 57))
    clock.now = lambda: time.now
    models = SimpleNamespace(settings=settings, supports_tool_calls=False, is_available=lambda name: name == "chat",
                             chat=AsyncMock())
    stack = build(settings=settings, clock=clock, models=models, db=db)
    sender = SimpleNamespace(send_bubbles=AsyncMock(return_value=True), send_text=AsyncMock(return_value=True))
    pipeline = DialogPipeline(
        settings=settings, clock=clock, persona=PersonaLoader(Path("app/persona")), models=models,
        sender=sender, memory=stack,
    )
    for day, phases in (
        (7, [phase("evening", "17:30", "24:00", "休息", location="家中")]),
        (8, [phase("sleep", "00:00", "08:30", "睡眠中", location="家中", is_free=False),
             phase("commute", "08:30", "09:00", "赶路"),
             phase("first", "09:00", "10:00", "数学", label="第一节"),
             phase("late_morning", "10:00", "12:00", "古文", label="第二、三节"),
             phase("lunch", "12:00", "13:00", "午休", location="月之森")]),
    ):
        day_text = at(day, 0, 0).date().isoformat()
        plan = {"date": day_text, "template_id": "school_free", "phases": phases}
        db.execute("INSERT INTO life_day_plans(world_id,date,template_id,seed,plan_json,created_at,updated_at)"
                   " VALUES('default',?,'school_free','fixture',?,'','')",
                   (day_text, json.dumps(plan, ensure_ascii=False)))
    return SimpleNamespace(stack=stack, clock=clock, time=time, settings=settings,
                           models=models, sender=sender, pipeline=pipeline)


def store_legacy_scene(rig):
    stack, now = rig.stack, rig.time.now
    state.update(stack, {"scene": "together", "location": "客厅", "scene_confirmed_at": now.isoformat(),
                         "scene_phase": stack.role_snapshot().key, "objects": ["桌边毯子", "水杯", "手机", "书包"],
                         "ongoing_action": "靠在客厅桌边"}, source="legacy_scene", now=now)
    message_id = stack.store.add_message("private:100", "assistant", "毯子在这里。", meta={"scene": "together"})
    stack.db.execute("UPDATE messages SET iso=?,epoch=? WHERE id=?", (now.isoformat(), now.timestamp(), message_id))


async def say(rig, text, *, message_id=1, scene="remote", state_update=None):
    rig.models.chat.return_value = ChatResult(text=json.dumps(
        {"reply_bubbles": ["听到了。"], "emotion": "calm", "state_update": state_update}, ensure_ascii=False,
    ))
    message = IncomingMessage(message_id, 100, 200, "private", text, [], [], "用户",
                              int(rig.time.now.timestamp()), companion_meta={"scene": scene})
    await rig.pipeline.handle(message)


@pytest.mark.parametrize("tick_first", [True, False])
async def test_overnight_departure_settles_before_dialog(rig, tick_first):
    store_legacy_scene(rig)
    assert settle(rig.stack, rig.time.now)[0].scene["presence"] == "together"
    if tick_first:
        rig.time.now = at(8, 8, 30)
        runtime = LifeRuntime(settings=rig.settings, memory=rig.stack, data_dir=rig.settings.data_dir)
        report = runtime.tick(now=rig.time.now)
        assert report.location == "通学路上" and not report.is_free
        assert state.snapshot(rig.stack)["presence"] == "remote"
    rig.time.now = at(8, 9, 28)
    await say(rig, "睡醒啦", scene="together")
    role = rig.stack.role_snapshot()
    assert (role.character.location, role.availability, role.scene["presence"]) == ("月之森教室", "busy", "remote")
    stored = state.snapshot(rig.stack)
    assert stored["co_location"] == "" and stored["ongoing_action"] == ""
    assert stored["objects"] == ["手机", "书包"]
    assert stored["binding"]["started_at"] == at(7, 23, 57).isoformat()
    assert stored["binding"]["ended_at"] == at(8, 8, 30).isoformat()
    assert not stored["binding"]["active"]
    assert any(item["before"].get("objects") == ["桌边毯子", "水杯", "手机", "书包"] for item in stored["history"])
    prompt = rig.models.chat.call_args.args[1][0]["content"]
    assert "月之森教室" in prompt and "本轮隔屏交流" in prompt and "靠在客厅桌边" not in prompt
    assert rig.sender.send_bubbles.await_count == 1
    rows = rig.stack.db.query("SELECT json_extract(meta_json,'$.scene') AS scene FROM messages ORDER BY id")
    assert [row["scene"] for row in rows] == ["together", "remote", "remote"]
    revision = stored["revision"]
    settle(rig.stack, rig.time.now)
    assert state.snapshot(rig.stack)["revision"] == revision


def test_second_and_third_period_and_unknown_locations(rig):
    now = at(8, 10, 25)
    role, _ = settle(rig.stack, now)
    assert "课" not in role.phase["label"] + role.phase["event"]
    assert role.character.location == role.phase["location"] == "月之森教室"
    assert role.availability == "busy"
    raw = rig.stack.db.scalar("SELECT plan_json FROM life_day_plans WHERE date='2026-12-08'")
    assert "location" not in json.loads(raw)["phases"][3]
    assert get_plan(rig.stack.db, "default", now.date())["phases"][3]["location"] == "月之森教室"
    assert template_slot({"label": "第二、三节", "event": "古文"}).location == "月之森教室"
    assert template_slot({"label": "合奏排练"}).location == "练音室"
    assert template_slot({"label": "自选活动"}).location == ""
    assert template_slot({"label": "上课", "location": "舞蹈教室"}).location == "舞蹈教室"


def test_state_update_parses_only_expected_fields_and_types():
    reply = parse_reply('{"reply_bubbles":["嗯。"],"state_update":{"location":" 月之森教室 ","activity":"抄板书",'
                        '"availability":"busy","presence":"remote","co_location":"","presence_reason":"在学校",'
                        '"user_location":"家中"}}')
    assert reply.state_update == StateUpdate("月之森教室", "抄板书", "busy", "remote", "", "在学校")
    assert reply.outgoing() == "嗯。"
    assert parse_reply('{"text":"嗯。","state_update":[]}').state_update is None
    assert parse_reply('{"state_update":{"presence":{},"availability":"idle","location":false}}').state_update is None
    assert parse_reply('{"state_update":{"presence":"uncertain","activity":"写作业"}}').state_update == StateUpdate(activity="写作业")


async def test_proposals_cannot_move_role_or_user_and_valid_refinement_reaches_other_readers(rig):
    rig.time.now = at(8, 9, 28)
    await say(rig, "今晚给你做罗宋汤，明天我来。", scene="together", state_update={
        "location": "客厅", "activity": "一起喝汤", "availability": "free", "presence": "together", "co_location": "家中",
    })
    role = rig.stack.role_snapshot()
    assert (role.character.location, role.availability, role.scene["presence"]) == ("月之森教室", "busy", "remote")
    assert "user_position" not in state.snapshot(rig.stack)
    assert rig.stack.db.get_meta(state.ROLE_UPDATE_KEY) is None
    await say(rig, "我再盯盘一会儿就去洗漱。", message_id=2, state_update={
        "location": "教室", "activity": "抄老师刚写的板书", "availability": "free", "presence": "remote",
    })
    role = rig.stack.role_snapshot()
    assert (role.character.location, role.character.activity, role.availability) == ("月之森教室", "抄老师刚写的板书", "busy")
    assert "抄老师刚写的板书" in rig.stack.life_block()
    assert rig.stack.for_world("other_world").role_snapshot().character.activity == "抄老师刚写的板书"
    rig.time.now = at(8, 12, 0)
    await say(rig, "中午记得吃点东西。", message_id=3, state_update={
        "location": "食堂", "activity": "在食堂吃午饭", "availability": "break", "presence": "remote",
    })
    assert rig.stack.role_snapshot().public()["location"] == "月之森食堂"
    assert rig.stack.role_snapshot().availability == "break"


async def test_arrival_and_departure_require_current_user_evidence(rig):
    for i, text in enumerate(("明天我来", "我到你家，给你做汤", "今晚给你做罗宋汤", "我过来了，会怎么样？")):
        await say(rig, text, message_id=i + 1, scene="together")
    assert "user_position" not in state.snapshot(rig.stack)
    await say(rig, "我到你家门口了。", message_id=5)
    saved = state.snapshot(rig.stack)
    assert saved["co_location"] == saved["user_position"]["location"] == "家门口"
    assert saved["binding"]["source"] == "inbox:5"
    with pytest.raises(ValueError):
        await execute("remember_scene", {"mode": "together", "expected_revision": saved["revision"],
                      "location": "客厅", "quote": "我过来了"}, stack=rig.stack, conversation="private:100",
                      source="tool", source_text="我到你家门口了。", scene_evidence="我过来了，但这是在想象", now=rig.time.now)
    await say(rig, "我先走了。", message_id=6)
    current = rig.stack.role_snapshot()
    assert current.scene["presence"] == "remote" and current.scene["co_location"] == ""
    assert current.scene["binding"]["end_reason"] == "user_departure"


def test_stale_proposal_cannot_cross_a_phase_boundary(rig):
    rig.time.now = at(8, 8, 59)
    role, _ = settle(rig.stack, rig.time.now)
    rig.time.now = at(8, 9, 0)
    assert not state.commit_reply(rig.stack, role, StateUpdate(activity="坐在公交上"), rig.time.now,
                                  conversation="private:100")
    assert rig.stack.role_snapshot().character.location == "月之森教室"


def test_mutual_goodnight_closes_at_midnight_even_without_changing_building(rig):
    store_legacy_scene(rig)
    role, _ = settle(rig.stack, rig.time.now)
    assert state.commit_reply(rig.stack, role, None, rig.time.now, conversation="private:100",
                              user_text="晚安。", reply_text="嗯，晚安。")
    next_role, _ = settle(rig.stack, at(8, 0, 0))
    assert next_role.availability == "sleeping"
    assert next_role.scene["presence"] == "remote"
    assert next_role.scene["binding"]["end_reason"] == "overnight_farewell"


def test_binding_has_no_fixed_twelve_hour_timeout_if_the_room_stays_the_same(rig):
    store_legacy_scene(rig)
    plan = {"date": "2026-12-08", "template_id": "fixture",
            "phases": [phase("day_at_home", "00:00", "24:00", "休息", location="客厅")]}
    rig.stack.db.execute("UPDATE life_day_plans SET plan_json=? WHERE date='2026-12-08'", (json.dumps(plan),))
    next_role, _ = settle(rig.stack, at(8, 14, 0))
    assert next_role.scene["presence"] == "together"
    assert next_role.scene["co_location"] == "客厅"
    assert next_role.scene["objects"] == ["桌边毯子", "水杯", "手机", "书包"]


async def test_proactive_pass_can_consume_local_state_through_the_same_guard(rig):
    store_legacy_scene(rig)
    rig.time.now = at(8, 9, 28)
    planner = ProactivePlanner(
        settings=rig.settings, clock=rig.clock, memory=rig.stack, sender=rig.sender, cooldown=Cooldown(),
        persona=PersonaLoader(Path("app/persona")),
    )
    rig.models.chat.return_value = ChatResult(text=json.dumps({
        "text": "", "emotion": "silent",
        "contact": {"send": False, "next_at": at(8, 12, 5).isoformat(), "reason": "午休再看看"},
        "state_update": {"location": "教室", "activity": "整理课堂笔记", "availability": "busy", "presence": "remote"},
    }))
    outcome = await planner.run_once(conversation_id="private:100", last_user_at=None, send=True)
    assert not outcome.sent and not rig.sender.send_text.await_count
    prompt = rig.models.chat.call_args.args[1][0]["content"]
    snapshot, _ = json.JSONDecoder().raw_decode(prompt.split("【已确认的此刻状态】", 1)[1])
    assert snapshot["location"] == "月之森教室" and snapshot["presence"] == "remote"
    role = rig.stack.role_snapshot()
    assert role.scene["presence"] == "remote" and role.character.activity == "整理课堂笔记"


@pytest.mark.parametrize(("decision", "expected"), [
    ({"show_location": True, "location": "家中"}, "月之森教室"),
    ({"show_location": True}, "月之森教室"),
    ({"show_location": False, "location": "家中"}, ""),
    ({"location": "家中"}, ""),
])
async def test_moments_projects_only_confirmed_location(rig, decision, expected):
    rig.time.now = at(8, 9, 28)
    rig.models.is_available = lambda name: name == "summarize"
    rig.models.chat.return_value = ChatResult(text=json.dumps({"text": "留个记号。", **decision}))
    service = MomentsService(SimpleNamespace(memory=rig.stack, settings=rig.settings, clock=rig.clock, models=rig.models))
    result = await service.maybe_post_moment(rig.time.now, force=True, kind="life")
    assert result["ok"] and result["post"]["location"] == expected
    instruction, facts = rig.models.chat.call_args_list[0].args[1]
    assert '"show_location"' in instruction["content"] and '"location"' not in instruction["content"]
    assert json.loads(facts["content"])["current_scene"]["location"] == "月之森教室"


async def test_moment_material_and_picture_keep_their_place_when_publication_crosses_boundary(rig):
    rig.time.now = at(8, 8, 59)
    rig.settings.moments_auto_image = True
    event_time = at(7, 23, 57).isoformat()
    event_id = rig.stack.db.execute(
        "INSERT INTO life_events(at,kind,note,created_at,details_json) VALUES(?, 'practice_finished', ?, ?, ?)",
        (event_time, "昨天收琴时擦了琴弦", event_time, json.dumps({"world_id": "default", "location": "练音室"})),
    ).lastrowid
    rig.models.is_available = lambda name: name == "summarize"
    rig.models.chat.return_value = ChatResult(text=json.dumps(
        {"text": "昨天擦了琴弦。", "event_id": event_id, "show_location": True, "wants_image": True},
    ))

    async def generate(*args, **kwargs):
        assert kwargs["scene_context"] == f"练音室（发生时间 {event_time}）"
        rig.time.now = at(8, 9, 1)
        return {"ok": False}

    image_gen = SimpleNamespace(usage_today=lambda _: {"canAutoGenerate": True}, generate=AsyncMock(side_effect=generate))
    service = MomentsService(SimpleNamespace(memory=rig.stack, settings=rig.settings, clock=rig.clock, models=rig.models,
                                              image_gen=image_gen))
    result = await service.maybe_post_moment(at(8, 8, 59), force=True, kind="life")
    assert result["pending"] and not service.list_posts()
    rig.time.now = at(8, 12, 15)
    result = await service.maybe_post_moment(rig.time.now)
    assert result["post"]["location"] == "练音室"
    assert result["post"]["created_at"] == rig.time.now.timestamp()
    image_gen.generate.assert_awaited_once()
    receipt = json.loads(rig.stack.db.scalar("SELECT details_json FROM life_events WHERE kind='moment_posted'"))
    assert receipt["occurrence"] == {"at": event_time, "event_id": event_id, "location": "练音室"}
