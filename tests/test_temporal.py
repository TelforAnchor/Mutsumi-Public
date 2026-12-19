"""时间连续性：刚说去玩时，不要马上追问完成。"""

from __future__ import annotations

from datetime import datetime, timedelta

from app.llm.temporal import (
    activity_prompt_line,
    current_activity,
    detect_activity,
    record_user_activity,
)
from app.memory.store import MemoryStore


def test_detect_common_activity() -> None:
    assert detect_activity("我去玩一会儿") == ("玩", 120)
    assert detect_activity("先去吃饭了") == ("吃饭", 45)
    assert detect_activity("晚安，去睡了") == ("睡觉", 480)
    assert detect_activity("今天天气不错") is None


def test_activity_prompt_blocks_immediate_completion_question(store: MemoryStore) -> None:
    now = datetime.now().astimezone()
    record_user_activity(
        store.db, store.world_id, "private:1", "我出去玩了", now=now
    )
    activity = current_activity(
        store.db, store.world_id, "private:1", now=now + timedelta(minutes=3)
    )
    line = activity_prompt_line(activity, now=now + timedelta(minutes=3))

    assert activity is not None
    assert activity.activity == "玩"
    assert "不要马上问" in line
    assert "玩完了吗" in line


def test_return_words_clear_activity(store: MemoryStore) -> None:
    now = datetime.now().astimezone()
    record_user_activity(store.db, store.world_id, "private:1", "我去玩了", now=now)
    record_user_activity(store.db, store.world_id, "private:1", "我回来了", now=now)
    assert current_activity(store.db, store.world_id, "private:1", now=now) is None
