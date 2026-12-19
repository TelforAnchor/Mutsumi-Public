"""记忆包（memory packet）升级：把 `episodes` 原地扩成可链式检索的包。

设计约束（见 `docs/plans/DEEPENING_MEMORY_AND_LIFE.md` §4）：

- **只加列**，不删列、不改类型、不重命名——旧代码读新库不受影响；
- **幂等**：重复执行不会重复加列，也不会覆盖已经建好的链；
- **可回滚**：迁移前由 CLI 做数据库备份，恢复走 `restore_database`。

这里只做"结构 + 链"的升级，不改归档/检索逻辑（那是后续阶段）。
"""

from __future__ import annotations

import gzip
import hashlib
import json
import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from app.core.logging import get_logger
from app.memory.db import Database

log = get_logger("memory.migrate")

SCHEMA_VERSION = "2"

# 新列：名字 → ALTER 片段。顺序固定，方便报告与测试比对。
PACKET_COLUMNS: dict[str, str] = {
    "packet_key": "TEXT NOT NULL DEFAULT ''",
    "thoughts": "TEXT NOT NULL DEFAULT ''",
    "event_elements": "TEXT NOT NULL DEFAULT '{}'",
    "location": "TEXT NOT NULL DEFAULT ''",
    "people_json": "TEXT NOT NULL DEFAULT '[]'",
    "compression_level": "INTEGER NOT NULL DEFAULT 0",
    "time_prev_id": "INTEGER",
    "time_next_id": "INTEGER",
    "content_link_ids": "TEXT NOT NULL DEFAULT '[]'",
    "raw_archive_ref": "TEXT NOT NULL DEFAULT ''",
    # L2 细节（有需要才展开；平时不进 prompt）
    "quotes_json": "TEXT NOT NULL DEFAULT '[]'",
    "unresolved_json": "TEXT NOT NULL DEFAULT '[]'",
    "sensory": "TEXT NOT NULL DEFAULT ''",
    "retrieved_count": "INTEGER NOT NULL DEFAULT 0",
    "injected_count": "INTEGER NOT NULL DEFAULT 0",
    "used_count": "INTEGER NOT NULL DEFAULT 0",
    "last_retrieved_at": "TEXT",
    "last_injected_at": "TEXT",
    "last_used_at": "TEXT",
    "lock_reason": "TEXT NOT NULL DEFAULT ''",
    "locked_at": "TEXT",
}

PACKET_INDEXES: tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS idx_episodes_chain ON episodes(world_id, created_at, id)",
    "CREATE INDEX IF NOT EXISTS idx_episodes_level"
    " ON episodes(world_id, compression_level, importance DESC)",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_episodes_packet_key"
    " ON episodes(packet_key) WHERE packet_key <> ''",
)

DEFAULT_PEOPLE = ["用户", "若叶睦"]

# 生活/情绪惯性所需的 state 列（同样只加不改）
STATE_COLUMNS: dict[str, str] = {
    "sub_mood": "TEXT NOT NULL DEFAULT ''",
    "tension_level": "INTEGER NOT NULL DEFAULT 25",
    "intensity": "INTEGER NOT NULL DEFAULT 60",
    "remaining_turns": "INTEGER NOT NULL DEFAULT 0",
    "half_life_minutes": "INTEGER NOT NULL DEFAULT 180",
    "mood_reason": "TEXT NOT NULL DEFAULT ''",
    "mood_updated_at": "TEXT NOT NULL DEFAULT ''",
    "location": "TEXT NOT NULL DEFAULT ''",
    "is_free": "INTEGER NOT NULL DEFAULT 1",
    "reply_delay_mult": "REAL NOT NULL DEFAULT 1.0",
    "slot_key": "TEXT NOT NULL DEFAULT ''",
}


