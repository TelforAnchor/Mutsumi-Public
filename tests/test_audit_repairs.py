"""审阅问题的行为与数据安全回归，全部使用临时库或假模型。"""
from __future__ import annotations

import asyncio
import gzip
import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app.config import Settings
from app.life import threads
from app.life.plans import add_plan, add_reminder
from app.life.templates import context_line, current_phase, get_plan
from app.memory.archive import write_raw_archive
from app.memory.backup import BackupManager
from app.memory.contacts import ContactStore
from app.memory.profile import ProfileStore
from app.memory.retrieval import Retriever
from app.memory.state import StateStore
from app.memory.store import MemoryStore
from app.qq.gateway import Gateway
from app.qq.models import IncomingMessage


def backup_manager(db, tmp_path):
    return BackupManager(db=db, store=MemoryStore(db), profile=ProfileStore(db), state=StateStore(db),
                         backups_dir=tmp_path / "backups", data_dir=tmp_path)


def message(text, user_id=1, mid=1):
    return IncomingMessage(mid, user_id, 0, "private", text, [], [], "test", 0)


async def test_gateway_serializes_whole_turn_and_keeps_other_conversation_parallel(tmp_path):
    gateway = Gateway(None, Settings(_env_file=None, data_dir=tmp_path))
    entered, release = asyncio.Event(), asyncio.Event()
    order = []

    async def handle(msg):
        order.append(msg.text + ":start")
        if msg.text == "first":
            entered.set()
            await release.wait()
        order.append(msg.text + ":end")

    gateway.bind(handle)
    first = asyncio.create_task(gateway._dispatch(message("first")))
    await entered.wait()
    second = asyncio.create_task(gateway._dispatch(message("second", mid=2)))
    await gateway._dispatch(message("other", user_id=2))
    await asyncio.sleep(0)
    assert "second:start" not in order
    assert "other:end" in order and gateway.busy
    release.set()
    await asyncio.gather(first, second)
    assert order.index("first:end") < order.index("second:start")
    assert not gateway.busy


def test_backup_restores_cold_archive_without_deleting_new_originals(db, tmp_path):
    manager = backup_manager(db, tmp_path)
    archive = tmp_path / "archives" / "old.gz"
    archive.parent.mkdir()
    archive.write_bytes(b"old original")
    (tmp_path / "routine_schedule.json").write_text("old", encoding="utf-8")
    MemoryStore(db).add_fact("old fact")
    snapshot = manager.backup(reason="test")
    archive.unlink()
    new_original = archive.with_name("new.gz")
    new_original.write_bytes(b"new original")
    (tmp_path / "routine_schedule.json").write_text("new", encoding="utf-8")
    MemoryStore(db).add_fact("new fact")
    manager.restore(snapshot)
    assert archive.read_bytes() == b"old original"
    assert new_original.read_bytes() == b"new original"
    assert (tmp_path / "routine_schedule.json").read_text(encoding="utf-8") == "old"
    assert MemoryStore(db).count_facts() == 1
    assert any("pre-restore" in e.name for e in manager.list_backups())
    assert all(e.completeBundle for e in manager.list_backups())


def test_archive_conflict_aborts_before_database_changes(db, tmp_path):
    manager = backup_manager(db, tmp_path)
    archive = tmp_path / "archives" / "old.gz"
    archive.parent.mkdir()
    archive.write_bytes(b"old")
    snapshot = manager.backup(reason="test")
    archive.write_bytes(b"different")
    MemoryStore(db).add_fact("must remain")
    with pytest.raises(ValueError, match="同名"):
        manager.restore(snapshot)
    assert MemoryStore(db).count_facts() == 1
    assert archive.read_bytes() == b"different"
    assert not db.path.with_name(db.path.name + ".restore").exists()


def test_corrupt_sqlite_body_is_rejected_even_with_valid_header(db, tmp_path):
    manager = backup_manager(db, tmp_path)
    corrupt = tmp_path / "bad.db.gz"
    corrupt.write_bytes(gzip.compress(b"SQLite format 3\x00" + b"x" * 4096))
    with pytest.raises(ValueError):
        manager.restore(corrupt)
    assert db.scalar("SELECT 42") == 42


def test_restore_file_failure_rolls_back_db_and_materials(db, tmp_path, monkeypatch):
    from app.memory import backup
    manager = backup_manager(db, tmp_path)
    material = tmp_path / "routine_schedule.json"
    material.write_text("old", encoding="utf-8")
    snapshot = manager.backup(reason="test")
    material.write_text("current", encoding="utf-8")
    MemoryStore(db).add_fact("current fact")
    original = backup.os.replace

    def fail_once(source, target):
        if str(source).endswith(".restore"):
            raise OSError("replacement failed")
        return original(source, target)

    monkeypatch.setattr(backup.os, "replace", fail_once)
    with pytest.raises(OSError, match="replacement failed"):
        manager.restore(snapshot, safety_backup=False)
    assert material.read_text(encoding="utf-8") == "current"
    assert MemoryStore(db).count_facts() == 1


