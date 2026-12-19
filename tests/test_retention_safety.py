from __future__ import annotations

import hashlib
import json
from datetime import datetime
from types import SimpleNamespace

import pytest

from app.core.clock import Clock
from app.memory.archive import read_raw_archive, write_raw_archive
from app.memory.consolidate import Consolidator
from app.memory.inbox import Inbox
from app.memory.store import StoredMessage
from app.qq.models import IncomingMessage


def incoming(number=1, **kwargs):
    return IncomingMessage(message_id=number, user_id=12, self_id=34, message_type="private",
                           text="先别忘了这句话", segments=[], images=[], sender_name="用户", timestamp=1, **kwargs)


def test_inbox_dedupes_platform_id_but_not_missing_id(db, store):
    inbox = Inbox(db)
    first = incoming()
    assert inbox.receive(first, store.world_id)
    assert not inbox.receive(incoming(), store.world_id)
    assert inbox.receive(incoming(0), store.world_id)
    assert inbox.receive(incoming(0), store.world_id)
    one = inbox.record_user(first, store, "处理后的文字")
    assert inbox.record_user(first, store, "不应该覆盖原文") == one
    assert db.scalar("SELECT COUNT(*) FROM messages") == 1
    assert db.query_one("SELECT raw_text FROM inbox WHERE receipt_id=?", first.receipt_ids)[0] == first.text


def test_pending_receipts_survive_interruption(db):
    inbox = Inbox(db)
    msg = incoming()
    inbox.receive(msg, "private")
    assert inbox.interrupt_unfinished() == 1
    row = db.query_one("SELECT state,raw_text FROM inbox")
    assert row["state"] == "interrupted" and row["raw_text"] == msg.text


def test_receipt_cannot_silently_move_to_another_world(db, store):
    message = incoming()
    inbox = Inbox(db)
    inbox.receive(message, "original_world")
    with pytest.raises(ValueError, match="分区"):
        inbox.record_user(message, store, message.text)
    assert db.scalar("SELECT COUNT(*) FROM messages") == 0
    assert db.query_one("SELECT raw_text FROM inbox")[0] == message.text


def test_archives_same_second_never_overwrite(tmp_path):
    at = datetime(2026, 10, 24, 10)
    a = StoredMessage(1, "user", "第一件事", "", at.isoformat(), 1)
    b = StoredMessage(2, "user", "第二件事", "", at.isoformat(), 2)
    first = write_raw_archive(tmp_path, "w", [a], now=at)
    second = write_raw_archive(tmp_path, "w", [b], now=at)
    assert first != second
    assert read_raw_archive(tmp_path, first)[0]["content"] == a.content
    assert read_raw_archive(tmp_path, second)[0]["content"] == b.content
    assert write_raw_archive(tmp_path, "w", [a], now=at) == first


class Models:
    def is_available(self, name):
        return True

    async def chat(self, *args, **kwargs):
        return SimpleNamespace(text=json.dumps({"episode": {"title": "同一标题", "summary": "两人聊了一会儿"}}))


def consolidator(store, profile, state):
    return Consolidator(store=store, profile=profile, state=state, models=Models(),
                        clock=Clock("Asia/Shanghai", datetime.min.time(), datetime.min.time()), min_messages=1)


async def test_distinct_messages_with_same_title_are_distinct_episodes(store, profile, state):
    engine = consolidator(store, profile, state)
    store.add_message("private:1", "user", "第一件事")
    a = await engine.consolidate_pending(force=True)
    store.add_message("private:1", "user", "第二件事")
    b = await engine.consolidate_pending(force=True)
    assert a.ok and b.ok and a.episode_id != b.episode_id