@dataclass
class MigrationReport:
    dry_run: bool = False
    added_columns: list[str] = field(default_factory=list)
    missing_columns: list[str] = field(default_factory=list)
    rows: int = 0
    keyed: int = 0
    state_columns: list[str] = field(default_factory=list)
    chained: int = 0
    linked: int = 0
    worlds: int = 0
    elapsed_ms: int = 0

    def summary_line(self) -> str:
        mode = "演练" if self.dry_run else "已迁移"
        columns = self.missing_columns if self.dry_run else self.added_columns
        label = "需加列" if self.dry_run else "加列"
        return (
            f"{mode}：{self.rows} 条情景 / {self.worlds} 个分区｜"
            f"{label} {len(columns)}+{len(self.state_columns)}｜补 key {self.keyed}｜"
            f"建链 {self.chained}｜内容链 {self.linked}｜{self.elapsed_ms}ms"
        )


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""


@dataclass
class VerifyReport:
    checks: list[Check] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(item.ok for item in self.checks)

    def summary_line(self) -> str:
        failed = [item for item in self.checks if not item.ok]
        if not failed:
            return f"全部 {len(self.checks)} 项检查通过"
        return "；".join(f"{item.name}: {item.detail or '失败'}" for item in failed)


# ---------------------------------------------------------------- 结构升级


def table_columns(db: Database, table: str = "episodes") -> set[str]:
    return {str(row["name"]) for row in db.query(f"PRAGMA table_info({table})")}


def missing_columns(db: Database) -> list[str]:
    present = table_columns(db)
    return [name for name in PACKET_COLUMNS if name not in present]


def missing_state_columns(db: Database) -> list[str]:
    present = table_columns(db, "state")
    return [name for name in STATE_COLUMNS if name not in present]


def ensure_columns(db: Database, *, dry_run: bool = False) -> list[str]:
    """补齐缺失的列（并确保索引存在），返回**实际新增**的列名。"""
    todo = missing_columns(db)
    if dry_run:
        return []

    with db.write() as conn:
        for name in todo:
            conn.execute(f"ALTER TABLE episodes ADD COLUMN {name} {PACKET_COLUMNS[name]}")
        for name in missing_state_columns(db):
            conn.execute(f"ALTER TABLE state ADD COLUMN {name} {STATE_COLUMNS[name]}")
        # 索引每次都建（IF NOT EXISTS）：新库/已迁移库都要保证在
        for statement in PACKET_INDEXES:
            conn.execute(statement)
    if todo:
        log.info("episodes 已补列: %s", "、".join(todo))
    return todo


# ---------------------------------------------------------------- 回填


def _packet_key(created_at: str, row_id: int) -> str:
    stamp = (created_at or "").replace("-", "").replace(":", "").replace("T", "_")
    return f"pkt_{stamp[:15]}_{row_id:06d}"


def _load_tags(raw: Any) -> list[str]:
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if str(item).strip()][:20]


def _event_elements(day: str, tags: list[str]) -> str:
    return json.dumps(
        {"time": day, "location": "", "people": list(DEFAULT_PEOPLE), "keywords": tags},
        ensure_ascii=False,
    )


def _world_ids(db: Database) -> list[str]:
    """所有涉及到的分区：`worlds` 表 + `episodes` 里出现过的（兼容测试/半迁移库）。"""
    worlds = {str(row["world_id"]) for row in db.query("SELECT world_id FROM worlds")}
    worlds |= {str(row["world_id"]) for row in db.query("SELECT DISTINCT world_id FROM episodes")}
    return sorted(worlds)


def backfill_packets(db: Database, *, dry_run: bool = False) -> tuple[int, int]:
    """给旧行补 packet_key / 五要素 / 默认值。返回 (处理行数, 补 key 行数)。"""
    present = table_columns(db)
    rows = db.query(
        "SELECT id, world_id, day, created_at, tags_json FROM episodes ORDER BY id"
    )
    if "packet_key" in present:
        rows = db.query(
            "SELECT id, world_id, day, created_at, tags_json, packet_key, event_elements"
            " FROM episodes ORDER BY id"
        )
    if dry_run:
        keyed = len(rows)
        if "packet_key" in present:
            keyed = sum(1 for row in rows if not row["packet_key"])
        return len(rows), keyed

    keyed = 0
    with db.write() as conn:
        for row in rows:
            key = str(row["packet_key"]) if "packet_key" in present else ""
            if not key:
                key = _packet_key(str(row["created_at"]), int(row["id"]))
                conn.execute(
                    "UPDATE episodes SET packet_key = ? WHERE id = ?", (key, row["id"])
                )
                keyed += 1

            if "event_elements" in present and str(row["event_elements"] or "{}").strip() in (
                "",
                "{}",
            ):
                tags = _load_tags(row["tags_json"])
                conn.execute(
                    "UPDATE episodes SET event_elements = ?, people_json = ?"
                    " WHERE id = ? AND (event_elements = '{}' OR event_elements = '')",
                    (
                        _event_elements(str(row["day"]), tags),
                        json.dumps(DEFAULT_PEOPLE),
                        row["id"],
                    ),
                )
    return len(rows), keyed


