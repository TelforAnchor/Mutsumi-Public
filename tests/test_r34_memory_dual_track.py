"""日期、同日话题、置顶保护与双轨切段。"""

from datetime import timedelta

import pytest
from test_recollection import CONVERSATION, NOW, episode, memory

from app.companion.recollection import recollect
from app.memory.consolidate import select_consolidation_segment
from app.memory.store import StoredMessage


def messages(*minutes):
    result = []
    for n, minute in enumerate(minutes):
        at = NOW + timedelta(minutes=minute)
        result.append(
            StoredMessage(n + 1, "assistant" if n % 2 else "user", "测试", "", at.isoformat(), at.timestamp())
        )
    return result


def select(rows, idle=0, **kwargs):
    return select_consolidation_segment(rows, min_messages=8, now_epoch=rows[-1].epoch + idle * 60, **kwargs)


def test_count_window_idle_and_fragment_boundaries():
    fast = messages(*range(8))
    assert select(fast) == fast
    rows = messages(0, 3, 9, 18, 20, 22, 24, 27, 31)
    assert select(rows) == rows[:5]
    assert select(rows, window_minutes=15, time_min_messages=3) == rows[:3]
    short = messages(0, 2, 3, 6)
    assert not select(short, idle=29)
    assert select(short, idle=30) == short
    assert select(short, idle=10, idle_minutes=10) == short
    for row in short:
        row.role = "assistant"
    assert not select(short, idle=180)
    assert select(short, force=True) == short
    for size in (1, 2, 3):
        assert not select(messages(*range(size)), idle=300)
    assert len(select(messages(0, 1, 241, 242))) == 2
    assert len(select(messages(0, 1, 480, 481))) == 2


async def test_dates_filter_both_sources_and_overview(db, store, profile, state):
    stack = memory(db, store, profile, state)
    eid = episode(store, day="2026-12-09", title="购入琴弦", summary="我们选了蓝色琴弦。")
    fid, _ = store.add_fact("琴弦是蓝色的", source_episode_id=eid)
    db.execute("UPDATE facts SET created_at='2026-12-09T13:02:01+08:00' WHERE id=?", (fid,))
    other, _ = store.add_fact("琴弦是红色的", pinned=True)
    db.execute("UPDATE facts SET created_at='2026-12-08T12:00:00' WHERE id=?", (other,))
    found = await recollect(stack, "昨天聊到了什么？", now=NOW, conversation=CONVERSATION)
    assert found.refs == [{"kind": "episode", "id": eid}, {"kind": "fact", "id": fid}]
    assert "红色" not in found.prompt()


@pytest.mark.parametrize("first,second", [("吉他", "花盆"), ("花盆", "吉他")])
async def test_day_topic_switch(db, store, profile, state, first, second):
    stack = memory(db, store, profile, state)
    ids = {}
    for subject in ("吉他", "花盆"):
        eid = episode(store, day="2026-12-09", title=subject, summary=f"提到了{subject}的颜色。")
        fid, _ = store.add_fact(f"玩家挑选了{subject}", source_episode_id=eid)
        db.execute("UPDATE facts SET created_at='2026-12-09 12:00:00' WHERE id=?", (fid,))
        ids[subject] = eid, fid
    found = await recollect(stack, f"昨天说的{first}呢", now=NOW, conversation=CONVERSATION)
    assert found.anchor_ids == [ids[first][0]]
    assert first in found.prompt() and second not in found.prompt()
    swapped = await recollect(
        stack, f"那{second}呢", now=NOW, conversation=CONVERSATION, anchors=found.anchor_ids
    )
    assert swapped.refs == [{"kind": "episode", "id": ids[second][0]}, {"kind": "fact", "id": ids[second][1]}]
    assert first not in swapped.prompt()


@pytest.mark.parametrize("source,pinned", [("main_arc_milestone", False), ("compression", True)])
async def test_milestone_outside_recent_pool(db, store, profile, state, source, pinned):
    stack = memory(db, store, profile, state)
    key = episode(
        store, day="2026-01-01", title="特别的日子", summary="一起搬家", source=source, pinned=pinned
    )
    for i in range(151):
        episode(store, day="2026-12-08", title="闲聊", summary=f"散步 {i}")
    db.execute("UPDATE episodes SET hit_count=200, created_at='2025-01-01' WHERE id<>?", (key,))
    newest = episode(store, day="2026-12-10", title="闲聊", summary="散步到车站")
    result = await stack.retriever.retrieve("散步", episode_limit=2)
    # R50 protects retention without pushing unrelated milestones into a walk.
    assert key not in {item.id for item in result.episodes}
    assert newest in {item.id for item in result.episodes}
    direct = await stack.retriever.retrieve("一起搬家", episode_limit=1)
    assert [item.id for item in direct.episodes] == [key]


async def test_pending_honors_clock_batch_cap_and_partition_settings(tmp_path, db):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from app.config import Settings
    from app.core.clock import Clock
    from app.llm.client import ChatResult
    from app.memory.stack import build

    settings = Settings(
        _env_file=None,
        data_dir=tmp_path,
        consolidation_idle_minutes=10,
        consolidation_window_minutes=12,
        consolidation_time_min_messages=3,
        consolidate_batch_size=4,
    )
    clock = Clock(settings.timezone, settings.sleep_start, settings.sleep_end)
    clock.now = lambda: NOW
    models = SimpleNamespace(
        is_available=lambda name: name == "summarize",
        chat=AsyncMock(return_value=ChatResult(text='{"episode":{"title":"测试","summary":"练琴"}}')),
    )
    root = build(settings=settings, clock=clock, models=models, db=db)
    stack = root.for_world("other")
    assert root.consolidator.window_minutes == stack.consolidator.window_minutes == 12
    for m in messages(-15, -12, -10):
        key = stack.store.add_message(CONVERSATION, m.role, m.content)
        db.execute("UPDATE messages SET epoch=?,iso=? WHERE id=?", (m.epoch, m.iso, key))
    report = await stack.consolidator.consolidate_pending()
    assert report.ok and report.messages_consumed == 3
    for m in messages(-6, -5, -4, -3, -2, -1):
        key = stack.store.add_message(CONVERSATION, m.role, m.content)
        db.execute("UPDATE messages SET epoch=?,iso=? WHERE id=?", (m.epoch, m.iso, key))
    assert not await stack.consolidator.consolidate_pending()
    assert (await stack.consolidator.consolidate_pending(force=True)).messages_consumed == 4
    assert len(stack.store.unconsolidated_messages()) == 2
