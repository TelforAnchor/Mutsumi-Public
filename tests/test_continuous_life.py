"""Isolated replay, never opens a live database, network connection or chat."""

from datetime import date, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
import test_contact_chain as contact
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.admin.api import get_context
from app.admin.life_templates_api import router
from app.companion import desk, rhythm
from app.life import journey, school, timeline
from app.life.templates import _day_conditions
from app.llm.director import parse_plan
from app.memory.habit_selection import finish

rig = contact.rig

T = datetime(2026, 12, 22, 14, tzinfo=ZoneInfo("Asia/Shanghai"))
START = T.replace(day=23, hour=18)
HOME = T.replace(day=27, hour=20)


def plan(stack):
    stack.settings.life_schedule_templates_enabled = True
    offer = "我想明天出门五天，带上你一起去，周日晚上八点到家"
    change = journey.Change(action="propose", revision=0, start=START, home=HOME, quote=offer)
    a = journey.apply(stack, change, T, source="msg:1", text=offer)
    assert a["state"] == "待商量"
    assert sorted(d["label"] for d in a["duties"].values()) == ["上课", "上课", "排练"]
    assert journey.apply(stack, change, T, source="msg:1", text=offer) == a
    message = "两天的课请假"
    b = journey.apply(
        stack,
        journey.Change(
            action="agree",
            revision=1,
            willing=True,
            quote=message,
            decisions={k: "请假" for k in a["duties"] if k.endswith("上课")},
        ),
        T,
        source="msg:2",
        text=message,
    )
    assert b["state"] == "待商量"
    message = "排练改线上，就这样吧"
    c = journey.apply(
        stack,
        journey.Change(
            action="agree",
            revision=2,
            willing=True,
            quote=message,
            decisions={k: "线上" for k in a["duties"] if k.endswith("排练")},
        ),
        T,
        source="msg:3",
        text=message,
    )
    assert c["state"] == "已约定"
    return c


def test_joint_travel_across_days_and_return(rig):
    stack = rig[0]
    plan(stack)

    def role(t):
        return timeline.settle(stack, t)[0]

    assert not role(START - timedelta(minutes=1)).phase.get("journey")
    assert role(START).scene["presence"] == "together"
    arrival = "我们到酒店了"
    journey.apply(
        stack,
        journey.Change(action="move", revision=3, place="酒店", quote=arrival),
        START + timedelta(hours=2),
        source="msg:4",
        text=arrival,
    )
    for t in [START.replace(hour=22), T.replace(day=24, hour=10)]:
        current = role(t)
        assert current.scene["presence"] == "together"
        assert current.character.location == "酒店" and "课" not in current.character.activity
    assert "线上排练" in role(T.replace(day=24, hour=16)).character.activity
    text = "我去楼下买东西，你在酒店等我"
    journey.apply(
        stack,
        journey.Change(action="move", revision=4, together=False, quote=text),
        T.replace(day=24, hour=18),
        text=text,
        source="msg:5",
    )
    separate = role(T.replace(day=25))
    assert separate.scene["presence"] == "remote" and separate.character.location == "酒店"
    assert not role(HOME).phase.get("journey")
    assert role(START + timedelta(hours=3)).character.location == "酒店"
    assert not stack.db.scalar("SELECT count(*) FROM life_events WHERE kind='journey' AND shareable=1")
    assert stack.db.scalar("SELECT count(*) FROM life_events WHERE kind='journey'") == 5


def test_only_user_travels_and_ambiguous_messages(rig):
    stack = rig[0]
    for raw in ("我明天自己出差", "假如我们去旅游", "他说我们去旅游", "我们不去旅游"):
        with pytest.raises(ValueError):
            journey.apply(
                stack,
                journey.Change(action="propose", revision=0, start=START, quote=raw),
                T,
                source="msg:1",
                text=raw,
            )
    assert not stack.db.get_meta(journey.KEY)
    assert not timeline.capture(stack, START).phase.get("journey")


def test_reschedule_stale_cancel_and_rough_return(rig):
    stack = rig[0]
    plan(stack)
    revised = journey.Change(action="propose", revision=3, start=T.replace(day=24, hour=18))
    changed = journey.apply(stack, revised, T, manual=True)
    assert list(changed["duties"]) == ["2026-12-25-上课"]
    assert changed["duties"]["2026-12-25-上课"]["decision"] == "请假"
    with pytest.raises(ValueError):
        journey.apply(stack, revised, T, manual=True)
    journey.apply(stack, journey.Change(action="cancel", revision=4), T, manual=True)
    assert not timeline.capture(stack, START).phase.get("journey")
    sat = T.replace(day=26)
    journey.apply(
        stack,
        journey.Change(action="agree", revision=5, start=sat, willing=True, returning=HOME),
        T,
        manual=True,
    )
    later = timeline.capture(stack, HOME + timedelta(days=1))
    assert later.character.location == "返程途中"
    journey.apply(stack, journey.Change(action="end", revision=6), HOME + timedelta(days=1), manual=True)
    assert not timeline.capture(stack, HOME + timedelta(days=1, minutes=1)).phase.get("journey")