def build_time_chain(db: Database, world_id: str, *, dry_run: bool = False) -> int:
    """按 (created_at, id) 串起时间链。返回被改写的行数。"""
    rows = db.query(
        "SELECT id, time_prev_id, time_next_id FROM episodes"
        " WHERE world_id = ? ORDER BY created_at, id",
        (world_id,),
    )
    ids = [int(row["id"]) for row in rows]
    changed = 0
    for index, row in enumerate(rows):
        prev_id = ids[index - 1] if index > 0 else None
        next_id = ids[index + 1] if index + 1 < len(ids) else None
        if row["time_prev_id"] != prev_id or row["time_next_id"] != next_id:
            changed += 1
            if not dry_run:
                db.execute(
                    "UPDATE episodes SET time_prev_id = ?, time_next_id = ? WHERE id = ?",
                    (prev_id, next_id, row["id"]),
                )
    return changed


def _existing_links(raw: Any) -> set[int]:
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return set()
    if not isinstance(value, list):
        return set()
    out: set[int] = set()
    for item in value:
        try:
            out.add(int(item))
        except (TypeError, ValueError):
            continue
    return out


def build_content_links(
    db: Database, world_id: str, *, top: int = 5, dry_run: bool = False
) -> int:
    """按标签重合度建双向内容链。返回被改写的行数（幂等）。"""
    rows = db.query(
        "SELECT id, tags_json, importance, content_link_ids FROM episodes"
        " WHERE world_id = ? AND archived = 0 ORDER BY id",
        (world_id,),
    )
    if len(rows) < 2:
        return 0

    tag_map: dict[str, list[int]] = {}
    links: dict[int, set[int]] = {}
    for row in rows:
        row_id = int(row["id"])
        links[row_id] = _existing_links(row["content_link_ids"])
        for tag in _load_tags(row["tags_json"]):
            tag_map.setdefault(tag, []).append(row_id)

    for row in rows:
        row_id = int(row["id"])
        shared: Counter[int] = Counter()
        for tag in _load_tags(row["tags_json"]):
            for other in tag_map.get(tag, ()):
                if other != row_id:
                    shared[other] += 1
        for other, _count in shared.most_common(top):
            links[row_id].add(other)
            links[other].add(row_id)

    changed = 0
    for row in rows:
        row_id = int(row["id"])
        desired = sorted(links[row_id])
        if _existing_links(row["content_link_ids"]) == set(desired):
            continue
        changed += 1
        if not dry_run:
            db.execute(
                "UPDATE episodes SET content_link_ids = ? WHERE id = ?",
                (json.dumps(desired), row_id),
            )
    return changed


def apply_migration(db: Database, *, dry_run: bool = False) -> MigrationReport:
    started = datetime.now()
    report = MigrationReport(dry_run=dry_run)
    report.missing_columns = missing_columns(db)
    report.state_columns = missing_state_columns(db) if dry_run else []
    report.added_columns = ensure_columns(db, dry_run=dry_run)
    if not dry_run:
        report.state_columns = [name for name in STATE_COLUMNS if name in table_columns(db, "state")]

    report.rows, report.keyed = backfill_packets(db, dry_run=dry_run)

    # 演练时列还没真正加上，链没法建；报告里如实写 0。
    has_chain_columns = not missing_columns(db) or not dry_run
    worlds = _world_ids(db)
    report.worlds = len(worlds)
    if has_chain_columns:
        for world_id in worlds:
            report.chained += build_time_chain(db, world_id, dry_run=dry_run)
            report.linked += build_content_links(db, world_id, dry_run=dry_run)

    if not dry_run:
        db.set_meta("schema_version", SCHEMA_VERSION)
        db.set_meta("migration_packets_at", datetime.now().isoformat(timespec="seconds"))
    report.elapsed_ms = int((datetime.now() - started).total_seconds() * 1000)
    log.info(report.summary_line())
    return report


