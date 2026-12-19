import json
from datetime import datetime, time, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from app.core.clock import Clock
from app.proactive.routines import BEDTIME, GREET, fulfill, key


@pytest.fixture
def rig(db):
    now = datetime(2026, 12, 4, 0, 20, tzinfo=ZoneInfo("Asia/Shanghai"))
    settings = SimpleNamespace(proactive_enabled=True, proactive_greet_daily=True, proactive_bedtime_daily=True,
                               qq_channel_enabled=True, client_channel_enabled=True, sleep_start=time(0, 30))
    clock = Clock("Asia/Shanghai", settings.sleep_start, time(7, 30))
    clock.now = lambda: now
    owner = SimpleNamespace(world_id="default", key="private:42")
    sent, stored = [], []

    async def send(recipient, text, **kwargs):
        sent.append(text)
        return True

    context = SimpleNamespace(
        settings=settings, clock=clock, _stopping=False, access=SimpleNamespace(owner=lambda: owner),
        client=SimpleNamespace(connected=True), sender=SimpleNamespace(send_text=send), _can_deliver=lambda: True,
        memory=SimpleNamespace(db=db, for_world=lambda _: SimpleNamespace(db=db, world_id=owner.world_id, record_message=lambda *a, **k: stored.append(k))),
    )
    return context, now, sent, stored


async def test_bedtime_uses_previous_evening_across_midnight_and_fulfills_once(db, rig):
    context, now, sent, stored = rig
    context.clock.now = lambda: now - timedelta(minutes=6)
    assert not await fulfill(context, BEDTIME)
    context.clock.now = lambda: now
    assert await fulfill(context, BEDTIME)
    assert not await fulfill(context, BEDTIME)
    assert db.get_meta(key("default", BEDTIME, "2026-12-03")) == "sent"
    assert len(sent) == 1 and stored[0]["meta"]["routine_day"] == "2026-12-03"


async def test_evening_message_cancels_bedtime_even_when_it_has_not_been_processed(db, rig):
    context, now, sent, _ = rig
    db.execute("INSERT INTO inbox(receipt_id,world_id,conversation_id,raw_text,metadata_json,received_at,state)"
               " VALUES('test','default','private:42','在吗',?,'2026-12-03T23:20:00','pending')",
               ('{"source_epoch":' + str((now - timedelta(hours=1)).timestamp()) + '}',))
    assert not await fulfill(context, BEDTIME)
    assert not sent and db.get_meta(key("default", BEDTIME, "2026-12-03")) == "skipped"


async def test_daily_greeting_has_no_sleep_or_hour_gate_and_resets_next_day(db, rig):
    context, now, sent, _ = rig
    context.clock.now = lambda: now + timedelta(hours=1)
    assert await fulfill(context, GREET, channel="qq")
    assert not await fulfill(context, GREET, channel="qq")
    context.clock.now = lambda: now + timedelta(days=1, hours=15)
    assert await fulfill(context, GREET, channel="qq")
    assert len(sent) == 2 and "夜深" in sent[0] and "下午" in sent[1]


async def test_phone_greeting_prevents_a_second_greeting_after_handoff(db, rig):
    from clients.sync.replica import import_phone_history

    context, now, sent, _ = rig
    (db.path.parent / "owner-binding.json").write_text('{"world_id":"default","peer_id":42}', encoding="utf8")
    # Replica replay opens the standard snapshot name.
    if db.path.name != "mutsumi.db":
        db.backup_to(db.path.parent / "mutsumi.db")
        from app.memory.db import Database

        context.memory.db = Database(db.path.parent / "mutsumi.db")
    try:
        event = {"id": "reply-21c9abcd-0281-4d3b-a2f7-78bd1a28450b", "state": "done",
                 "body": {"role": "assistant", "scene": "remote", "text": "……你来了。",
                          "at": int(now.timestamp()), "source": "recurring_agreement",
                          "routine": "greet", "routine_day": now.date().isoformat()}}
        import_phone_history(db.path.parent, [event])
        import_phone_history(db.path.parent, [event])
        assert not await fulfill(context, GREET, channel="qq")
        assert not sent
        rows = context.memory.db.query("SELECT meta_json FROM messages WHERE role='assistant'")
        assert len(rows) == 1 and json.loads(rows[0]["meta_json"])["routine"] == "greet"
    finally:
        if context.memory.db is not db:
            context.memory.db.close()
