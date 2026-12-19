"""共同安排、时钟及角色约束的隔离回归。"""
import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from app.companion.runtime import LifeChange, execute
from app.companion.state import advance
from app.core.clock import Clock
from app.life.adaptive import change, model_view
from app.life.templates import current_phase, get_plan, plan_revision
from app.life.transitions import sync
from app.persona.loader import PersonaLoader
from app.persona.policy import ResponsePolicy, build_compiled_prompt

NOW = datetime(2026, 11, 10, 17, tzinfo=ZoneInfo("Asia/Shanghai"))


def prepare(db):
    plan = {"date": NOW.date().isoformat(), "template_id": "test", "seed": 1, "phases": [
        {"phase_id": "dinner", "start": "18:00", "end": "20:00", "event": "吃晚饭",
         "label": "晚餐", "result_text": "独自吃完了", "custom_outcome": True,
         "mood_label": "满足", "mood_text": "吃饱了"}]}
    db.execute("INSERT INTO life_day_plans(world_id,date,template_id,seed,plan_json,created_at,updated_at)"
               " VALUES('default',?,'test',1,?,'','')", (plan["date"], json.dumps(plan)))
    stack = SimpleNamespace(db=db, world_id="default", settings=SimpleNamespace(timezone="Asia/Shanghai"))
    return stack, get_plan(db, "default", NOW.date())


def arguments(plan, **changes):
    return LifeChange(start="2026-11-10T18:00:00+08:00", end="2026-11-10T20:00:00+08:00",
                      activity="等小林一起吃晚饭", location="家中", phase_id="dinner",
                      expected_revision=plan_revision(plan), reason="约好一起吃",
                      shared=True, quote="今晚一起吃饭", check_at="2026-11-10T18:40:00+08:00",
                      **changes)


def test_shared_dinner_replaces_candidate_and_survives_replay(db):
    stack, plan = prepare(db)
    value = arguments(plan)
    first = change(stack, value, source="m1", source_text=value.quote, now=NOW, conversation="private:1")
    change(stack, value, source="m1", source_text=value.quote, now=NOW, conversation="private:1")
    result = get_plan(db, "default", NOW.date())
    assert "等小林" in current_phase(result, NOW.replace(hour=19))["event"]
    assert db.scalar("SELECT COUNT(*) FROM life_adjustments") == 1
    assert db.scalar("SELECT COUNT(*) FROM companion_tasks") == 1
    assert "独自吃完了" not in json.dumps(result, ensure_ascii=False)
    # 恢复原始记录仍然存在，已生效视图可在进程重启后重建。
    assert json.loads(db.scalar("SELECT plan_json FROM life_day_plans"))["phases"][0]["result_text"] == "独自吃完了"
    assert first["id"] > 0


def test_stale_revision_and_missing_user_evidence_fail_closed(db):
    stack, plan = prepare(db)
    value = arguments(plan)
    with pytest.raises(ValueError, match="依据"):
        change(stack, value, source="m1", source_text="", now=NOW, conversation="private:1")
    change(stack, value, source="m1", source_text=value.quote, now=NOW, conversation="private:1")
    with pytest.raises(ValueError, match="版本"):
        change(stack, value, source="m2", source_text=value.quote, now=NOW, conversation="private:1")


def test_waiting_expiry_does_not_invent_shared_meal_or_send_old_check(db):
    stack, plan = prepare(db)
    value = arguments(plan)
    change(stack, value, source="m1", source_text=value.quote, now=NOW, conversation="private:1")
    advance(db, NOW.replace(hour=18, minute=41))
    assert db.scalar("SELECT status FROM companion_tasks") == "ready"
    advance(db, NOW + timedelta(days=1))
    assert db.scalar("SELECT status FROM companion_tasks") == "done"
    stack.all_world_stacks = lambda: []
    sync(stack, get_plan(db, "default", NOW.date()), NOW.replace(hour=21))
    notes = " ".join(row["note"] for row in db.query("SELECT note FROM life_events"))
    assert "独自吃完了" not in notes and "一起吃完" not in notes