# ---------------------------------------------------------------- 校验


def snapshot(db: Database) -> dict[str, Any]:
    """迁移前快照：计数 + 每条记忆的指纹，用于事后比对"一个字节都没丢"。"""
    counts = {
        table: int(db.scalar(f"SELECT COUNT(*) FROM {table}", default=0) or 0)
        for table in ("episodes", "facts", "claims", "candidates", "evidence", "pinned", "messages")
    }
    fingerprints: dict[str, str] = {}
    for row in db.query(
        "SELECT id, title, summary, importance, tags_json, hit_count, pinned FROM episodes"
    ):
        raw = "|".join(
            str(row[key])
            for key in ("id", "title", "summary", "importance", "tags_json", "hit_count", "pinned")
        )
        fingerprints[str(row["id"])] = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return {"counts": counts, "episodes": fingerprints}


def verify_migration(
    db: Database, *, expected: dict[str, Any] | None = None
) -> VerifyReport:
    report = VerifyReport()

    integrity = str(db.scalar("PRAGMA integrity_check", default="?") or "")
    report.checks.append(Check("integrity_check", integrity == "ok", integrity))

    missing = missing_columns(db)
    report.checks.append(Check("columns", not missing, "缺列: " + "、".join(missing)))

    missing_state = missing_state_columns(db)
    report.checks.append(
        Check("state_columns", not missing_state, "缺列: " + "、".join(missing_state))
    )

    version = db.get_meta("schema_version")
    report.checks.append(Check("schema_version", version == SCHEMA_VERSION, f"当前 {version}"))

    total = int(db.scalar("SELECT COUNT(*) FROM episodes", default=0) or 0)
    empty_keys = int(
        db.scalar("SELECT COUNT(*) FROM episodes WHERE packet_key = ''", default=0) or 0
    )
    report.checks.append(Check("packet_key", empty_keys == 0, f"{empty_keys}/{total} 条缺 key"))

    duplicate_keys = int(
        db.scalar(
            "SELECT COUNT(*) FROM ("
            " SELECT packet_key FROM episodes WHERE packet_key <> ''"
            " GROUP BY packet_key HAVING COUNT(*) > 1)",
            default=0,
        )
        or 0
    )
    report.checks.append(Check("packet_key_unique", duplicate_keys == 0, f"重复 {duplicate_keys}"))

    broken_chain = 0
    for world_id in _world_ids(db):
        rows = db.query(
            "SELECT id, time_prev_id, time_next_id FROM episodes"
            " WHERE world_id = ? ORDER BY created_at, id",
            (world_id,),
        )
        ids = [int(row["id"]) for row in rows]
        for index, row in enumerate(rows):
            prev_ok = row["time_prev_id"] == (ids[index - 1] if index > 0 else None)
            next_ok = row["time_next_id"] == (ids[index + 1] if index + 1 < len(ids) else None)
            if not (prev_ok and next_ok):
                broken_chain += 1
    report.checks.append(Check("time_chain", broken_chain == 0, f"断裂 {broken_chain}"))

    missing_links = 0
    for row in db.query("SELECT id, world_id, content_link_ids FROM episodes"):
        for other in _existing_links(row["content_link_ids"]):
            target = db.query_one(
                "SELECT content_link_ids FROM episodes WHERE id = ? AND world_id = ?",
                (other, row["world_id"]),
            )
            if target is None or int(row["id"]) not in _existing_links(target["content_link_ids"]):
                missing_links += 1
    report.checks.append(Check("content_links", missing_links == 0, f"单向/悬空 {missing_links}"))

    if expected is not None:
        before = expected.get("counts", {})
        for table, count in before.items():
            now = int(db.scalar(f"SELECT COUNT(*) FROM {table}", default=0) or 0)
            report.checks.append(
                Check(f"count:{table}", now == int(count), f"迁移前 {count} / 现在 {now}")
            )
        changed = []
        for row in db.query(
            "SELECT id, title, summary, importance, tags_json, hit_count, pinned FROM episodes"
        ):
            raw = "|".join(
                str(row[key])
                for key in ("id", "title", "summary", "importance", "tags_json", "hit_count", "pinned")
            )
            digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
            old = (expected.get("episodes") or {}).get(str(row["id"]))
            if old is not None and old != digest:
                changed.append(str(row["id"]))
        report.checks.append(
            Check("episodes_unchanged", not changed, "内容变化: " + "、".join(changed[:5]))
        )
    return report


