"""记忆包迁移：结构、回填、建链、校验、回滚。

这些测试全部在**临时库**上跑，不碰 `data/mutsumi.db`。
重点是两件事：迁移后数据逐字节没变；出错能退回旧结构。
"""

from __future__ import annotations

import gzip
import sqlite3
from pathlib import Path

from app.memory.db import Database
from app.memory.migrate import (
    PACKET_COLUMNS,
    apply_migration,
    backup_database,
    build_content_links,
    build_time_chain,
    restore_database,
    snapshot,
    table_columns,
    verify_migration,
)

OLD_SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE episodes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    world_id TEXT NOT NULL DEFAULT 'default',
    day TEXT NOT NULL,
    time_of_day TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    user_state TEXT NOT NULL DEFAULT '',
    mutsumi_state TEXT NOT NULL DEFAULT '',
    emotion TEXT NOT NULL DEFAULT '',
    importance REAL NOT NULL DEFAULT 0.5,
    tags_json TEXT NOT NULL DEFAULT '[]',
    source TEXT NOT NULL DEFAULT 'compression',
    created_at TEXT NOT NULL,
    last_hit_at TEXT,
    hit_count INTEGER NOT NULL DEFAULT 0,
    archived INTEGER NOT NULL DEFAULT 0,
    pinned INTEGER NOT NULL DEFAULT 0,
    embedding BLOB
);
"""

ROWS = [
    # world, day, title, summary, tags, importance, created_at
    ("w_a", "2026-08-01", "旧事一", "他说他想学吉他", '["吉他","约定"]', 0.6, "2026-08-01T10:00:00"),
    ("w_a", "2026-08-02", "旧事二", "我陪他挑了琴弦", '["吉他","琴弦"]', 0.5, "2026-08-02T11:00:00"),
    ("w_a", "2026-09-01", "旧事三", "他说要去音乐会", '["音乐会","约定"]', 0.8, "2026-09-01T20:00:00"),
    ("w_b", "2026-09-02", "群里的另一件事", "群里聊到黄瓜", '["黄瓜","群"]', 0.4, "2026-09-02T21:00:00"),
]


def _make_old_db(path: Path) -> None:
    raw = sqlite3.connect(path)
    try:
        raw.executescript(OLD_SCHEMA)
        raw.execute("INSERT INTO meta(key, value) VALUES('schema_version', '1')")
        for world, day, title, summary, tags, importance, created_at in ROWS:
            raw.execute(
                "INSERT INTO episodes(world_id, day, title, summary, tags_json, importance,"
                " created_at, hit_count) VALUES(?,?,?,?,?,?,?,?)",
                (world, day, title, summary, tags, importance, created_at, 1),
            )
        raw.commit()
    finally:
        raw.close()


def _open(path: Path) -> Database:
    return Database(path)


class TestSchemaAdd:
    def test_dry_run_does_not_touch_the_table(self, tmp_path: Path) -> None:
        path = tmp_path / "old.db"
        _make_old_db(path)
        db = _open(path)
        try:
            report = apply_migration(db, dry_run=True)
            assert report.dry_run is True
            assert report.rows == len(ROWS)
            assert "packet_key" not in table_columns(db)
            assert db.get_meta("schema_version") == "1"
        finally:
            db.close()

    def test_apply_adds_columns_and_keys(self, tmp_path: Path) -> None:
        path = tmp_path / "old.db"
        _make_old_db(path)
        db = _open(path)
        try:
            before = snapshot(db)
            report = apply_migration(db)

            columns = table_columns(db)
            assert set(PACKET_COLUMNS) <= columns
            assert len(report.added_columns) == len(PACKET_COLUMNS)
            assert report.rows == len(ROWS)
            assert db.get_meta("schema_version") == "2"

            keys = [row["packet_key"] for row in db.query("SELECT packet_key FROM episodes")]
            assert all(keys)
            assert len(keys) == len(set(keys))

            verify = verify_migration(db, expected=before)
            assert verify.ok, verify.summary_line()
        finally:
            db.close()


class TestChains:
    def test_time_chain_is_per_world_and_ordered(self, tmp_path: Path) -> None:
        path = tmp_path / "old.db"
        _make_old_db(path)
        db = _open(path)
        try:
            apply_migration(db)
            rows = db.query(
                "SELECT id, time_prev_id, time_next_id FROM episodes"
                " WHERE world_id = 'w_a' ORDER BY created_at, id"
            )
            ids = [int(row["id"]) for row in rows]
            assert rows[0]["time_prev_id"] is None
            assert rows[-1]["time_next_id"] is None
            for index, row in enumerate(rows):
                assert row["time_prev_id"] == (ids[index - 1] if index else None)
                assert row["time_next_id"] == (ids[index + 1] if index + 1 < len(ids) else None)

            other = db.query_one(
                "SELECT time_prev_id, time_next_id FROM episodes WHERE world_id = 'w_b'"
            )
            assert other is not None
            assert other["time_prev_id"] is None and other["time_next_id"] is None
        finally:
            db.close()

    def test_content_links_are_bidirectional_and_world_scoped(self, tmp_path: Path) -> None:
        path = tmp_path / "old.db"
        _make_old_db(path)
        db = _open(path)
        try:
            apply_migration(db)
            links = {
                int(row["id"]): (row["world_id"], row["content_link_ids"])
                for row in db.query("SELECT id, world_id, content_link_ids FROM episodes")
            }
            for row_id, (world, raw) in links.items():
                for other in __import__("json").loads(raw):
                    assert links[int(other)][0] == world, "内容链串到了别的分区"
                    assert row_id in __import__("json").loads(links[int(other)][1])
        finally:
            db.close()

    def test_build_is_idempotent(self, tmp_path: Path) -> None:
        path = tmp_path / "old.db"
        _make_old_db(path)
        db = _open(path)
        try:
            apply_migration(db)
            keys = [row["packet_key"] for row in db.query("SELECT packet_key FROM episodes")]
            links = [
                row["content_link_ids"]
                for row in db.query("SELECT content_link_ids FROM episodes ORDER BY id")
            ]
            chains = [
                (row["time_prev_id"], row["time_next_id"])
                for row in db.query("SELECT time_prev_id, time_next_id FROM episodes ORDER BY id")
            ]

            again = apply_migration(db)

            assert again.added_columns == []
            assert [row["packet_key"] for row in db.query("SELECT packet_key FROM episodes")] == keys
            assert [
                row["content_link_ids"]
                for row in db.query("SELECT content_link_ids FROM episodes ORDER BY id")
            ] == links
            assert [
                (row["time_prev_id"], row["time_next_id"])
                for row in db.query("SELECT time_prev_id, time_next_id FROM episodes ORDER BY id")
            ] == chains
            assert again.chained == 0 and again.linked == 0
        finally:
            db.close()

    def test_direct_helpers_do_not_cross_worlds(self, tmp_path: Path) -> None:
        path = tmp_path / "old.db"
        _make_old_db(path)
        db = _open(path)
        try:
            apply_migration(db)
            # w_b 只有一条，不应该有邻居；再跑一次也不该被 w_a 的标签拉过去
            assert build_time_chain(db, "w_b") == 0
            assert build_content_links(db, "w_b") == 0
        finally:
            db.close()


class TestVerifyAndRollback:
    def test_verify_catches_broken_chain(self, tmp_path: Path) -> None:
        path = tmp_path / "old.db"
        _make_old_db(path)
        db = _open(path)
        try:
            apply_migration(db)
            db.execute("UPDATE episodes SET time_next_id = NULL WHERE id = 1")
            report = verify_migration(db)
            assert not report.ok
            assert any(check.name == "time_chain" and not check.ok for check in report.checks)
        finally:
            db.close()

    def test_verify_catches_missing_key(self, tmp_path: Path) -> None:
        path = tmp_path / "old.db"
        _make_old_db(path)
        db = _open(path)
        try:
            apply_migration(db)
            db.execute("UPDATE episodes SET packet_key = '' WHERE id = 2")
            report = verify_migration(db)
            assert not report.ok
            assert any(check.name == "packet_key" and not check.ok for check in report.checks)
        finally:
            db.close()

    def test_backup_restore_returns_to_old_schema(self, tmp_path: Path) -> None:
        path = tmp_path / "old.db"
        _make_old_db(path)
        db = _open(path)
        backup = tmp_path / "pre-migration.db.gz"
        try:
            backup_database(db, backup)
            assert backup.exists()
            with gzip.open(backup, "rb") as handle:
                assert handle.read(16) == b"SQLite format 3\x00"

            apply_migration(db)
            assert "packet_key" in table_columns(db)
            db.close()

            restore_database(path, backup)
            restored = _open(path)
            try:
                assert "packet_key" not in table_columns(restored)
                assert restored.get_meta("schema_version") == "1"
                assert int(restored.scalar("SELECT COUNT(*) FROM episodes", default=0) or 0) == len(ROWS)
            finally:
                restored.close()
        finally:
            db.close()