def test_merge_and_purge_include_new_components(db):
    contacts = ContactStore(db)
    contacts.create_world(world_id="source", name="source")
    contacts.create_world(world_id="target", name="target")
    plan = add_plan(db, "source", "unfinished")
    reminder = add_reminder(db, "source", "private:1", datetime.now() + timedelta(hours=1), "remember")
    db.set_meta("portrait:source", "original portrait")
    db.set_meta("portrait:source:manual", "manual")
    contacts.merge_worlds("source", "target")
    assert db.scalar("SELECT world_id FROM plans WHERE id=?", (plan,)) == "target"
    assert db.scalar("SELECT world_id FROM reminders WHERE id=?", (reminder,)) == "target"
    assert db.get_meta("portrait:target:manual") == "manual"
    assert db.get_meta("portrait:source") is None
    contacts.delete_world("target", purge=True)
    assert db.scalar("SELECT COUNT(*) FROM plans") == 0
    assert db.scalar("SELECT COUNT(*) FROM reminders") == 0
    assert not db.get_meta("portrait:target")


async def test_global_semantic_recall_finds_old_paraphrase(store, profile, state):
    old = store.add_episode(day="2020-01-01", time_of_day="晚上", title="绿色果实", summary="一起照料藤蔓", embedding=[1, 0])
    for index in range(170):
        store.add_episode(day="2026-10-27", time_of_day="晚上", title=f"recent{index}", summary="其他话题", embedding=[0, 1])

    async def embed(_texts):
        return [[1, 0]]

    retriever = Retriever(store, profile, state, embedder=embed)
    result = await retriever.retrieve("黄瓜种植", fact_limit=0, episode_limit=1)
    assert result.episodes[0].id == old


def test_midnight_phase_and_shared_day_plan(store):
    phase = {"start": "23:00", "end": "24:00", "label": "睡觉", "event": "睡觉"}
    assert current_phase({"phases": [phase]}, datetime(2026, 10, 27, 23, 59, 59)) == phase
    first = get_plan(store.db, "private_a", datetime(2026, 10, 27).date())
    second = get_plan(store.db, "group_b", datetime(2026, 10, 27).date())
    assert first == second
    assert "刚才：" not in context_line(store.db, "private_a", datetime(2026, 10, 27, 9))


def test_default_threads_do_not_use_custom_capacity(db):
    threads.ensure_defaults(db)
    assert threads.create_custom_thread(db, "学做饭") is not None


def test_pending_life_plans_require_review_and_real_results(db):
    now = datetime.now().astimezone()
    event = threads.add_plan(db, now + timedelta(seconds=1), "搜索资料", now=now)
    assert not threads.complete_plan(db, event, now=now + timedelta(minutes=1))
    with pytest.raises(ValueError, match="工具"):
        threads.review_plan(db, event, action="simulate", now=now)
    assert threads.review_plan(db, event, action="record", result="已查阅用户提供的手册", now=now)
    row = db.query_one("SELECT * FROM life_events WHERE id=?", (event,))
    assert row["kind"] == "plan_done"
    assert json.loads(row["details_json"])["source"] == "user_report"


async def test_raw_history_is_bounded_and_keeps_speaker_labels(store, profile, state, tmp_path):
    rows = [SimpleNamespace(id=1, role="user", name="me", iso="2026-10-01T10:00:00", content="黄瓜叫小绿"),
            SimpleNamespace(id=2, role="assistant", name="bot", iso="2026-10-01T10:00:01", content="嗯，小绿。")]
    ref = write_raw_archive(tmp_path, store.world_id, rows)
    store.add_episode(day="2026-10-01", time_of_day="上午", title="黄瓜名字", summary="给黄瓜命名", raw_archive_ref=ref)
    retriever = Retriever(store, profile, state, settings=SimpleNamespace(data_dir=tmp_path))
    result = await retriever.retrieve("还记得黄瓜名字的原话吗")
    assert "他：黄瓜叫小绿" in result.raw_excerpt
    assert "你：嗯，小绿。" in result.raw_excerpt
    assert len(result.raw_excerpt) <= 1800


def test_incomplete_bundle_is_never_published(db, tmp_path, monkeypatch):
    from app.memory import backup
    manager = backup_manager(db, tmp_path)
    good = manager.backup(reason="good")
    def fail(*_args):
        raise OSError("archive unavailable")
    monkeypatch.setattr(backup, "save_files", fail)
    with pytest.raises(OSError, match="archive unavailable"):
        manager.backup(reason="incomplete")
    assert [entry.name for entry in manager.list_backups()] == [good.name]
    assert db.scalar("SELECT 1") == 1


def test_pending_reminders_apply_world_filter_before_limit(db):
    from app.life.plans import pending_reminders
    now = datetime.now()
    for index in range(25):
        add_reminder(db, "other", "private:2", now, f"other{index}")
    add_reminder(db, "mine", "private:1", now + timedelta(hours=1), "mine")
    assert pending_reminders(db, world_id="mine", limit=20)[0].text == "mine"