def test_midphase_adjustment_retains_started_identity_and_suppresses_old_feeling(db):
    stack, plan = prepare(db)
    stack.all_world_stacks = lambda: []
    sync(stack, plan, NOW.replace(hour=18, minute=10))
    value = arguments(plan).model_copy(update={"start": "2026-11-10T18:20:00+08:00"})
    change(stack, value, source="m1", source_text=value.quote, now=NOW.replace(hour=18, minute=20),
           conversation="private:1")
    sync(stack, get_plan(db, "default", NOW.date()), NOW.replace(hour=20, minute=30))
    assert db.scalar("SELECT COUNT(*) FROM life_events WHERE event_key LIKE '%:dinner:started'") == 1
    assert db.scalar("SELECT COUNT(*) FROM life_events WHERE kind='schedule_feeling'") == 0


async def test_tool_schema_exposes_revision_without_future_result(db):
    stack, _ = prepare(db)
    stack.life_block = lambda: ""
    stack.habits_block = lambda: ""
    result = await execute("current_life", {}, stack=stack, conversation="private:1", source="m1",
                           source_text="", now=NOW)
    assert result["revision"]
    assert "result_text" not in json.dumps(model_view(result["day_plan"], NOW))


def test_all_prompt_paths_share_role_rules():
    from pathlib import Path

    text = PersonaLoader(Path("app/persona")).load().text
    compiled = build_compiled_prompt(dynamic="", policy=ResponsePolicy())
    for value in (text, compiled):
        assert "每件事保留动作主体" in value and "道谢可说“谢谢”" in value


def test_same_calendar_day_is_never_yesterday():
    clock = Clock("Asia/Shanghai", NOW.time(), NOW.time())
    clock.now = lambda: NOW.replace(hour=22)
    assert clock.humanize_gap(NOW.replace(hour=7)) != "昨天"


async def test_feeling_can_change_without_message_and_is_short_lived(db):
    from app.memory.state import StateStore

    stack, plan = prepare(db)
    stack.state = StateStore(db)
    await execute("feel_life", {"phase_id": "dinner", "expected_revision": plan_revision(plan),
                               "feeling": "有点失落", "reason": "已经等了一会儿", "intensity": 20},
                  stack=stack, source="decision1", source_text="", conversation="private:1",
                  now=NOW.replace(hour=19))
    assert stack.state.get().sub_mood == "有点失落"
    assert stack.state.get().remaining_turns == 3


def test_postponement_replaces_old_check_without_rewriting_elapsed_time(db):
    stack, plan = prepare(db)
    value = arguments(plan)
    first = change(stack, value, source="m1", source_text=value.quote, now=NOW, conversation="private:1")
    plan = get_plan(db, "default", NOW.date())
    value = value.model_copy(update={"phase_id": "adjust_" + str(first["id"]),
        "expected_revision": plan_revision(plan), "start": "2026-11-10T18:20:00+08:00",
        "check_at": "2026-11-10T19:00:00+08:00", "quote": "我会晚一点到"})
    change(stack, value, source="m2", source_text=value.quote, now=NOW.replace(hour=18, minute=20), conversation="private:1")
    assert db.scalar("SELECT status FROM companion_tasks WHERE operation_id=?", ("adaptive:" + str(first["id"]),)) == "done"
    plan = get_plan(db, "default", NOW.date())
    assert current_phase(plan, NOW.replace(hour=18, minute=10))["phase_id"] == "adjust_" + str(first["id"])


def test_resumed_segment_does_not_reuse_invalid_original_result(db):
    stack, plan = prepare(db)
    value = arguments(plan).model_copy(update={"end": "2026-11-10T19:00:00+08:00"})
    change(stack, value, source="m1", source_text=value.quote, now=NOW, conversation="private:1")
    resumed = current_phase(get_plan(db, "default", NOW.date()), NOW.replace(hour=19, minute=30))
    assert resumed["result_text"] != "独自吃完了"
    assert not resumed["mood_label"]
