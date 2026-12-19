from datetime import datetime, timedelta
from types import SimpleNamespace

from app import monitor
from app.config import Settings
from app.health_runtime import collect_current


def test_crash_does_not_count_offline_time_and_idle_time_is_preserved(db):
    now = datetime(2026, 11, 11, 10)
    session = monitor.start_session(db, now=now)
    monitor.heartbeat(db, session, now=now + timedelta(hours=2))
    monitor.start_session(db, now=now + timedelta(hours=5))
    assert db.scalar("SELECT seconds FROM bot_sessions WHERE id=?", (session,)) == 7200


def test_monitor_checks_current_features_without_writing_or_calling_models(db, tmp_path):
    context = SimpleNamespace(memory=SimpleNamespace(db=db, scheduler=SimpleNamespace(status=lambda: [])),
                              settings=Settings(data_dir=tmp_path))
    before = db.revision()
    rows = collect_current(context, datetime(2026, 11, 11, 10))
    keys = [r["key"] for r in rows]
    assert {"habits", "companion", "adaptive_life", "delivery", "job.companion_life"} <= set(keys)
    assert "pet_sync" not in keys and db.revision() == before
    assert next(r for r in rows if r["key"] == "delivery")["status"] == "unknown"


def test_retired_sync_schema_is_absent_and_imported_content_survives(db, store):
    from app.config import CONFIG_FIELDS

    store.add_message("private:1", "assistant", "原先同步过的记忆内容")
    assert not any(key.startswith("pet_sync_") for key in CONFIG_FIELDS)
    assert store.recent_messages("private:1")[0].content == "原先同步过的记忆内容"
