"""R92 — end-to-end state display and evidence selection on a temporary database."""
import json
from datetime import timedelta
from types import SimpleNamespace

from app.admin.memory_api import StatePatch, get_state, patch_state
from app.companion import affairs, initiative, state
from app.llm.client import ChatResult
from app.memory import impression
from app.memory.state import feeling_fields
from test_impression_context import NOTE, QUOTE, insert, prepare
from test_r38_dual_pass_and_timeline import CONV, rig  # noqa: F401

# ruff: noqa: F811


async def test_projection_and_individual_release(rig):
    p = prepare(rig)
    s = rig.stack
    now = rig.time.now
    mid = insert(rig)
    row = dict(message_id=mid, text=NOTE, feeling="稍微有点期待", keywords=["旧书店", "编造", "旧书店"])
    rig.models.chat.return_value = ChatResult(json.dumps(dict(observations=[row], attitude="旧全局标签")))
    await p.reflect(rig.models, force=True, now=now)
    s.db.set_meta("longterm:" + s.world_id, json.dumps(dict(schema=1, items=[dict(scope="recent",
                  text="去旧书店", evidence=[dict(message_id=mid, quote=QUOTE, at=now.isoformat())])])))
    ctx = SimpleNamespace(clock=s.clock, memory=s)
    full = await get_state(ctx, world="")
    light = await get_state(ctx, world="", light=True)
    assert full["state"] == light["state"]
    assert full["state"]["keywords"] == "旧书店"
    assert full["state"]["attitude"] == row["feeling"]
    assert full["state"]["recent_note"] == QUOTE
    assert "旧态度" not in full["portrait"]["statusLine"]
    assert not impression.context(s, "中午吃什么")
    assert row["feeling"] in impression.context(s, "旧书店")
    await patch_state(ctx, StatePatch(attitude="等他", keywords="雨天"), world="")
    assert "等他" in impression.context(s, "中午吃什么")
    assert row["feeling"] not in impression.context(s, "旧书店")
    await patch_state(ctx, StatePatch(attitude=""), world="")
    data = await get_state(ctx, world="")
    assert data["portrait"]["manualFields"] == ["keywords"]
    assert data["state"]["attitude"] == row["feeling"]
    assert set(impression.profile_view(s, now + timedelta(hours=48), s.state.get())[1]) == {"attitude", "keywords"}
    assert set(impression.profile_view(s, now + timedelta(hours=72), s.state.get())[1]) == {"keywords"}
    assert not impression.profile_view(s, now + timedelta(days=14), s.state.get())[1]
    s.db.execute("UPDATE messages SET content='改过了' WHERE id=?", (mid,))
    assert not impression.profile_view(s, now, s.state.get())[1]
    assert NOTE not in impression.context(s, "旧书店")


def test_old_tasks_leave_slots_and_new_questions_reopen(rig):
    s, now = rig.stack, rig.time.now
    question = "你还想听这首歌吗？"
    mid = insert(rig, question)
    for i in range(12):
        s.db.execute("INSERT INTO companion_tasks(world_id,operation_id,reason,status,at,created_at)"
                     " VALUES(?,?,?,'ready',?,?)", (s.world_id, str(i), question,
                     (now - timedelta(days=1)).timestamp(), now.isoformat()))
    affairs.interrupted(s, CONV, mid, question, question, now)
    assert not initiative.intentions(s, now, 8)
    upcoming = initiative.intentions(s, now, 8, upcoming=True)
    assert len(upcoming) == 1 and question in upcoming[0]["reason"]
    assert not initiative.intentions(s, now + timedelta(hours=12), 8, upcoming=True)
    assert s.db.scalar("SELECT count(*) FROM companion_tasks WHERE status='ready'") == 12
    ids = [upcoming[0]["id"]]
    state.finish_ready(s, now, ids)
    assert initiative.intentions(s, now, 8, upcoming=True) == upcoming
    state.finish_ready(s, now + timedelta(minutes=10), ids)
    assert not initiative.intentions(s, now + timedelta(minutes=10), 8, upcoming=True)


def test_reading_clues_do_not_fill_unrelated_turns(rig):
    s, now = rig.stack, rig.time.now
    for n, title in enumerate(["旧书店的地图", "温室搭建", "古典乐团", "旧书店的往事"]):
        s.db.execute("INSERT INTO companion_readings(world_id,query,at,content) VALUES(?,?,?,?)",
                     (s.world_id, title, now.timestamp() - n * 86400 * 3, "资料"))
    assert not state.relevant_readings(s, now, "你今天吃什么？")
    assert [r["query"] for r in state.relevant_readings(s, now, "那家旧书店")] == ["旧书店的地图"]
    assert len(state.relevant_readings(s, now, "你最近读了什么？")) == 2
    assert not state.relevant_readings(s, now + timedelta(days=8), "旧书店")


def test_configured_decay_only_changes_new_feelings(rig):
    s, now = rig.stack, rig.time.now
    rig.settings.emotion_half_life_minutes = 60
    s.state.patch(**feeling_fields(rig.settings, now, "安心", 45, turns=2))
    rig.settings.emotion_half_life_minutes = 120
    assert s.state.get().half_life_minutes == 60
    s.state.patch(**feeling_fields(rig.settings, now, "紧张", 55))
    assert s.state.get().half_life_minutes == 120


def test_activity_only_counts_recorded_results_for_this_owner(rig):
    from app.admin.life_api import interest_activity
    from app.companion.learning import _insert
    s, now = rig.stack, rig.time.now
    for i, (kind, manual, owner, age) in enumerate([
        ("personal_review", False, s.world_id, 0),
        ("personal_goal", True, s.world_id, 0),
        ("personal_goal", False, "other", 0),
        ("interest_view", False, s.world_id, 9),
        ("personal_goal", False, s.world_id, 1),
    ]):
        _insert(s.db, f"activity:{i}", kind, now - timedelta(days=age), "练习",
                dict(manual=manual, world_id=owner, op="start"))
    stats = interest_activity(s, now)
    assert (stats["reviews"], stats["starts"], stats["views"]) == (1, 1, 0)
    s.db.set_meta("interest-off:" + s.world_id, "1")
    assert not interest_activity(s, now)["canReview"]


async def test_truncated_output_retains_prior_snapshot_and_pin(rig):
    p = prepare(rig)
    insert(rig)
    before = p.db.get_meta(p.key)
    p.db.set_meta(p.key + ":manual", '["keywords"]')
    rig.models.chat.return_value = ChatResult('{"observations":[', finish_reason="length")
    await p.reflect(rig.models, force=True, now=rig.time.now, automatic=True)
    assert p.db.get_meta(p.key) == before
    assert p.db.get_meta(p.key + ":manual") == '["keywords"]'
    assert "截断" in p.db.get_meta(p.key + ":error")