def test_school_and_web_preview(rig):
    stack = rig[0]
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_context] = lambda: SimpleNamespace(
        memory=stack, clock=SimpleNamespace(now=lambda: T), settings=stack.settings
    )
    with TestClient(app) as client:
        calendar = client.get("/api/life/school?year=2027").json()["term"]
        assert calendar["winter"] == ["2027-01-23", "2027-02-20"]
        calendar["exceptions"]["2027-07-06"] = "考试"
        assert client.put("/api/life/school", json=calendar).is_success
        assert client.put("/api/life/school", json=calendar).status_code == 409
        exam = _day_conditions(stack.db, date(2027, 7, 6), stack.world_id)
        assert exam["school"] == "考试" and exam["date_type"] == "上学日"
        assert school.label(stack.db, date(2027, 7, 7)) == "暑假"
        body = dict(
            action="agree", revision=0, start="2027-07-07T08:00", home="2027-07-08T12:00", willing=True
        )
        result = client.post("/api/life/journey?preview=true", json=body)
        assert result.is_success and not result.json()["duties"]
        assert not stack.db.get_meta(journey.KEY)
        assert client.post("/api/life/journey", json=body).json()["state"] == "已约定"
        assert client.post("/api/life/journey", json=body).status_code == 409


def test_due_priority_and_trigger_edges(rig):
    stack = rig[0]
    base = dict(kind="thought", status="active", owner="me", device="", revision=1, repeat="", at="")
    rows = [dict(base, id=str(n), title=f"旧念头{n}") for n in range(100)]
    rows.append(dict(base, id="today", title="答辩", kind="todo", at=T.isoformat()))
    desk.save(stack, rows)
    assert desk.brief(stack, T, 1)[0]["title"] == "答辩"
    before = ["phase", 0, rhythm.signals(stack, T)]
    stack.db.execute(
        "INSERT INTO companion_tasks(world_id,operation_id,reason,at,status,created_at) VALUES(?,?,?,?,?,?)",
        (stack.world_id, "new", "答辩", T.timestamp(), "ready", T.timestamp()),
    )
    after = ["phase", 0, rhythm.signals(stack, T)]
    assert rhythm.changed(after, before)
    assert not rhythm.changed(after, after)
    assert not rhythm.changed(before, after)


def test_optional_habit_input_cannot_break_director(rig):
    import json

    core = dict(intent="聊天", confidence=0.8, stakes="low", thinking_level="short", scene={}, appraisal={})
    assert not parse_plan(json.dumps(dict(core, habit_ids=[True]))).habit_ids
    assert parse_plan(json.dumps(dict(core, habit_ids=[1, 2]))).habit_ids == [1, 2]
    assert finish(rig[0], [], [1], notes={}, read_only=True, now=T) == ""


def test_ptt_only_skips_typing_delay_on_ready_channel(tmp_path, monkeypatch):
    from clients.sync.control import Control

    control = Control(tmp_path / "control.db")
    monkeypatch.setattr("clients.sync.control.time", SimpleNamespace(time=lambda: 100))
    control.enqueue("voice", dict(source="companion_ptt", text="你看"))
    control.enqueue("text", dict(source="companion", text="这里"))
    control.freeze("phone")
    assert control.claim_batch(8, now=110, instant_ptt=True) is None
    control.cancel_pc_handoff()
    assert control.claim_batch(8, now=101) is None
    assert control.claim_batch(8, now=101, instant_ptt=True)[0][0] == "voice"
    assert control.claim_batch(8, now=101, instant_ptt=True) is None
    assert control.claim_batch(8, now=109, instant_ptt=True)[0][0] == "text"


def test_revise_inferred_arrival_when_delayed(rig):
    stack = rig[0]
    plan(stack)
    text = "晚点了，我们还在车上"
    when = HOME + timedelta(minutes=10)
    journey.apply(
        stack,
        journey.Change(action="move", revision=3, place="车上", quote=text),
        when,
        source="msg:new",
        text=text,
    )
    assert timeline.capture(stack, when).character.location == "车上"
    assert journey.view(stack.db, when)["state"] == "同行中"


def test_interest_shift_is_bounded_and_does_not_replace_school(rig):
    from app.life.adaptive import shift

    stack = rig[0]
    stack.settings.life_schedule_templates_enabled = True
    busy = T.replace(hour=9)
    with pytest.raises(ValueError):
        shift(stack, timeline.capture(stack, busy), busy, {"activity": "读书", "minutes": 20})
    now = T.replace(hour=21)
    role = timeline.capture(stack, now)
    with pytest.raises(ValueError):
        shift(stack, role, now, {"activity": "和他出门买东西", "minutes": 20})
    shift(stack, role, now, {"activity": "读书", "minutes": 20})
    current = timeline.capture(stack, now + timedelta(minutes=5))
    assert current.phase["event"] == "读书" and current.phase["end"] == "21:20"
    assert not timeline.capture(stack, now + timedelta(minutes=21)).phase.get("adjustment")


def test_calendar_changes_invalidate_only_changed_obligations(rig):
    stack = rig[0]
    plan(stack)
    calendar = school.term(stack.db, 2026)
    calendar.exceptions[date(2026, 12, 25)] = "考试"
    school.save(stack.db, calendar, T)
    revised = journey.view(stack.db, T)
    assert revised["state"] == "待商量"
    assert revised["duties"]["2026-12-25-考试"]["decision"] == "待定"
    assert revised["duties"]["2026-12-24-排练"]["decision"] == "线上"
    assert not timeline.capture(stack, START).phase.get("journey")


def test_routine_only_calendar_break(rig):
    stack = rig[0]
    stack.settings.life_schedule_templates_enabled = False
    current = timeline.capture(stack, T.replace(year=2027, month=7, day=6, hour=10))
    assert "上课" not in current.character.activity and "月之森" not in current.character.location
