"""日程模板选择、当天计划与草稿发布。"""

from __future__ import annotations

import json
from datetime import date, datetime

from app.life.templates import (
    build_plan,
    current_phase,
    delete_template,
    ensure_seeded,
    get_plan,
    list_templates,
    publish_template,
    save_template,
    set_enabled,
)
from app.memory.store import MemoryStore


def test_seed_has_all_templates(store: MemoryStore) -> None:
    created = ensure_seeded(store.db)
    assert created >= 9
    items = list_templates(store.db)
    assert len(items) >= 9
    assert {"school_free", "school_busy", "rainy_school", "typhoon"} <= {
        item["id"] for item in items
    }
    for template in items:
        for phase in template["published"]["phases"]:
            for key in ("events", "experiences", "feelings", "outcomes"):
                values = phase[key]
                assert len({json.dumps(value, sort_keys=True) for value in values}) == len(values) == 16


def test_calendar_overrides_and_live_context(store: MemoryStore) -> None:
    from app.life.templates import context_line

    day = date(2026, 11, 9)
    calendar = store.db.path.parent / "life_calendar.json"
    entry = {"date_type": "节假日", "condition": "疲惫", "special": "无"}
    calendar.write_text(json.dumps({day.isoformat(): entry}), encoding="utf-8")
    plan = get_plan(store.db, "default", day)
    assert plan["template_id"] == "holiday_alone"
    now = datetime(2026, 11, 9, 15)
    phase = current_phase(plan, now)
    line = context_line(store.db, "default", now)
    assert phase["experience"] in line and phase["result_text"] not in line
    store.db.set_meta("weather_cache", json.dumps({"forecast_date":day.isoformat(),"text":"小雨"}))
    assert "窗外的雨声" in context_line(store.db, "default", now)
    assert get_plan(store.db, "default", day) == plan
    for special, expected in (("病休","sick_leave"), ("台风","typhoon"), ("重大事件休整","sick_leave")):
        calendar.write_text(json.dumps({day.isoformat(): {**entry,"special":special}}), encoding="utf-8")
        assert build_plan(store.db, "default", day)["template_id"] == expected


def test_plan_is_stable_for_same_day(store: MemoryStore) -> None:
    ensure_seeded(store.db)
    day = date(2026, 10, 26)
    first = get_plan(store.db, store.world_id, day)
    second = get_plan(store.db, store.world_id, day)
    assert first == second
    assert first is not None
    assert len(first["phases"]) >= 6
    assert first["template_id"]


def test_current_phase_uses_selected_event(store: MemoryStore) -> None:
    ensure_seeded(store.db)
    plan = build_plan(store.db, store.world_id, date(2026, 10, 26))
    assert plan is not None
    phase = current_phase(plan, datetime(2026, 10, 26, 9, 20))
    assert phase is not None
    assert phase["event"]
    assert "{event}" not in phase["result_text"]
    # 同一份计划重复取仍是同一个事件，不会换成另一门课
    again = current_phase(plan, datetime(2026, 10, 26, 9, 40))
    assert again is not None and again["event"] == phase["event"]


def test_festivals_and_adjusted_school_days(store: MemoryStore) -> None:
    from app.life.templates import _day_conditions

    for year in (2026, 2027):
        valentine = _day_conditions(store.db, date(year, 2, 14), "default")
        assert valentine["school"] == "寒假" and valentine["date_type"] != "上学日" and "情人节" in valentine["occasion"]
        halloween = _day_conditions(store.db, date(year, 10, 31), "default")["occasion"]
        assert "生日" not in halloween and "万圣节前夜" in halloween
        assert "若叶睦自己的生日" in _day_conditions(store.db, date(year, 1, 14), "default")["occasion"]
    for when, name in ((date(2026,8,19),"七夕节"), (date(2027,8,8),"七夕节"),
                       (date(2027,2,5),"除夕"), (date(2027,2,6),"正月初一")):
        assert name in _day_conditions(store.db, when, "default")["occasion"]
    assert _day_conditions(store.db, date(2027,10,7), "default")["date_type"] == "节假日"


def test_rehearsal_on_halloween(store: MemoryStore) -> None:
    from app.life.templates import context_line
    now = datetime(2027, 10, 31, 19)
    rehearsal = {"activity":"临时排练","location":"练习室"}
    line = context_line(store.db, "default", now, own_phase=rehearsal)
    assert all(word in line for word in ("排练","万圣节前夜"))
    assert "生日" not in line
    assert "生日" not in context_line(store.db, "other", now, own_phase=rehearsal)


def test_only_completed_steps_continue_and_can_be_recalled(store: MemoryStore) -> None:
    from types import SimpleNamespace

    from app.life.scene_progress import STORIES, add_step, recall, recent_steps
    from app.life.transitions import sync
    stack = SimpleNamespace(db=store.db, all_world_stacks=lambda: [])
    for daynum in (1,2,3):
        day = date(2026,11,daynum)
        history = recent_steps(store.db, day)
        phases = []
        for hour,(key,(events,_)) in enumerate(STORIES.items(), 15):
            phase = {"phase_id":key,"event":events[0],"experience":"","result_text":"收好东西。",
                     "start":f"{hour}:00","end":f"{hour}:30","custom_outcome":True}
            add_step(phase,history,set())
            assert phase["story_step"] == daynum-1
            phases.append(phase)
        plan = {"date":day.isoformat(),"template_id":"sample","phases":phases}
        sync(stack,plan,datetime(2026,11,daynum,15,5))
        assert recent_steps(store.db,datetime(2026,11,daynum,15,6)) == history
        sync(stack,plan,datetime(2026,11,daynum,19))
        assert phases[-1]["story_result"] in recall(store.db,datetime(2026,11,daynum,20),"黄瓜后来怎么样了","default")


def test_draft_publish_and_enable(store: MemoryStore) -> None:
    ensure_seeded(store.db)
    item = list_templates(store.db)[0]
    payload = dict(item["published"])
    payload["name"] = "临时改名"
    assert save_template(store.db, item["id"], payload, draft=True)
    assert any(
        template["id"] == item["id"] and template["draftDirty"]
        for template in list_templates(store.db)
    )
    assert publish_template(store.db, item["id"])
    assert set_enabled(store.db, item["id"], False)
    assert any(
        template["id"] == item["id"] and not template["enabled"]
        for template in list_templates(store.db)
    )
    assert delete_template(store.db, item["id"])
