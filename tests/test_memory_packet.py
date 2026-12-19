"""记忆包写入路径：packet 字段、时间链、内容链、原始冷库。"""

from __future__ import annotations

from pathlib import Path

from app.memory.archive import read_raw_archive, write_raw_archive
from app.memory.db import Database
from app.memory.store import MemoryStore, StoredMessage


def _add(store: MemoryStore, *, title: str, tags: list[str], **extra: object) -> int:
    return store.add_episode(
        day="2026-10-20",
        time_of_day="晚上",
        title=title,
        summary=f"{title} 的摘要",
        tags=tags,
        **extra,  # type: ignore[arg-type]
    )


class TestPacketFields:
    def test_all_fields_are_persisted(self, store: MemoryStore) -> None:
        episode_id = _add(
            store,
            title="黄瓜开了第一朵花",
            tags=["黄瓜", "阳台"],
            thoughts="想拍给他看，又觉得太小题大做。",
            event_elements={
                "time": "2026-10-20 傍晚",
                "location": "阳台",
                "people": ["玩家", "若叶睦"],
                "keywords": ["黄瓜", "开花"],
            },
            location="阳台",
            quotes=["你看，开花了", "……嗯，比我想的早两天"],
            unresolved=["他说明天想看成片"],
            sensory="泥土是湿的，玻璃上有雾",
            pinned=True,
        )

        episode = store.get_episode(episode_id)
        assert episode is not None
        assert episode.packet_key.startswith("pkt_")
        assert episode.thoughts.startswith("想拍给他看")
        assert episode.event_elements["keywords"] == ["黄瓜", "开花"]
        assert episode.location == "阳台"
        assert episode.quotes == ["你看，开花了", "……嗯，比我想的早两天"]
        assert episode.unresolved == ["他说明天想看成片"]
        assert episode.sensory.startswith("泥土")
        assert episode.pinned is True
        assert episode.compression_level == 0

    def test_packet_key_is_unique(self, store: MemoryStore) -> None:
        keys = {_add(store, title=f"第{i}条", tags=[]) for i in range(5)}
        rows = store.db.query("SELECT packet_key FROM episodes")
        assert len({row["packet_key"] for row in rows}) == len(keys)


class TestChains:
    def test_time_chain_links_forward_and_backward(self, store: MemoryStore) -> None:
        first = _add(store, title="第一件", tags=[])
        second = _add(store, title="第二件", tags=[])

        a = store.get_episode(first)
        b = store.get_episode(second)
        assert a is not None and b is not None
        assert a.time_next_id == second
        assert b.time_prev_id == first
        assert a.time_prev_id is None
        assert b.time_next_id is None

    def test_content_links_are_bidirectional(self, store: MemoryStore) -> None:
        first = _add(store, title="聊吉他", tags=["吉他", "练习"])
        second = _add(store, title="又聊吉他", tags=["吉他", "新曲"])

        a = store.get_episode(first)
        b = store.get_episode(second)
        assert a is not None and b is not None
        assert second in a.content_links
        assert first in b.content_links

    def test_no_tags_means_no_content_links(self, store: MemoryStore) -> None:
        first = _add(store, title="无标签一", tags=[])
        _add(store, title="无标签二", tags=[])
        episode = store.get_episode(first)
        assert episode is not None
        assert episode.content_links == []

    def test_other_world_is_not_linked(self, db: Database) -> None:
        w1 = MemoryStore(db, "w_one")
        w2 = MemoryStore(db, "w_two")
        a = w1.add_episode(day="2026-10-20", time_of_day="", title="A", summary="A", tags=["黄瓜"])
        b = w2.add_episode(day="2026-10-20", time_of_day="", title="B", summary="B", tags=["黄瓜"])

        ea = w1.get_episode(a)
        eb = w2.get_episode(b)
        assert ea is not None and eb is not None
        assert ea.content_links == []
        assert eb.content_links == []
        assert ea.time_next_id is None


class TestArchive:
    def _messages(self) -> list[StoredMessage]:
        return [
            StoredMessage(id=1, role="user", content="黄瓜开花了吗", name="小林", iso="2026-10-20T20:00:00", epoch=1.0),
            StoredMessage(id=2, role="assistant", content="……开了。", name="若叶睦", iso="2026-10-20T20:00:05", epoch=2.0),
        ]

    def test_write_and_read_roundtrip(self, tmp_path: Path) -> None:
        ref = write_raw_archive(tmp_path, "private_1", self._messages())
        assert ref.startswith("archives/")
        assert (tmp_path / ref).exists()

        rows = read_raw_archive(tmp_path, ref)
        assert [row["content"] for row in rows] == ["黄瓜开花了吗", "……开了。"]
        assert rows[0]["name"] == "小林"

    def test_bad_reference_returns_empty(self, tmp_path: Path) -> None:
        assert read_raw_archive(tmp_path, "archives/nope.jsonl.gz") == []
        assert read_raw_archive(tmp_path, "") == []

    def test_world_id_is_sanitised(self, tmp_path: Path) -> None:
        ref = write_raw_archive(tmp_path, "private/../../evil", self._messages())
        assert ".." not in ref
        assert (tmp_path / ref).exists()
