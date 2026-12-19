import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.config import Settings
from app.core.clock import Clock
from app.life.receipts import record
from app.life.runtime import LifeRuntime
from app.life.timeline import decision
from app.memory.stack import build


def character(db, now):
    settings = Settings(_env_file=None, data_dir=db.path.parent, life_schedule_templates_enabled=True,
                        companion_enabled=True)
    clock = Clock(settings.timezone, settings.sleep_start, settings.sleep_end)
    clock.now = lambda: now
    return build(settings=settings, clock=clock, models=None, db=db)


def test_one_timeline_for_tick_reply_and_event_receipts(db):
    start = datetime(2026, 11, 18, 12, tzinfo=ZoneInfo("Asia/Shanghai"))
    role = character(db, start)
    base = {"date": "2026-11-18", "template_id": "fixture", "phases": [
        {"phase_id": "lunch", "start": "12:00", "end": "13:00", "event": "看书",
         "is_free": True, "result_text": "读完整本", "mood_label": "欣喜"},
        {"phase_id": "class", "start": "13:00", "end": "14:00", "event": "课堂", "is_free": False}]}
    db.execute("INSERT INTO life_day_plans(world_id,date,template_id,seed,plan_json,created_at,updated_at)"
               " VALUES('default',?,'fixture',1,?,'','')", (base["date"], json.dumps(base)))
    own = [{"start": start.replace(minute=20).isoformat(), "end": start.replace(minute=30).isoformat(),
            "activity": "浇水", "location": "阳台"},
           {"start": start.replace(hour=13).isoformat(), "end": start.replace(hour=13, minute=20).isoformat(),
            "activity": "散步", "location": "公园"}]
    db.set_meta("companion_life_plan", json.dumps({"phases": own}))
    runtime = LifeRuntime(settings=role.settings, memory=role, data_dir=db.path.parent)
    for minute, activity in [(19, "看书"), (20, "浇水"), (29, "浇水"), (30, "看书"), (60, "课堂")]:
        now = start + timedelta(minutes=minute)
        report = runtime.tick(now=now)
        with decision(role, now):
            assert role.role_snapshot().character.activity == report.activity == activity
            assert role.role_snapshot().now == now
            assert activity in role.life_block()
    count = db.scalar("SELECT COUNT(*) FROM life_events")
    runtime.tick(now=now)
    assert db.scalar("SELECT COUNT(*) FROM life_events") == count
    notes = [row["note"] for row in db.query("SELECT note FROM life_events WHERE kind='schedule_ended'")]
    assert any("浇水" in note for note in notes)
    assert not any("读完整本" in note or "散步" in note for note in notes)


def test_public_tone_has_no_conversation_content_and_expires(db):
    now = datetime(2026, 11, 18, 12, tzinfo=ZoneInfo("Asia/Shanghai"))
    role = character(db, now)
    record(db, "receipt:1", "emotion_changed", now, tone="安静一些")
    record(db, "receipt:1", "emotion_changed", now, tone="轻快一些")
    assert role.role_snapshot(now).public()["tone"] == "安静一些"
    assert role.role_snapshot(now + timedelta(minutes=30)).public()["tone"] == ""
    assert db.scalar("SELECT COUNT(*) FROM life_events WHERE event_key='receipt:1'") == 1
    assert not {"reason", "quote", "conversation", "text"} & role.role_snapshot(now).public().keys()

def test_nested_expression_shares_the_turn_and_its_tool_feedback(db):
    from app.life.timeline import refresh

    now = datetime(2026, 11, 18, 12, tzinfo=ZoneInfo("Asia/Shanghai"))
    role = character(db, now)
    with decision(role, now):
        first = role.role_snapshot()
        with decision(role, now + timedelta(minutes=2)):
            assert role.role_snapshot() is first
            record(db, "nested", "emotion_changed", now, tone="轻快一些")
            refresh(role, now)
            after_tool = role.role_snapshot()
        assert role.role_snapshot() is after_tool
        assert after_tool.now == first.now and after_tool.tone == "轻快一些"
        assert after_tool.event_cursor > first.event_cursor

def test_manual_activity_changes_only_current_interval_and_can_be_cleared(db):
    from app.life.adaptive import set_current_activity

    now = datetime(2026, 11, 18, 15, 5, tzinfo=ZoneInfo("Asia/Shanghai"))
    role = character(db, now)
    role.settings.life_schedule_templates_enabled = False
    original = role.role_snapshot(now)
    runtime = LifeRuntime(settings=role.settings, memory=role, data_dir=db.path.parent)
    with db.write():
        set_current_activity(role, "整理琴谱", now)
    updated = role.role_snapshot(now)
    assert updated.phase["event"] == updated.character.activity == runtime.tick(now=now).activity == "整理琴谱"
    assert updated.phase["end"] == original.phase["end"]
    earlier = role.role_snapshot(now - timedelta(minutes=1))
    assert earlier.phase["event"] == original.phase["event"]
    later = now + timedelta(minutes=2)
    with db.write():
        set_current_activity(role, "", later)
    assert role.role_snapshot(later).character.activity == original.character.activity
    assert role.role_snapshot(now).phase["event"] == "整理琴谱"


def test_two_weeks_of_meals_and_elapsed_schedule_keep_separate_evidence(db):
    from app.companion.autonomy import remember_meal
    from app.companion.state import update
    from app.life.transitions import sync

    start = datetime(2026, 11, 18, 12, tzinfo=ZoneInfo("Asia/Shanghai"))
    role = character(db, start)
    role.settings.companion_memory_mode = "ondemand"
    for i in range(14):
        now = start + timedelta(days=i)
        day = now.date().isoformat()
        plan = {"date": day, "template_id": "fixture", "phases": [
            {"phase_id": "lunch", "start": "11:30", "end": "12:00", "event": "午餐",
             "location": "学校", "experience": "最后又吃了白萝卜", "result_text": "最后一口留到最后"}
        ]}
        db.execute("INSERT INTO life_day_plans(world_id,date,template_id,seed,plan_json,created_at,updated_at)"
                   " VALUES('default',?,'fixture',1,?,'','')", (day, json.dumps(plan)))
        assert sync(role, plan, now, resolved=True) == 2
        assert sync(role, plan, now, resolved=True) == 0
        if i % 2 == 0:
            meal = remember_meal(role, now, "lunch", f"当日便当 {day}")
            assert remember_meal(role, now, "lunch", "重复的替代菜单") == meal
    assert db.scalar("SELECT COUNT(*) FROM life_events WHERE kind='meal_detail'") == 7
    assert db.scalar("SELECT COUNT(*) FROM life_events WHERE note LIKE '%白萝卜%' OR shareable=1") == 0

    update(role, {"web_override": {"scene": "together", "location": "餐桌边",
                                  "until": (now + timedelta(minutes=30)).isoformat()}},
           source="web", now=now)
    assert role.role_snapshot(now).public()["location"] == "餐桌边"
    assert role.role_snapshot(now + timedelta(minutes=31)).scene["scene"] == "remote"
