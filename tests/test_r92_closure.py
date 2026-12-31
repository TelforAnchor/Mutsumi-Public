"""R92 integration checks on temporary stores, with no connection to a real account."""
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest

from app.companion import continuity, learning, runtime
from app.life import interests
from app.memory import impression, understanding
from test_impression_context import NOTE, QUOTE, insert, prepare
from test_r38_dual_pass_and_timeline import CONV, rig  # noqa: F401
from test_r88 import check, free, payload, response, rig as personal  # noqa: F401

# ruff: noqa: F811


def seed(rig, feeling="稍微有点期待"):
    p = prepare(rig)
    mid = insert(rig)
    entry = dict(message_id=mid, at=rig.time.now.isoformat(), quote=QUOTE, text=NOTE,
                 feeling=feeling, keywords=["旧书店"])
    p.db.set_meta(p.key, json.dumps(dict(observations=[entry])))
    return mid


def test_tone_decays_without_leaking_topic_or_reusing_pins(rig):
    seed(rig)
    s, now = rig.stack, rig.time.now
    def tone(h):
        return impression.tone_hint(s, now + timedelta(hours=h), CONV, "中午吃什么")
    assert "轻微" in tone(0) and "期待" in tone(0) and "旧书店" not in tone(0)
    assert "很淡" in tone(24) and not tone(72)
    assert not impression.tone_hint(s, now, CONV, "旧书店")
    assert not impression.tone_hint(s, now, "another", "中午吃什么")
    s.settings.portrait_context_mode = "asked"
    assert not tone(0)
    s.settings.portrait_context_mode = "related"
    s.db.set_meta("portrait:" + s.world_id + ":manual", '["attitude"]')
    assert not tone(0)


@pytest.mark.parametrize("reason", ["covered", "retired", "clarified", "negated"])
def test_invalidated_cues_are_not_recycled(rig, reason):
    mid = seed(rig, "不开心" if reason == "negated" else "期待")
    s, now = rig.stack, rig.time.now
    assert NOTE in impression.context(s, "旧书店")
    if reason in ("covered", "retired"):
        retired = reason == "retired"
        s.db.set_meta("daybook:" + s.world_id, json.dumps([dict(status="done" if retired else "active",
                      sources=[dict(id=mid, quote=QUOTE, retired=retired)])]))
    if reason == "clarified":
        understanding._append(s.db, s.world_id, CONV, now, "a", "wonder", question="要去吗？", quote=QUOTE)
        root = understanding.records(s.db, s.world_id, CONV)[0]["id"]
        rig.time.now += timedelta(minutes=1)
        understanding._append(s.db, s.world_id, CONV, rig.time.now, "b", "clarify", root, quote="不去了")
    if reason != "negated":
        assert NOTE not in impression.context(s, "旧书店")
    assert not impression.tone_hint(s, rig.time.now, CONV, "中午吃什么")


def question(personal):
    now = free(personal)
    personal.settings.autonomy_continuity = True
    s = personal.memory
    learning._insert(s.db, "paint", "personal_moment", now - timedelta(days=2), "水彩试色",
                     dict(world_id=s.world_id))
    key = s.db.scalar("SELECT id FROM life_events WHERE event_key='paint'")
    learning._insert(s.db, "review", "personal_review", now - timedelta(days=1), "想画雨后的树",
                     dict(world_id=s.world_id, source_id=key, source_kind="personal_moment",
                          source="水彩试色", question="树影怎么留白？", goal="", reading_id=None, try_later=False))
    return dict(op="start", source_id=key, title="水彩树影", next="试试水分", why="在意树影的边缘")


async def test_free_slot_can_pick_up_a_previous_question_without_sending(personal):
    goal = question(personal)
    personal.models.chat.return_value = response(action="interest", goal=goal)
    assert await check(personal) == "interest"
    assert payload(personal)["attention"]["还想弄明白"][0]["source_id"] == goal["source_id"]
    assert interests.snapshot(personal.memory)[0]["source_id"] == goal["source_id"]
    assert not continuity.open_questions(personal.memory, personal.time.now)
    assert not personal.memory.db.scalar("SELECT count(*) FROM messages")


def test_must_still_be_offered_and_current(personal):
    goal = question(personal)
    s, now = personal.memory, personal.time.now
    offered = continuity.open_questions(s, now)
    assert offered and not continuity.open_questions(s, now + timedelta(days=7))
    assert not continuity.start_from_question(s, now, goal, [])
    personal.settings.autonomy_continuity = False
    assert not continuity.start_from_question(s, now, goal, offered)
    personal.settings.autonomy_continuity = True
    s.db.execute("DELETE FROM life_events WHERE event_key='paint'")
    assert not continuity.start_from_question(s, now, goal, offered)
    assert not interests.snapshot(s)


def test_director_uses_executor_schema_and_schedule_guard():
    settings = SimpleNamespace(chat_photo_enabled=False, day_assistant_enabled=True)
    catalog = runtime.turn_catalog("明天叫我", director=True, settings=settings)
    assert not {"take_photo", "remember_scene", "feel_life", "remember_reminder", "adjust_life"} & catalog.keys()
    tool = catalog["manage_day"]
    spec = tool.plan_spec
    assert spec["purpose"] == tool.description
    assert {k.rstrip("?") for k in spec["args"]} == set(tool.model.model_fields)
    settings.day_assistant_enabled = False
    assert "manage_day" not in runtime.turn_catalog("明天叫我", director=True, settings=settings)


def test_latest_readings_index(rig):
    rows = rig.stack.db.query("EXPLAIN QUERY PLAN SELECT id FROM companion_readings "
                              "WHERE world_id=? ORDER BY at DESC,id DESC LIMIT 8", (rig.stack.world_id,))
    assert any("idx_companion_reading_time" in r["detail"] for r in rows)
    assert all("TEMP B-TREE" not in r["detail"] for r in rows)