# ---------------------------------------------------------------- 备份/恢复


def backup_database(db: Database, target: Path) -> Path:
    """备份到 `.db.gz`（内容与现有备份格式一致）。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    raw = target.with_suffix("") if target.suffix == ".gz" else target
    db.backup_to(raw)
    with raw.open("rb") as source, gzip.open(target, "wb") as sink:
        sink.write(source.read())
    raw.unlink(missing_ok=True)
    return target


def _looks_like_sqlite(path: Path) -> bool:
    with path.open("rb") as handle:
        return handle.read(16) == b"SQLite format 3\x00"


def restore_database(db_path: Path, backup: Path) -> None:
    """把 `.db.gz` 备份恢复到 `db_path`。

    **调用方必须先停掉 bot**（否则连接还开着）。恢复前会清掉 `-wal/-shm`，
    避免旧 WAL 把刚恢复的数据再覆盖回去。
    """
    import shutil
    import tempfile

    backup = Path(backup)
    if not backup.exists():
        raise FileNotFoundError(f"备份不存在: {backup}")

    with tempfile.TemporaryDirectory() as tmp:
        staging = Path(tmp) / "restore.db"
        if backup.suffix == ".gz":
            with gzip.open(backup, "rb") as source, staging.open("wb") as sink:
                shutil.copyfileobj(source, sink)
        else:
            shutil.copy2(backup, staging)

        if not _looks_like_sqlite(staging):
            raise ValueError(f"不是有效的 SQLite 备份: {backup}")

        target = Path(db_path)
        for suffix in ("-wal", "-shm"):
            Path(str(target) + suffix).unlink(missing_ok=True)

        source = sqlite3.connect(staging)
        destination = sqlite3.connect(target)
        try:
            source.backup(destination)
            destination.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            destination.close()
            source.close()
    log.warning("已从备份恢复数据库: %s -> %s", backup, db_path)


_R39_TABLES = {
    "revisions": "world_id TEXT NOT NULL, kind TEXT NOT NULL, item_id TEXT NOT NULL, revision INTEGER NOT NULL, recorded_at INTEGER NOT NULL, retracted_at INTEGER, valid_from INTEGER, valid_until INTEGER, snapshot_json TEXT NOT NULL DEFAULT '{}', batch_id TEXT NOT NULL DEFAULT '', reason TEXT NOT NULL DEFAULT ''",
    "sources": "world_id TEXT NOT NULL, kind TEXT NOT NULL, item_id TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1, conversation_id TEXT NOT NULL DEFAULT '', message_id INTEGER, episode_id INTEGER, receipt_id TEXT NOT NULL DEFAULT '', quote TEXT NOT NULL DEFAULT '', source_hash TEXT NOT NULL DEFAULT '', source_type TEXT NOT NULL DEFAULT 'user_message'",
    "batches": "batch_id TEXT PRIMARY KEY, world_id TEXT NOT NULL, operation TEXT NOT NULL, rule_version TEXT NOT NULL DEFAULT 'r39.1', input_hash TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'preview', created_at INTEGER NOT NULL, applied_at INTEGER, before_json TEXT NOT NULL DEFAULT '[]', after_json TEXT NOT NULL DEFAULT '[]', rollback_of TEXT NOT NULL DEFAULT ''",
    "entities": "world_id TEXT NOT NULL, entity_type TEXT NOT NULL, canonical_name TEXT NOT NULL, aliases_json TEXT NOT NULL DEFAULT '[]', document_frequency INTEGER NOT NULL DEFAULT 1, revision INTEGER NOT NULL DEFAULT 1, UNIQUE(world_id, entity_type, canonical_name)",
    "edges": "world_id TEXT NOT NULL, src_kind TEXT NOT NULL, src_id TEXT NOT NULL, dst_kind TEXT NOT NULL, dst_id TEXT NOT NULL, relation TEXT NOT NULL, weight REAL NOT NULL DEFAULT 1.0, valid_from INTEGER, valid_until INTEGER, source_id INTEGER, revision INTEGER NOT NULL DEFAULT 1, retired_at INTEGER",
}


def ensure_r39_schema(db: Database) -> None:
    from app.memory.temporal import epoch

    with db.write() as conn:
        for table, stamp in [("claims", "first_seen"), ("facts", "created_at")]:
            existing = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
            cols = dict.fromkeys(
                ["canonical_slot", "subject_key", "context_key", "temporal_scope", "invalidated_reason"],
                "TEXT NOT NULL DEFAULT ''",
            )
            cols.update(
                dict.fromkeys(
                    ["valid_from", "valid_until", "event_at", "expires_at", "recorded_at", "retracted_at"],
                    "INTEGER",
                )
            )
            cols["revision"] = "INTEGER NOT NULL DEFAULT 1"
            if table == "facts":
                cols["superseded_by"] = "INTEGER"
            for col, decl in cols.items():
                if col not in existing:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
            for key, value in conn.execute(f"SELECT id,{stamp} FROM {table} WHERE recorded_at IS NULL"):
                try:
                    ts = epoch(datetime.fromisoformat(value))
                except (ValueError, TypeError, OverflowError, OSError):
                    continue
                conn.execute(f"UPDATE {table} SET recorded_at=? WHERE id=?", (ts, key))
        for name, decl in _R39_TABLES.items():
            pk = "" if name == "batches" else "id INTEGER PRIMARY KEY AUTOINCREMENT,"
            conn.execute(f"CREATE TABLE IF NOT EXISTS memory_{name} ({pk}{decl})")
        for name, expr in {
            "claims_canonical": "claims(world_id,canonical_slot,persona_scope,status)",
            "facts_temporal": "facts(world_id,event_at,expires_at)",
            "mem_rev_item": "memory_revisions(world_id,kind,item_id,revision)",
            "mem_src_item": "memory_sources(world_id,kind,item_id,revision)",
            "mem_edges_src": "memory_edges(world_id,src_kind,src_id,retired_at)",
            "mem_edges_dst": "memory_edges(world_id,dst_kind,dst_id,retired_at)",
            "mem_edges_src_id": "memory_edges(source_id)",
        }.items():
            conn.execute(f"CREATE INDEX IF NOT EXISTS idx_{name} ON {expr}")
        if {"people_json", "event_elements"} <= {r[1] for r in conn.execute("pragma table_info(episodes)")}:
            conn.execute("""UPDATE episodes SET people_json=json_extract(event_elements,'$.people')
                WHERE people_json='[]' AND CASE WHEN json_valid(event_elements)
                THEN json_array_length(event_elements,'$.people')>0 ELSE 0 END""")


def ensure_r40_schema(db: Database) -> None:
    """新建和升级复用同一段 DDL，逐条执行以保留调用方事务。"""
    from app.memory.db import SCHEMA_PATH

    ddl = SCHEMA_PATH.read_text("utf8").split("-- BEGIN R40")[1].split("-- END R40")[0]
    with db.write() as conn:
        for statement in ddl.split(";"):
            if statement.strip():
                conn.execute(statement)


def ensure_r41_feedback_schema(db: Database) -> None:
    """R41 聊天反馈表与索引；幂等，旧库启动时自动补齐。"""
    from app.memory.db import SCHEMA_PATH

    ddl = SCHEMA_PATH.read_text("utf8").split("-- BEGIN R41_FEEDBACK")[1].split("-- END R41_FEEDBACK")[0]
    with db.write() as conn:
        for statement in ddl.split(";"):
            if statement.strip():
                conn.execute(statement)