async def test_archive_write_failure_never_marks_sources(store, profile, state, monkeypatch):
    import app.memory.consolidate as module

    store.add_message("private:1", "user", "原文必须在")

    def failure(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(module, "write_raw_archive", failure)
    report = await consolidator(store, profile, state).consolidate_pending(force=True)
    assert not report.ok
    assert store.unconsolidated_messages()[0].content == "原文必须在"
    assert store.db.scalar("SELECT COUNT(*) FROM episodes") == 0


async def test_database_failure_rolls_back_all_memory_writes(store, profile, state, monkeypatch):
    source = store.add_message("private:1", "user", "原文")
    original = store.mark_consolidated

    def failure(ids):
        original(ids)
        raise RuntimeError("simulated crash at commit boundary")

    monkeypatch.setattr(store, "mark_consolidated", failure)
    report = await consolidator(store, profile, state).consolidate_pending(force=True)
    assert not report.ok
    assert store.db.scalar("SELECT COUNT(*) FROM episodes") == 0
    assert store.db.scalar("SELECT consolidated FROM messages WHERE id=?", (source,)) == 0
    monkeypatch.setattr(store, "mark_consolidated", original)
    report = await consolidator(store, profile, state).consolidate_pending(force=True)
    assert report.ok
    assert store.db.scalar("SELECT COUNT(*) FROM episodes") == 1


async def test_pruning_requires_current_verified_archive(store, profile, state):
    source = store.add_message("private:1", "user", "保全")
    report = await consolidator(store, profile, state).consolidate_pending(force=True)
    assert report.ok
    store.db.execute("UPDATE messages SET epoch=0 WHERE id=?", (source,))
    batch = store.db.query_one("SELECT * FROM consolidation_batches")
    path = store.db.path.parent / batch["archive_ref"]
    raw = path.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == batch["archive_hash"]
    path.write_bytes(b"corrupt")
    assert store.prune_messages(keep_days=1) == 0
    path.write_bytes(raw)
    assert store.prune_messages(keep_days=1) == 1


async def test_failed_batch_keeps_its_original_message_set(store, profile, state, monkeypatch):
    engine = consolidator(store, profile, state)
    store.add_message("private:1", "user", "原始批次")
    original = engine._ask_model

    async def fail(batch):
        raise RuntimeError("model unavailable")

    monkeypatch.setattr(engine, "_ask_model", fail)
    assert not (await engine.consolidate_pending(force=True)).ok
    store.add_message("private:1", "user", "之后收到的消息")
    monkeypatch.setattr(engine, "_ask_model", original)
    assert (await engine.consolidate_pending(force=True)).ok
    assert [m.content for m in store.unconsolidated_messages()] == ["之后收到的消息"]


async def test_fabricated_user_quote_cannot_become_profile_evidence(store, profile, state):
    engine = consolidator(store, profile, state)
    store.add_message("private:1", "user", "我今天看了书")

    async def invented(batch):
        return {"episode": {"title": "读书", "summary": "看了书"}, "claims": [
            {"text": "他喜欢摇滚", "category": "habit", "slotKey": "音乐",
             "explicit": True, "evidenceQuote": "我喜欢摇滚音乐"},
        ]}

    engine._ask_model = invented
    assert (await engine.consolidate_pending(force=True)).ok
    assert profile.claims() == []


@pytest.mark.asyncio
async def test_pass_and_model_failure_keep_user_history(tmp_path):
    from test_pipeline import _message, _pipeline

    pipe, _, _ = _pipeline(tmp_path, ["[PASS]"])
    await pipe.handle(_message("沉默也要保留"))
    assert pipe.history.recent("private:100") == [{"role": "user", "content": "沉默也要保留"}]


async def test_cancellation_preserves_confirmed_first_bubble(tmp_path):
    import asyncio

    from test_pipeline import _message, _pipeline
    from test_sender_flow import _sender

    sender, client = _sender(tmp_path, limit=100)
    first = asyncio.Event()
    original = client.send_private_msg

    async def block_second(user_id, payload):
        if client.sent:
            await asyncio.Event().wait()
        result = await original(user_id, payload)
        first.set()
        return result

    client.send_private_msg = block_second
    pipe, _, _ = _pipeline(tmp_path, ['{"reply_bubbles":["雨停了。","出去走走。"]}'])
    pipe.sender = sender
    task = asyncio.create_task(pipe.handle(_message()))
    await asyncio.wait_for(first.wait(), timeout=3)
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert pipe.history.recent("private:100")[-1] == {"role": "assistant", "content": "雨停了。"}
