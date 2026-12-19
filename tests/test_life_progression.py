"""跨重启、离线、失败与暂停的生活连续性。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.life import threads as T
from app.life.migrate import MIGRATION_KEY, ensure_progression_schema
from app.memory.db import Database

NOW = datetime(2026, 1, 1, 12)


def row(db, key="cucumber"):
    return dict(db.query_one("SELECT * FROM life_threads WHERE key = ?", (key,)))


def test_offline_progress_matches_segmented_progress(tmp_path):
    whole = Database(tmp_path / "whole.db")
    parts = Database(tmp_path / "parts.db")
    try:
        T.ensure_defaults(whole, now=NOW)
        T.ensure_defaults(parts, now=NOW)
        T.advance_due(whole, now=NOW + timedelta(days=145))
        for day in range(1, 146):
            T.advance_due(parts, now=NOW + timedelta(days=day))
        for key in ("cucumber", "guitar", "piano", "ballet", "reading"):
            for column in ("stage", "stage_index", "cycle_no", "next_at", "progress_json"):
                assert row(whole, key)[column] == row(parts, key)[column], (key, column)
    finally:
        whole.close()
        parts.close()


def test_repeat_startup_does_not_repeat_events(db):
    T.ensure_defaults(db, now=NOW)
    at = NOW + timedelta(days=90)
    assert T.advance_due(db, now=at)
    count = db.scalar("SELECT COUNT(*) FROM life_events")
    assert T.advance_due(db, now=at) == []
    assert db.scalar("SELECT COUNT(*) FROM life_events") == count


def test_force_advance_only_touches_requested_thread(db):
    T.ensure_defaults(db, now=NOW)
    cucumber = row(db)
    guitar = row(db, "guitar")
    event = T.force_advance(db, cucumber["id"], now=NOW + timedelta(days=10))
    assert event.thread_id == cucumber["id"]
    assert row(db)["stage_index"] == 1
    assert row(db, "guitar") == guitar


def test_pause_freezes_time_and_resume_shifts_boundary(db):
    thread_id = T.create_thread(db, T.THREAD_TEMPLATES["cooking"], now=NOW)
    before = row(db, "cooking")
    T.set_paused(db, thread_id, True, now=NOW + timedelta(days=1))
    T.advance_due(db, now=NOW + timedelta(days=5))
    assert row(db, "cooking")["stage_index"] == 0
    T.set_paused(db, thread_id, False, now=NOW + timedelta(days=5))
    assert row(db, "cooking")["next_at"] == (
        datetime.fromisoformat(before["next_at"]) + timedelta(days=4)
    ).isoformat(timespec="seconds")
    assert T.advance_due(db, now=NOW + timedelta(days=6)) == []


def test_stage_and_ledger_roll_back_together(db, monkeypatch):
    T.ensure_defaults(db, now=NOW)
    before = row(db)

    def fail(*args, **kwargs):
        raise OSError("simulated disk failure")

    monkeypatch.setattr(T, "_record", fail)
    with pytest.raises(OSError):
        T.force_advance(db, before["id"], now=NOW + timedelta(days=5))
    assert row(db) == before
    assert db.scalar("SELECT COUNT(*) FROM life_events") == 0


def test_school_uses_schedule_not_stage_days(db):
    T.ensure_defaults(db, now=NOW)
    school = row(db, "school")
    assert school["progression_mode"] == "schedule"
    assert school["next_at"] is None
    assert T.force_advance(db, school["id"], now=NOW + timedelta(days=100)) is None
    assert row(db, "school") == school


def test_new_cycle_keeps_existing_identity_and_names(db):
    T.ensure_defaults(db, now=NOW)
    plant = row(db)
    T.add_anchor(db, plant["id"], name="小绿", now=NOW)
    T.advance_due(db, now=NOW + timedelta(days=110))
    assert row(db)["id"] == plant["id"]
    assert row(db)["cycle_no"] > 1
    assert T.anchors_for(db, plant["id"])[0]["name"] == "小绿"
    assert T.pending_shares(db, limit=100)
    # 进展可以记录历史，每一条线只产生一条本次离线摘要待分享。
    assert len([x for x in T.pending_shares(db, limit=100) if x.thread_id == plant["id"]]) == 1


def test_unknown_or_tool_plan_cannot_be_completed(db):
    for kind in ("pending_review", "tool"):
        item = T.add_plan(db, NOW + timedelta(hours=1), "查黄瓜追肥资料", now=NOW, execution_kind=kind)
        assert not T.complete_plan(db, item, now=NOW + timedelta(hours=2))
    assert db.scalar("SELECT COUNT(*) FROM life_events WHERE kind = 'plan_done'") == 0


def test_simulated_plan_cannot_finish_before_due(db):
    item = T.add_plan(db, NOW + timedelta(hours=1), "整理琴包", now=NOW, execution_kind="simulated")
    assert not T.complete_plan(db, item, now=NOW)


def test_explicit_simulated_routine_can_finish_once(db):
    item = T.add_plan(db, NOW + timedelta(hours=1), "整理琴包", now=NOW, execution_kind="simulated")
    assert T.complete_plan(db, item, now=NOW + timedelta(hours=2))
    assert not T.complete_plan(db, item, now=NOW + timedelta(hours=3))
    record = db.query_one("SELECT * FROM life_events WHERE id = ?", (item,))
    assert json.loads(record["details_json"])["source"] == "simulation"


def test_aware_clock_is_compatible_with_old_wall_times(db):
    T.ensure_defaults(db, now=NOW)
    aware = (NOW + timedelta(days=6)).replace(tzinfo=ZoneInfo("Asia/Shanghai"))
    assert T.advance_due(db, now=aware)
    assert row(db)["stage"] == "发芽"


def test_old_completed_default_is_preserved_until_explicit_restart(db):
    T.ensure_defaults(db, now=NOW)
    plant = row(db)
    db.execute("UPDATE life_threads SET status='done', stage='采摘',stage_index=5 WHERE id=?", (plant["id"],))
    db.execute("DELETE FROM meta WHERE key=?", (MIGRATION_KEY,))
    ensure_progression_schema(db, now=NOW + timedelta(days=80))
    assert row(db)["status"] == "done"
    event = T.force_advance(db, plant["id"], now=NOW + timedelta(days=80))
    assert event.kind == "cycle_start"
    assert row(db)["cycle_no"] == 2


def test_custom_thread_still_has_a_real_end(db):
    thread_id = T.create_thread(db, T.THREAD_TEMPLATES["cooking"], now=NOW)
    T.advance_due(db, now=NOW + timedelta(days=100))
    assert row(db, "cooking")["status"] == "done"
    assert T.force_advance(db, thread_id, now=NOW + timedelta(days=101)) is None


def test_generic_subject_does_not_mark_every_milestone_shared(db):
    T.ensure_defaults(db, now=NOW)
    plant = row(db)
    first = T.force_advance(db, plant["id"], now=NOW)
    second = T.force_advance(db, plant["id"], now=NOW + timedelta(hours=1))
    events = T.pending_shares(db, limit=50)
    assert T.mark_shared_for_text(db, events, "今天也照顾了黄瓜") == 0
    assert T.mark_shared_for_text(db, events, "黄瓜发芽了") == 1
    assert db.scalar("SELECT shared FROM life_events WHERE id = ?", (first.id,)) == 1
    assert db.scalar("SELECT shared FROM life_events WHERE id = ?", (second.id,)) == 0


def test_clock_rollback_does_not_reverse_committed_progress(db):
    T.ensure_defaults(db, now=NOW)
    T.advance_due(db, now=NOW + timedelta(days=60))
    before = row(db)
    T.advance_due(db, now=NOW + timedelta(days=10))
    assert row(db) == before


def test_cycle_can_pause_for_mild_growth_delay_and_recover():
    from app.life.progression import transition

    stages = next(spec.stages for spec in T.DEFAULT_THREADS if spec.key == "cucumber")
    selected = None
    for cycle in range(1, 100):
        result = transition(
            key="cucumber", title="黄瓜", mode="cycle", index=2, cycle=cycle,
            stages=stages, progress={}, boundary=NOW,
        )
        if result.index == 2:
            selected = result
            break
    assert selected is not None
    assert "调整养护" in selected.note
    recovered = transition(
        key="cucumber", title="黄瓜", mode="cycle", index=2, cycle=cycle,
        stages=stages, progress=selected.progress, boundary=selected.next_at,
    )
    assert recovered.index == 3
    assert recovered.next_at > selected.next_at


def test_failed_crop_enters_rest_without_destroying_history():
    from app.life.progression import transition

    stages = next(spec.stages for spec in T.DEFAULT_THREADS if spec.key == "cucumber")
    failed = None
    for cycle in range(1, 200):
        result = transition(
            key="cucumber", title="黄瓜", mode="cycle", index=3, cycle=cycle,
            stages=stages, progress={}, boundary=NOW,
        )
        if result.index == len(stages) - 1:
            failed = result
            break
    assert failed is not None
    assert failed.cycle == cycle
    assert "休整" in failed.note
    next_cycle = transition(
        key="cucumber", title="黄瓜", mode="cycle", index=failed.index, cycle=cycle,
        stages=stages, progress=failed.progress, boundary=failed.next_at,
    )
    assert next_cycle.cycle == cycle + 1
    assert "未顺利结果" in next_cycle.progress["previous_outcome"]
    assert "上一轮经验" in next_cycle.progress["adjustment"]
