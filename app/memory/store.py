"""记忆仓储：消息、情景、事实、固定记忆、检索索引。"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from app.core.logging import get_logger
from app.memory import text as T
from app.memory.db import Database
from app.memory.nouns import ensure_builtin_nouns
from app.memory.packet import link_new_packet, new_packet_key
from app.memory.usage import ensure_usage_columns

log = get_logger("memory.store")

DEFAULT_WORLD = "default"


def delivery_metadata(raw: str) -> dict[str, str]:
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    if not isinstance(value, dict):
        return {}
    return {key: value[key] for key in ("actual_channel", "requested_channel", "delivery_status", "fallback_reason", "channel_reason",
                                       "scene", "presence", "action", "event_id")
            if isinstance(value.get(key), str)}


# --------------------------------------------------------------------- 数据结构


@dataclass(slots=True)
class StoredMessage:
    id: int
    role: str
    content: str
    name: str
    iso: str
    epoch: float
    delivery: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class Episode:
    id: int
    day: str
    time_of_day: str
    title: str
    summary: str
    user_state: str
    mutsumi_state: str
    emotion: str
    importance: float
    tags: list[str]
    created_at: str
    hit_count: int = 0
    # 归档标记必须带出来：前端要拿它区分「已归档」，而且保存时会把整行回传。
    # 早先不返回这个字段，前端只能当 false —— 用户改个错字保存，归档就被悄悄取消。
    archived: bool = False
    # ---- memory packet（v2） ----
    packet_key: str = ""
    thoughts: str = ""
    event_elements: dict[str, Any] = field(default_factory=dict)
    location: str = ""
    people: list[str] = field(default_factory=list)
    compression_level: int = 0
    time_prev_id: int | None = None
    time_next_id: int | None = None
    content_links: list[int] = field(default_factory=list)
    raw_archive_ref: str = ""
    quotes: list[str] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)
    sensory: str = ""
    pinned: bool = False
    lock_reason: str = ""
    locked_at: str = ""
    retrieved_count: int = 0
    injected_count: int = 0
    used_count: int = 0
    last_retrieved_at: str = ""
    last_injected_at: str = ""
    last_used_at: str = ""
    source: str = ""


@dataclass(slots=True)
class Fact:
    id: int
    text: str
    importance: float
    tags: list[str]
    created_at: str
    source_episode_id: int | None = None
    pinned: bool = False
    archived: bool = False
    hit_count: int = 0


# --------------------------------------------------------------------- 工具


def _tags_to_json(tags: list[str] | None) -> str:
    return json.dumps(list(tags or []), ensure_ascii=False)


def _tags_from_json(raw: str | None) -> list[str]:
    try:
        value = json.loads(raw or "[]")
    except ValueError:
        return []
    return [str(item) for item in value] if isinstance(value, list) else []


def _index_text(text: str, tags: list[str] | None) -> str:
    """建索引用的文本：正文 + 标签。

    标签（例如「用餐时间」「来源:若叶睦」）本身承载语义，必须可检索，
    但又不该混进正文里显示——所以只在建索引时拼接。
    """
    if not tags:
        return text
    return f"{text} {' '.join(str(tag) for tag in tags)}"


def vec_to_blob(vector: list[float] | np.ndarray | None) -> bytes | None:
    if vector is None:
        return None
    array = np.asarray(vector, dtype=np.float32)
    if array.size == 0:
        return None
    return array.tobytes()


def blob_to_vec(blob: bytes | None) -> np.ndarray | None:
    if not blob:
        return None
    return np.frombuffer(blob, dtype=np.float32)


# --------------------------------------------------------------------- 仓储


class MemoryStore:
    def __init__(self, db: Database, world_id: str = DEFAULT_WORLD) -> None:
        self.db = db
        self.world_id = world_id
        self.owner_conversation: str | None = None
        try:
            ensure_usage_columns(db)
            ensure_builtin_nouns(db, world_id)
        except Exception:  # noqa: BLE001 - 旧库/只读测试不应阻断启动
            log.warning("补充记忆使用指标/专名失败", exc_info=True)

    # ============================================================ 原始对话
    def add_message(
        self,
        conversation_id: str,
        role: str,
        content: str,
        *,
        name: str = "",
        is_proactive: bool = False,
        onebot_msg_id: int | None = None,
        meta: dict[str, Any] | None = None,
    ) -> int:
        iso, epoch = Database.stamp()
        cursor = self.db.execute(
            "INSERT INTO messages"
            "(world_id, conversation_id, role, content, name, iso, epoch, is_proactive,"
            " onebot_msg_id, consolidated, meta_json)"
            " VALUES(?,?,?,?,?,?,?,?,?,0,?)",
            (
                self.world_id,
                conversation_id,
                role,
                content,
                name,
                iso,
                epoch,
                1 if is_proactive else 0,
                onebot_msg_id,
                json.dumps(meta or {}, ensure_ascii=False),
            ),
        )
        return int(cursor.lastrowid or 0)

    def message_scope(self, conversation_id: str) -> tuple[str, tuple[str, ...]]:
        if conversation_id and conversation_id == self.owner_conversation:
            return "conversation_id = ?", (conversation_id,)
        return "world_id = ? AND conversation_id = ?", (self.world_id, conversation_id)

    def recent_messages(self, conversation_id: str, limit: int = 20, *, before_id: int | None = None) -> list[StoredMessage]:
        scope, args = self.message_scope(conversation_id)
        if before_id is not None:
            scope += " AND id < ?"
            args = (*args, before_id)
        rows = self.db.query(
            "SELECT id, role, content, name, iso, epoch, meta_json FROM messages"
            f" WHERE {scope} ORDER BY id DESC LIMIT ?", (*args, limit),
        )
        return [
            StoredMessage(
                id=row["id"],
                role=row["role"],
                content=row["content"],
                name=row["name"],
                iso=row["iso"],
                epoch=row["epoch"],
                delivery=delivery_metadata(row["meta_json"]),
            )
            for row in reversed(rows)
        ]

    def last_message_epoch(self, conversation_id: str, role: str = "user") -> float | None:
        scope, args = self.message_scope(conversation_id)
        value = self.db.scalar(
            f"SELECT MAX(epoch) FROM messages WHERE {scope} AND role = ?", (*args, role),
        )
        return float(value) if value else None

    def most_recent_conversation(self) -> str | None:
        """最近有往来的会话。主动消息需要知道该发给谁。"""
        row = self.db.query_one(
            "SELECT conversation_id FROM messages WHERE world_id = ?"
            " AND conversation_id LIKE 'private:%' AND role = 'user'"
            " ORDER BY id DESC LIMIT 1",
            (self.world_id,),
        )
        return str(row["conversation_id"]) if row else None

    def unconsolidated_messages(self, limit: int = 60) -> list[StoredMessage]:
        rows = self.db.query(
            "SELECT id, role, content, name, iso, epoch, meta_json FROM messages"
            " WHERE world_id = ? AND consolidated = 0 AND role IN ('user','assistant')"
            " ORDER BY id ASC LIMIT ?",
            (self.world_id, limit),
        )
        return [
            StoredMessage(row["id"], row["role"], row["content"], row["name"], row["iso"], row["epoch"], delivery_metadata(row["meta_json"]))
            for row in rows
        ]

    def mark_consolidated(self, message_ids: list[int]) -> None:
        if not message_ids:
            return
        placeholders = ",".join("?" * len(message_ids))
        self.db.execute(
            f"UPDATE messages SET consolidated = 1 WHERE id IN ({placeholders})",
            message_ids,
        )

    def prune_messages(self, *, keep_days: int = 120, keep_per_conversation: int = 4000) -> int:
        """把久远的原始消息裁掉——它们已经被归纳成 episode 了。

        只裁「已归纳」的，未归纳的一律保留：归纳流程不能丢原料。
        """
        from app.memory.archive import verify_raw_archive

        _, epoch = Database.stamp()
        cutoff = epoch - keep_days * 86400
        batches = self.db.query(
            "SELECT DISTINCT b.* FROM consolidation_batches b JOIN archive_coverage c ON c.batch_id=b.batch_id"
            " JOIN messages m ON m.id=c.message_id WHERE b.world_id=? AND b.status='complete'"
            " AND m.consolidated=1 AND m.epoch<? AND b.episode_id IS NOT NULL",
            (self.world_id, cutoff),
        )
        removed = 0
        for batch in batches:
            try:
                rows = verify_raw_archive(self.db.path.parent, batch["archive_ref"], digest=batch["archive_hash"])
                covered = {int(row["id"]): row for row in rows}
            except (OSError, ValueError, EOFError, KeyError):
                log.warning("归档不可验证，保留原文 batch=%s", batch["batch_id"])
                continue
            source = self.db.query(
                "SELECT m.* FROM messages m JOIN archive_coverage c ON c.message_id=m.id"
                " WHERE c.batch_id=? AND m.world_id=? AND m.consolidated=1 AND m.epoch<?",
                (batch["batch_id"], self.world_id, cutoff),
            )
            if not self.db.query_one("SELECT id FROM episodes WHERE id=? AND world_id=?",
                                     (batch["episode_id"], self.world_id)):
                continue
            with self.db.write():
                for row in source:
                    saved = covered.get(int(row["id"]))
                    if saved and saved["content"] == row["content"] and saved["role"] == row["role"]:
                        removed += self.db.execute("DELETE FROM messages WHERE id=?", (row["id"],)).rowcount
        return removed

    # ============================================================ 情景记忆
    def add_episode(
        self,
        *,
        day: str,
        time_of_day: str,
        title: str,
        summary: str,
        user_state: str = "",
        mutsumi_state: str = "",
        emotion: str = "",
        importance: float = 0.5,
        tags: list[str] | None = None,
        source: str = "compression",
        embedding: list[float] | None = None,
        packet_key: str = "",
        thoughts: str = "",
        event_elements: dict[str, Any] | None = None,
        location: str = "",
        people: list[str] | None = None,
        compression_level: int = 0,
        raw_archive_ref: str = "",
        quotes: list[str] | None = None,
        unresolved: list[str] | None = None,
        sensory: str = "",
        pinned: bool = False,
    ) -> int:
        iso, _ = Database.stamp()
        key = packet_key or new_packet_key(iso)
        cursor = self.db.execute(
            "INSERT INTO episodes"
            "(world_id, day, time_of_day, title, summary, user_state, mutsumi_state, emotion,"
            " importance, tags_json, source, created_at, embedding, packet_key, thoughts,"
            " event_elements, location, people_json, compression_level, raw_archive_ref,"
            " quotes_json, unresolved_json, sensory, pinned)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                self.world_id,
                day,
                time_of_day,
                T.normalize(title),
                T.normalize(summary),
                T.normalize(user_state),
                T.normalize(mutsumi_state),
                emotion,
                float(importance),
                _tags_to_json(tags),
                source,
                iso,
                vec_to_blob(embedding),
                key,
                T.truncate(T.normalize(thoughts), 500),
                json.dumps(event_elements or {}, ensure_ascii=False),
                T.truncate(T.normalize(location), 40),
                json.dumps(list(people or []), ensure_ascii=False),
                int(compression_level),
                raw_archive_ref,
                json.dumps(list(quotes or [])[:4], ensure_ascii=False),
                json.dumps(list(unresolved or [])[:2], ensure_ascii=False),
                T.truncate(T.normalize(sensory), 120),
                1 if pinned else 0,
            ),
        )
        episode_id = int(cursor.lastrowid or 0)
        # 结算包独立置顶，避免回滚时改动普通情景的双向时间链。
        if source != "main_arc_milestone":
            link_new_packet(self.db, self.world_id, episode_id)
        self._index("episode", episode_id, f"{title} {summary} {user_state} {' '.join(tags or [])}")
        from app.memory.graph import index_item

        index_item(self.db, self.world_id, "episode", episode_id)
        self.db.bump_revision()
        return episode_id

    def count_pinned(self) -> int:
        return int(
            self.db.scalar(
                "SELECT COUNT(*) FROM episodes WHERE world_id = ? AND pinned = 1"
                " AND archived = 0",
                (self.world_id,),
                default=0,
            )
            or 0
        )

    def recent_episodes(self, limit: int = 10, *, include_archived: bool = False) -> list[Episode]:
        clause = "" if include_archived else " AND archived = 0"
        rows = self.db.query(
            "SELECT * FROM episodes WHERE world_id = ?" + clause + " ORDER BY id DESC LIMIT ?",
            (self.world_id, limit),
        )
        return [self._row_to_episode(row) for row in rows]

    def get_episode(self, episode_id: int) -> Episode | None:
        row = self.db.query_one(
            "SELECT * FROM episodes WHERE id = ? AND world_id = ?", (episode_id, self.world_id)
        )
        return self._row_to_episode(row) if row else None

    def update_episode(self, episode_id: int, **fields: Any) -> None:
        allowed = {"title", "summary", "user_state", "mutsumi_state", "emotion", "importance", "archived", "tags", "thoughts"}
        updates = {key: value for key, value in fields.items() if key in allowed}
        if not updates:
            return
        assignments: list[str] = []
        params: list[Any] = []
        for key, value in updates.items():
            if key == "tags":
                assignments.append("tags_json = ?")
                params.append(_tags_to_json(value))
            elif key == "importance":
                # 和 add_fact 一样夹到 0..1：界面上手滑输个 3 会污染排序权重
                assignments.append("importance = ?")
                params.append(max(0.0, min(1.0, float(value))))
            elif key == "archived":
                assignments.append("archived = ?")
                params.append(1 if value else 0)
            elif key in ("title", "summary", "user_state", "mutsumi_state", "emotion", "thoughts"):
                # 长度上限与写入路径保持一致，避免 GUI 一改就把 prompt 撑爆
                limit = {"title": 60, "summary": 800, "thoughts": 1000}.get(key, 200)
                assignments.append(f"{key} = ?")
                params.append(T.truncate(T.normalize(str(value)), limit))
            else:
                assignments.append(f"{key} = ?")
                params.append(value)
        indexed = {"title", "summary", "tags", "user_state"} & updates.keys()
        before = self.get_episode(episode_id) if indexed else None
        reindex = bool(before and any(getattr(before, key) != updates[key] for key in indexed))
        if reindex:
            assignments.append("embedding = NULL")
        params.extend([episode_id, self.world_id])
        self.db.execute(
            f"UPDATE episodes SET {', '.join(assignments)} WHERE id = ? AND world_id = ?", params
        )
        if reindex:
            episode = self.get_episode(episode_id)
            if episode:
                self._index(
                    "episode",
                    episode_id,
                    f"{episode.title} {episode.summary} {episode.user_state} "
                    f"{' '.join(episode.tags)}",
                )
        if reindex or "archived" in updates:
            from app.memory.graph import index_item

            index_item(self.db, self.world_id, "episode", episode_id)
        self.db.bump_revision()

    def delete_episode(self, episode_id: int) -> bool:
        cursor = self.db.execute(
            "DELETE FROM episodes WHERE id = ? AND world_id = ?", (episode_id, self.world_id)
        )
        self._unindex("episode", episode_id)
        self.db.bump_revision()
        return bool(cursor.rowcount)

    @staticmethod
    def _row_to_episode(row: sqlite3.Row) -> Episode:
        def _json(raw: object, default: Any) -> Any:
            try:
                value = json.loads(str(raw or ""))
            except (TypeError, ValueError):
                return default
            return value if isinstance(value, type(default)) else default

        return Episode(
            id=row["id"],
            day=row["day"],
            source=row["source"],
            time_of_day=row["time_of_day"],
            title=row["title"],
            summary=row["summary"],
            user_state=row["user_state"],
            mutsumi_state=row["mutsumi_state"],
            emotion=row["emotion"],
            importance=float(row["importance"]),
            tags=_tags_from_json(row["tags_json"]),
            created_at=row["created_at"],
            hit_count=int(row["hit_count"]),
            archived=bool(row["archived"]),
            packet_key=str(row["packet_key"]),
            thoughts=str(row["thoughts"]),
            event_elements=_json(row["event_elements"], {}),
            location=str(row["location"]),
            people=_json(row["people_json"], []),
            compression_level=int(row["compression_level"]),
            time_prev_id=row["time_prev_id"],
            time_next_id=row["time_next_id"],
            content_links=[int(item) for item in _json(row["content_link_ids"], [])],
            raw_archive_ref=str(row["raw_archive_ref"]),
            quotes=_json(row["quotes_json"], []),
            unresolved=_json(row["unresolved_json"], []),
            sensory=str(row["sensory"]),
            pinned=bool(row["pinned"]),
            lock_reason=str(row["lock_reason"] or ""),
            locked_at=str(row["locked_at"] or ""),
            retrieved_count=int(row["retrieved_count"] or 0),
            injected_count=int(row["injected_count"] or 0),
            used_count=int(row["used_count"] or 0),
            last_retrieved_at=str(row["last_retrieved_at"] or ""),
            last_injected_at=str(row["last_injected_at"] or ""),
            last_used_at=str(row["last_used_at"] or ""),
        )

    # ================================================================ 事实库
    def add_fact(
        self, text: str, *, event_at=None, expires_at=None, valid_from=None, canonical_slot="", **kwargs
    ) -> tuple[int, bool]:
        from app.memory.temporal import epoch, revise, visible_for_prompt

        with self.db.write():
            key, created = self._add_fact(text, **kwargs)
            if not key:
                return key, created
            row = self.db.query_one("SELECT * FROM facts WHERE id=?", (key,))
            changes = {}
            if created or not visible_for_prompt(row, epoch()):
                changes.update(
                    valid_from=epoch(valid_from) if valid_from is not None or not created else None,
                    valid_until=None,
                    retracted_at=None,
                    invalidated_reason="",
                    archived=0,
                    superseded_by=None,
                    event_at=event_at,
                    expires_at=expires_at,
                    temporal_scope="stable",
                )
                if kwargs.get("source_episode_id"):
                    changes["source_episode_id"] = kwargs["source_episode_id"]
            if canonical_slot:
                changes["canonical_slot"] = canonical_slot
            revise(
                self.db,
                "fact",
                key,
                changes,
                new=created,
                reason="assert",
                source=dict(
                    episode_id=kwargs.get("source_episode_id"), type=kwargs.get("source", "compression")
                ),
            )
            if not created:
                self.db.bump_revision()
            return key, created

    def _add_fact(
        self,
        text: str,
        *,
        importance: float = 0.5,
        tags: list[str] | None = None,
        source_episode_id: int | None = None,
        source: str = "compression",
        embedding: list[float] | None = None,
        pinned: bool = False,
    ) -> tuple[int, bool]:
        """返回 (fact_id, 是否新建)。重复事实会被指纹拦下并只做强化。"""
        cleaned = T.normalize(text)
        if not cleaned:
            return 0, False

        fingerprint = T.fingerprint(cleaned)
        iso, _ = Database.stamp()

        existing = self.db.query_one(
            "SELECT id, importance FROM facts WHERE world_id = ? AND fingerprint = ?",
            (self.world_id, fingerprint),
        )
        if existing is not None:
            # 重复出现 = 强化：重要度取较大值并略微上浮。
            #
            # 顺手把「这次带来、上次没有」的字段补上（embedding / tags / 来源情景）：
            # 桌宠导入的那几百条事实当年没算向量，之后再被归纳到同一句时，
            # 旧实现只更新 importance，向量永远补不进来——而回填任务只补 NULL，
            # 补不进去的那批就一直靠词法检索。
            fact_id = int(existing["id"])
            boosted = min(1.0, max(float(existing["importance"]), importance) + 0.05)
            tags_json = _tags_to_json(tags) if tags else None
            self.db.execute(
                "UPDATE facts SET importance = ?,"
                " tags_json = CASE WHEN (tags_json IS NULL OR tags_json IN ('', '[]'))"
                "                   AND ? IS NOT NULL THEN ? ELSE tags_json END,"
                " source_episode_id = COALESCE(source_episode_id, ?),"
                " embedding = COALESCE(embedding, ?)"
                " WHERE id = ?",
                (
                    boosted,
                    tags_json,
                    tags_json,
                    source_episode_id,
                    vec_to_blob(embedding),
                    fact_id,
                ),
            )
            if tags:
                self._index("fact", fact_id, _index_text(cleaned, tags))
            return fact_id, False

        try:
            cursor = self.db.execute(
                "INSERT INTO facts"
                "(world_id, text, importance, tags_json, source_episode_id, source, created_at,"
                " hit_count, archived, pinned, fingerprint, embedding)"
                " VALUES(?,?,?,?,?,?,?,0,0,?,?,?)",
                (
                    self.world_id,
                    cleaned,
                    float(importance),
                    _tags_to_json(tags),
                    source_episode_id,
                    source,
                    iso,
                    1 if pinned else 0,
                    fingerprint,
                    vec_to_blob(embedding),
                ),
            )
        except sqlite3.IntegrityError:
            # 「先查再插」之间的竞态：桌宠同步跑在 worker 线程里，和事件循环共用
            # 同一个数据库连接。两个线程同时碰到同一句新事实时，先查都查不到、
            # 后插的那个会撞 UNIQUE(world_id, fingerprint)，整轮同步直接 error。
            # 这里退化成「已经存在」即可。
            row = self.db.query_one(
                "SELECT id FROM facts WHERE world_id = ? AND fingerprint = ?",
                (self.world_id, fingerprint),
            )
            if row is None:
                raise
            return int(row["id"]), False
        fact_id = int(cursor.lastrowid or 0)
        self._index("fact", fact_id, _index_text(cleaned, tags))
        self.db.bump_revision()
        return fact_id, True

    def get_fact(self, fact_id: int) -> Fact | None:
        row = self.db.query_one(
            "SELECT * FROM facts WHERE id = ? AND world_id = ?", (fact_id, self.world_id)
        )
        return self._row_to_fact(row) if row else None

    def facts(
        self,
        *,
        limit: int = 50,
        offset: int = 0,
        search: str = "",
        include_archived: bool = False,
        pinned_only: bool = False,
        order: str = "recent",
    ) -> list[Fact]:
        clauses = ["world_id = ?"]
        params: list[Any] = [self.world_id]
        if not include_archived:
            clauses.append("archived = 0")
        if pinned_only:
            clauses.append("pinned = 1")
        if search:
            clauses.append("text LIKE ?")
            params.append(f"%{search}%")

        order_sql = {
            "recent": "created_at DESC, id DESC",
            "importance": "importance DESC, id DESC",
            "oldest": "created_at ASC, id ASC",
        }.get(order, "created_at DESC, id DESC")

        params.extend([limit, offset])
        rows = self.db.query(
            f"SELECT * FROM facts WHERE {' AND '.join(clauses)} ORDER BY {order_sql} LIMIT ? OFFSET ?",
            params,
        )
        return [self._row_to_fact(row) for row in rows]

    def count_facts(
        self, *, include_archived: bool = False, search: str = "", pinned_only: bool = False
    ) -> int:
        clauses = ["world_id = ?"]
        params: list[Any] = [self.world_id]
        if not include_archived:
            clauses.append("archived = 0")
        if pinned_only:
            clauses.append("pinned = 1")
        if search:
            clauses.append("text LIKE ?")
            params.append(f"%{search}%")
        return int(self.db.scalar(f"SELECT COUNT(*) FROM facts WHERE {' AND '.join(clauses)}", params, default=0))

    def update_fact(self, fact_id: int, **fields: Any) -> bool:
        from app.memory.temporal import revise

        with self.db.write():
            temporal = {
                k: v
                for k, v in fields.items()
                if k
                in {
                    "valid_from",
                    "valid_until",
                    "retracted_at",
                    "superseded_by",
                    "invalidated_reason",
                    "expires_at",
                    "event_at",
                }
            }
            changed = self._update_fact(fact_id, **fields)
            if (changed or temporal) and self.get_fact(fact_id):
                revise(self.db, "fact", fact_id, temporal, reason="manual")
                if not changed:
                    self.db.bump_revision()
                return True
            return False

    def _update_fact(self, fact_id: int, **fields: Any) -> bool:
        allowed = {"text", "importance", "archived", "pinned", "tags"}
        updates = {key: value for key, value in fields.items() if key in allowed}
        if not updates:
            return False
        assignments: list[str] = []
        params: list[Any] = []
        reindex = False
        for key, value in updates.items():
            if key == "tags":
                assignments.append("tags_json = ?")
                params.append(_tags_to_json(value))
            elif key == "pinned":
                assignments.append("pinned = ?")
                params.append(1 if value else 0)
            elif key == "archived":
                assignments.append("archived = ?")
                params.append(1 if value else 0)
            elif key == "importance":
                assignments.append("importance = ?")
                params.append(max(0.0, min(1.0, float(value))))
            elif key == "text":
                cleaned = T.normalize(str(value))
                assignments.extend(["text = ?", "fingerprint = ?"])
                params.extend([cleaned, T.fingerprint(cleaned)])
                reindex = True
        if reindex:
            assignments.append("embedding = NULL")
        params.extend([fact_id, self.world_id])
        try:
            cursor = self.db.execute(
                f"UPDATE facts SET {', '.join(assignments)} WHERE id = ? AND world_id = ?", params
            )
        except sqlite3.IntegrityError as exc:
            # facts 上有 UNIQUE(world_id, fingerprint)：把正文改成与另一条完全相同时
            # 会直接撞唯一键。接口层会把异常变成 500，界面上只看到「保存失败」。
            # 这是一次正常的用户操作，给一句能看懂的话比抛数据库错误有用。
            if reindex:
                raise ValueError("已经有内容完全相同的一条事实了，改个别说法或先删掉那条") from exc
            raise
        if reindex:
            fact = self.get_fact(fact_id)
            if fact:
                self._index("fact", fact_id, _index_text(fact.text, fact.tags))
        self.db.bump_revision()
        return bool(cursor.rowcount)

    def delete_fact(self, fact_id: int) -> bool:
        cursor = self.db.execute("DELETE FROM facts WHERE id = ? AND world_id = ?", (fact_id, self.world_id))
        self._unindex("fact", fact_id)
        self.db.bump_revision()
        return bool(cursor.rowcount)

    @staticmethod
    def _row_to_fact(row: sqlite3.Row) -> Fact:
        return Fact(
            id=row["id"],
            text=row["text"],
            importance=float(row["importance"]),
            tags=_tags_from_json(row["tags_json"]),
            created_at=row["created_at"],
            source_episode_id=row["source_episode_id"],
            pinned=bool(row["pinned"]),
            archived=bool(row["archived"]),
            hit_count=int(row["hit_count"]),
        )

    # ============================================================== 固定记忆
    def pinned(self) -> list[dict[str, Any]]:
        rows = self.db.query(
            "SELECT id, title, body, priority, created_at, updated_at FROM pinned"
            " WHERE world_id = ? ORDER BY priority DESC, id ASC",
            (self.world_id,),
        )
        return [dict(row) for row in rows]

    def add_pinned(self, title: str, body: str, *, priority: int = 100) -> int:
        iso, _ = Database.stamp()
        cursor = self.db.execute(
            "INSERT INTO pinned(world_id, title, body, priority, created_at, updated_at)"
            " VALUES(?,?,?,?,?,?)",
            (self.world_id, title.strip(), body.strip(), priority, iso, iso),
        )
        self.db.bump_revision()
        return int(cursor.lastrowid or 0)

    def update_pinned(self, pinned_id: int, **fields: Any) -> bool:
        allowed = {"title", "body", "priority"}
        updates = {key: value for key, value in fields.items() if key in allowed}
        if not updates:
            return False
        iso, _ = Database.stamp()
        assignments = ", ".join(f"{key} = ?" for key in updates)
        params: list[Any] = list(updates.values())
        params.extend([iso, pinned_id, self.world_id])
        cursor = self.db.execute(
            f"UPDATE pinned SET {assignments}, updated_at = ? WHERE id = ? AND world_id = ?", params
        )
        self.db.bump_revision()
        return bool(cursor.rowcount)

    def delete_pinned(self, pinned_id: int) -> bool:
        cursor = self.db.execute("DELETE FROM pinned WHERE id = ? AND world_id = ?", (pinned_id, self.world_id))
        self.db.bump_revision()
        return bool(cursor.rowcount)

    # ================================================================ 命中统计
    def record_hits(self, kind: str, ids: list[int]) -> None:
        if not ids:
            return
        table = {"fact": "facts", "episode": "episodes"}.get(kind)
        if table is None:
            return
        iso, _ = Database.stamp()
        placeholders = ",".join("?" * len(ids))
        extra = ", retrieved_count = retrieved_count + 1, last_retrieved_at = ?" if table == "episodes" else ""
        params = [iso]
        if extra:
            params.append(iso)
        self.db.execute(
            f"UPDATE {table} SET hit_count = hit_count + 1, last_hit_at = ?{extra}"
            f" WHERE id IN ({placeholders})",
            [*params, *ids],
        )

    def record_injected(self, kind: str, ids: list[int]) -> None:
        """真正进入 prompt 后再记注入；读取次数与注入次数分开。"""
        if not ids or kind != "episode":
            return
        iso, _ = Database.stamp()
        placeholders = ",".join("?" * len(ids))
        self.db.execute(
            "UPDATE episodes SET injected_count = injected_count + 1,"
            f" last_injected_at = ? WHERE id IN ({placeholders})",
            [iso, *ids],
        )

    # ============================================================== 检索索引
    def _index(self, kind: str, row_id: int, text: str) -> None:
        token_string = T.tokens(text)
        self._unindex(kind, row_id)
        if not token_string:
            return
        self.db.execute(
            "INSERT INTO search_fts(tokens, kind, row_id) VALUES(?,?,?)",
            (token_string, kind, row_id),
        )

    def _unindex(self, kind: str, row_id: int) -> None:
        self.db.execute("DELETE FROM search_fts WHERE kind = ? AND row_id = ?", (kind, row_id))

    def search(self, query: str, *, kind: str = "fact", limit: int = 60, days=None) -> list[tuple[int, float]]:
        """返回 (row_id, 归一化词法分)。分数越高越相关，范围约 0..1。"""
        expression = T.match_expression(query)
        if not expression:
            return self._like_search(query, kind=kind, limit=limit, days=days)

        try:
            # 索引表没有 world 列，所以**必须在 LIMIT 之前**按本分区过滤：
            # 否则别的分区命中一多，就能把本分区唯一的那条挤出前 N 名——
            # 表现是「她完全不记得这件事」，其实是检索结果被别的分区占满了。
            table = {"fact": "facts", "episode": "episodes"}.get(kind)
            if table is None:
                return []
            date_sql, dates = self._search_dates(kind, days)
            rows = self.db.query(
                "SELECT row_id, bm25(search_fts) AS rank FROM search_fts"
                " WHERE search_fts MATCH ? AND kind = ?"
                f" AND row_id IN (SELECT id FROM {table} WHERE world_id=? AND archived=0{date_sql})"
                " ORDER BY rank, row_id DESC LIMIT ?",
                (expression, kind, self.world_id, *dates, limit),
            )
        except sqlite3.OperationalError:
            log.debug("FTS 查询失败，退回 LIKE", exc_info=True)
            return self._like_search(query, kind=kind, limit=limit, days=days)

        if not rows:
            return []
        # bm25 越小越相关（负数）。映射到 0..1。
        ranks = [float(row["rank"]) for row in rows]
        worst = max(ranks)
        best = min(ranks)
        span = (worst - best) or 1.0
        return [(int(row["row_id"]), 1.0 - (float(row["rank"]) - best) / span) for row in rows]

    @staticmethod
    def _search_dates(kind, days):
        if not days:
            return "", ()
        column = (
            "day"
            if kind == "episode"
            else "coalesce(date(event_at,'unixepoch','+8 hours'),(SELECT nullif(day,'') FROM episodes e WHERE e.id=facts.source_episode_id AND e.world_id=facts.world_id),substr(created_at,1,10))"
        )
        return f" AND {column} BETWEEN ? AND ?", tuple(day.isoformat() for day in days)

    def _like_search(self, query: str, *, kind: str, limit: int, days=None) -> list[tuple[int, float]]:
        cleaned = T.normalize(query)
        if len(cleaned) < 1:
            return []
        # 各表可搜的列不一样：**episodes 没有 text 列**（正文是 title + summary）。
        # 这里以前对所有表都写 `text LIKE ?`，于是单字查询（FTS 无法分词时会走这条路）
        # 在情景分支直接 OperationalError；而检索层把异常吞成空结果，
        # 连固定记忆和画像都不再注入——「嗯」「雨」这种单字消息会让她的记忆整轮消失。
        columns = {"fact": ("text",), "episode": ("title", "summary")}.get(kind)
        if not columns:
            return []
        table = {"fact": "facts", "episode": "episodes"}[kind]
        where = " OR ".join(f"{column} LIKE ?" for column in columns)
        date_sql, dates = self._search_dates(kind, days)
        params: list[Any] = [self.world_id, *dates, *(f"%{cleaned}%" for _ in columns), limit]
        rows = self.db.query(
            f"SELECT id FROM {table} WHERE world_id=? AND archived=0{date_sql} AND ({where}) ORDER BY id DESC LIMIT ?",
            params,
        )
        return [(int(row["id"]), 0.6) for row in rows]

    def index_stats(self) -> int:
        return int(self.db.scalar("SELECT COUNT(*) FROM search_fts", default=0))

    # ============================================================= 主动消息记录
    def log_proactive(
        self,
        *,
        trigger: str,
        intent: str,
        decision: str,
        text: str = "",
        note: str = "",
    ) -> int:
        iso, epoch = Database.stamp()
        cursor = self.db.execute(
            "INSERT INTO proactive_log(world_id, iso, epoch, trigger, intent, decision, text, note)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (self.world_id, iso, epoch, trigger, intent, decision, text, note),
        )
        return int(cursor.lastrowid or 0)

    def recent_proactive(self, limit: int = 20, *, sent_only: bool = False) -> list[dict[str, Any]]:
        # 先过滤发送成功记录再取最近N条，避免冷却检定把实际发送记录挤出窗口。
        clause = " AND decision = 'sent'" if sent_only else ""
        rows = self.db.query(
            "SELECT * FROM proactive_log WHERE world_id = ?" + clause + " ORDER BY epoch DESC, id DESC LIMIT ?",
            (self.world_id, limit),
        )
        return [dict(row) for row in rows]

    def proactive_sent_today(self, day_start_epoch: float) -> int:
        """今天（**本地日界**）已经主动发出去几条。

        `day_start_epoch` 必须由调用方按配置时区算好（`Clock.day_start_epoch()`）。
        这个函数以前自己用 `epoch - epoch % 86400` 算日界，那是 **UTC** 的 0 点：
        在东八区等于本地 08:00，于是每天配额在早上八点被重置，凌晨发的还被算到前一天。
        时区是配置项，存储层不该假装自己是 UTC。
        """
        return int(
            self.db.scalar(
                "SELECT COUNT(*) FROM proactive_log WHERE world_id = ? AND decision = 'sent'"
                " AND trigger != '定时会话' AND epoch >= ?",
                (self.world_id, day_start_epoch),
                default=0,
            )
        )

    def proactive_streak(self, conversation_id: str = "") -> int:
        """「她已经主动开口、还没等到你重新开口」的条数。

        **规则（用户 2026-10-16 定）**：她主动发满 `proactive_max_unanswered`
        条就必须等玩家先开口；**回她的主动搭话不算「你开口」**。

        **为什么不用 `replied_within_min` 那套**：`mark_answered()` 在玩家说
        任何一句话时，会把最近 **3** 条未回复的主动消息**整批**标记成已回复
        （SQL 里写死 `LIMIT 3`）。玩家只要回一句，积压的计数就被清零，于是
        「连发 N 条没人理就闭嘴」这条判定永远不成立 —— 这正是用户报的现象。

        新实现直接看会话历史，不再依赖那个会被误清的标记：
        从最近一条往回走，数她带 `is_proactive` 的发言；
        走到「玩家的正常发言」就停 —— 即玩家的消息，且它的**前一条不是**
        她的主动搭话（那种情况只是在回她的搭话，不算重新开口，继续往回数）。
        """
        sql = "SELECT role, is_proactive FROM messages WHERE world_id = ?"
        params: tuple[Any, ...] = (self.world_id,)
        if conversation_id:
            sql += " AND conversation_id = ?"
            params = (self.world_id, conversation_id)
        # 只看最近一段就够：真要数出 2 条，走不到这么远
        sql += " ORDER BY epoch DESC, id DESC LIMIT 80"
        rows = self.db.query(sql, params)

        streak = 0
        for index, row in enumerate(rows):
            if row["role"] == "user":
                older = rows[index + 1] if index + 1 < len(rows) else None
                replied_to_proactive = bool(
                    older is not None
                    and older["role"] == "assistant"
                    and older["is_proactive"]
                )
                if replied_to_proactive:
                    continue
                break
            if row["role"] == "assistant" and row["is_proactive"]:
                streak += 1
        return streak

    def consecutive_unanswered_proactive(self) -> int:
        """按 `replied_within_min` 统计的未回复条数。

        **已不再作为闭嘴判定依据**（见 `proactive_streak`）——这个标记会被
        `mark_answered()` 整批清掉，拿它当判据会导致判定永不成立。
        保留它是因为它仍是一个有用的观测指标（平均多久被回应）。
        """
        rows = self.db.query(
            "SELECT decision, replied_within_min FROM proactive_log"
            " WHERE world_id = ? AND decision = 'sent' ORDER BY epoch DESC LIMIT 5",
            (self.world_id,),
        )
        count = 0
        for row in rows:
            if row["replied_within_min"] is None:
                count += 1
            else:
                break
        return count

    # ================================================================ 设置 KV
    def get_setting(self, key: str, default: str | None = None) -> str | None:
        row = self.db.query_one("SELECT value FROM settings WHERE key = ?", (key,))
        return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        iso, _ = Database.stamp()
        self.db.execute(
            "INSERT INTO settings(key, value, updated_at) VALUES(?,?,?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            (key, value, iso),
        )

    def all_settings(self) -> dict[str, str]:
        return {row["key"]: row["value"] for row in self.db.query("SELECT key, value FROM settings")}
