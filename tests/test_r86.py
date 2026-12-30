"""Shared school knowledge and current activity. All deliveries are simulated."""
import json
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
import test_phase2_state_chain as chain
from test_r38_dual_pass_and_timeline import setup_models, manifest

from app.admin.life_templates_api import read_term
from app.companion.runtime import execute
from app.life import school, interests


rig = chain.rig
NOW = chain.at(7, 20, 10)
DAY = date(2027, 1, 28)


def special(db, notice=NOW.date()):
    calendar = school.Term(year=2027, winter=(date(2027, 1, 24), date(2027, 2, 23)),
                           announced={"winter": notice}, exceptions={DAY: "返校"})
    return school.save(db, calendar, NOW)


def test_cross_year_and_no_fake_notice(db):
    calendar = school.term(db, 2027)
    assert calendar.winter == (date(2027, 1, 22), date(2027, 2, 21))
    assert school.label(db, calendar.winter[0]) == school.label(db, calendar.winter[1]) == "寒假"
    for q in ("你们什么时候放假？", "寒假呢？", "这个学期结束还有多久"):
        info = school.for_turn(db, NOW.date(), q)
        assert "2027-01-22" in info and "估算" in info and "通知" not in info
    assert "2027-07-01" in school.for_turn(db, NOW.date(), "暑假几号？")
    assert not school.for_turn(db, NOW.date(), "我公司什么时候放假")
    assert not school.for_turn(db, NOW.date(), "我回来了", "你什么时候放假")
    assert "2027-01-22" in school.for_turn(db, NOW.date(), "具体几号？", "你什么时候放寒假")
    assert "未定" in school.knowledge(db, date(2100, 1, 1), focus="寒假")


async def test_release_and_exact_exceptions_are_read_only(rig):
    db = rig.stack.db
    calendar = special(db, NOW.date()+timedelta(days=1))
    assert school.term(db, 2027) == calendar
    before = db.scalar("SELECT total_changes()")
    assert "2027-01-24" not in school.knowledge(db, NOW.date(), year=2027)
    assert "2027-01-22" in school.knowledge(db, NOW.date(), year=2027)
    assert "2027-01-24" in school.knowledge(db, NOW.date()+timedelta(days=1), year=2027)
    assert "返校" in school.for_turn(db, NOW.date(), "那1月28号呢？", "寒假几号？")
    assert "返校" in school.for_turn(db, NOW.date(), "那一月二十八号呢？", "寒假几号？")
    assert "返校" in school.for_turn(db, NOW.date(), "一月二十八号你有课吗？")
    assert "日期无效" in school.for_turn(db, NOW.date(), "寒假2月30号呢")
    assert school.label(db, DAY) == "返校"
    for args, want in [({"calendar": "寒假"}, "估算"), ({"day": DAY.isoformat()}, "返校"),
                       ({"day":"2027-04-05"},"不能据此")]:
        data = await execute("current_life", args, stack=rig.stack, conversation="test",
                             source="test", source_text="校历", now=NOW, read_only=True)
        assert set(data) == {"school"} and want in data["school"]
    assert before == db.scalar("SELECT total_changes()")


def test_clear_term_and_old_saved_dates(db):
    db.set_meta("school:2027", json.dumps(dict(year=2027, revision=3, winter=["2027-01-21","2027-02-15"])))
    assert "2027-01-21" in school.knowledge(db, NOW.date(), focus="寒假")
    with pytest.raises(ValidationError):
        school.Term(year=2027, announced={"winter":NOW.date()})
    with pytest.raises(ValidationError):
        school.Term(year=2027, winter=(DAY, DAY), announced={"winter":DAY+timedelta(days=1)})


async def test_calendar_available_to_web_director_and_actor(rig):
    rig.time.now = NOW
    setup_models(rig)
    special(rig.stack.db)
    ctx = SimpleNamespace(clock=rig.clock, settings=rig.settings, memory=rig.stack)
    preview = await read_term(ctx, year=2027)
    assert "2027-01-24" in preview["knowledge"] and "返校" in preview["knowledge"]
    await chain.say(rig, "什么时候放寒假？")
    manifest(rig)
    payload = json.loads(rig.models.chat_director.await_args.args[0][-1]["content"])
    info = payload["working_card"]["school"]
    assert "2027-01-24" in info and "已于" in info and "返校" in info
    assert info in str(rig.models.chat.await_args)


@pytest.mark.parametrize("activity,pause,expected", [
    ("整理旧照片", False, True), ("休息",False,False), ("整理旧照片",True,False)])
async def test_no_invitation_needed_and_no_leak_of_future_steps(rig, activity, pause, expected):
    rig.time.now = NOW
    setup_models(rig)
    stack = rig.stack
    plan = dict(date=NOW.date().isoformat(), template_id="school_free",
                phases=[chain.phase("evening","17:30","24:00",activity,location="家中",is_free=True)])
    stack.db.execute("UPDATE life_day_plans SET plan_json=? WHERE date=?", (json.dumps(plan),plan["date"]))
    assert interests.apply(stack, NOW, dict(op="start",title="整理旧照片",next="挑出秋天的一页"),manual=True)
    if pause:
        assert interests.apply(stack,NOW,dict(op="pause",revision=interests.snapshot(stack)[0]["revision"]),manual=True)
    await chain.say(rig, "我回来了")
    manifest(rig)
    payload = json.loads(rig.models.chat_director.await_args.args[0][-1]["content"])
    assert ("ongoing_interest" in payload["working_card"]) == expected
    assert ("挑出秋天的一页" in str(rig.models.chat.await_args)) == expected
    assert "school" not in payload["working_card"]
