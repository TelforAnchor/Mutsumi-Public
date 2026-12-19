"""接入控制：记忆分区、会话对象、分对象额度。

三件事在这一层合起来回答用户最关心的几个问题：

  · **谁能用这个机器人？**   → `contacts` 表。不在里面 = 不回应。
  · **不同对象会不会串记忆？** → 每个对象指向一个 `world_id`；不同分区之间的
    事实、情景、画像、状态**完全隔离**。默认一人一个分区。
  · **每个人能用多少？**     → `quota_usage` 记每日用量，`contacts` 存各自上限。

设计上刻意让「白名单」也落库而不是留在 `.env`：用户要在图形界面里随时改，
而且改完要立即生效——环境变量做不到这一点。
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Literal

from app.core.logging import get_logger
from app.memory.db import Database

log = get_logger("memory.contacts")

Kind = Literal["private", "group"]

DEFAULT_WORLD = "default"

# 额度为 0 时回退到全局设置
INHERIT = 0
PROACTIVE_INHERIT = -1


def contact_key(kind: str, peer_id: int) -> str:
    """会话标识。和 IncomingMessage.conversation_id 保持一致。"""
    return f"{kind}:{peer_id}"


def new_world_id(kind: str, peer_id: int) -> str:
    return f"{kind}_{peer_id}"


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


@dataclass
class World:
    world_id: str
    name: str
    kind: str = "private"
    description: str = ""
    is_legacy: bool = False
    archived: bool = False
    created_at: str = ""
    updated_at: str = ""
    # 统计（不在表里，查询时填）
    facts: int = 0
    episodes: int = 0
    claims: int = 0
    messages: int = 0
    last_active_at: str = ""


@dataclass
class Contact:
    kind: str
    peer_id: int
    world_id: str
    display_name: str = ""
    enabled: bool = True
    note: str = ""
    daily_reply_limit: int = INHERIT
    daily_token_limit: int = INHERIT
    proactive_override: int = PROACTIVE_INHERIT
    proactive_daily_max: int = 0
    first_seen_at: str = ""
    last_active_at: str = ""
    created_at: str = ""
    updated_at: str = ""
    id: int = 0

    @property
    def key(self) -> str:
        return contact_key(self.kind, self.peer_id)

    @property
    def label(self) -> str:
        return self.display_name or f"{'群' if self.kind == 'group' else ''}{self.peer_id}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "peerId": self.peer_id,
            "key": self.key,
            "worldId": self.world_id,
            "displayName": self.display_name,
            "label": self.label,
            "enabled": self.enabled,
            "note": self.note,
            "dailyReplyLimit": self.daily_reply_limit,
            "dailyTokenLimit": self.daily_token_limit,
            "proactiveOverride": self.proactive_override,
            "proactiveDailyMax": self.proactive_daily_max,
            "firstSeenAt": self.first_seen_at,
            "lastActiveAt": self.last_active_at,
            "createdAt": self.created_at,
            "updatedAt": self.updated_at,
        }


@dataclass
class QuotaUsage:
    day: str = ""
    replies: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    blocked_count: int = 0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    def to_dict(self) -> dict[str, Any]:
        return {
            "day": self.day,
            "replies": self.replies,
            "promptTokens": self.prompt_tokens,
            "completionTokens": self.completion_tokens,
            "totalTokens": self.total_tokens,
            "blockedCount": self.blocked_count,
        }


@dataclass
class AccessVerdict:
    """一次准入判定。blocked 为真时绝不回复。"""

    allowed: bool
    reason: str = ""
    detail: str = ""
    contact: Contact | None = None
    world_id: str = DEFAULT_WORLD
    # 额度还剩多少（未配置上限时是 None）
    reply_remaining: int | None = None
    token_remaining: int | None = None

    @property
    def blocked(self) -> bool:
        return not self.allowed


class ContactStore:
    """分区与会话对象的读写。"""

    def __init__(self, db: Database) -> None:
        self.db = db

    # ================================================================ 初始化
    def ensure_default_world(self) -> None:
        """保证「默认分区」存在。

        已导入的桌宠记忆都在这个分区里（world_id = 'default'），所以它必须
        一直在，且要在界面上标出来——否则用户会以为那 626 条事实丢了。
        """
        existing = self.db.query_one("SELECT world_id FROM worlds WHERE world_id = ?", (DEFAULT_WORLD,))
        if existing:
            return
        has_data = int(
            self.db.scalar("SELECT COUNT(*) FROM facts WHERE world_id = ?", (DEFAULT_WORLD,), default=0)
        )
        now = _now()
        self.db.execute(
            "INSERT INTO worlds(world_id, name, kind, description, is_legacy, archived, created_at, updated_at)"
            " VALUES(?,?,?,?,?,0,?,?)",
            (
                DEFAULT_WORLD,
                "默认分区" + ("（已导入的历史记忆）" if has_data else ""),
                "shared" if has_data else "private",
                "迁移过来的独立记忆。可以把它指定给某个对象，让『她』一开始就记得你们之间的事。"
                if has_data
                else "尚未使用的默认分区。",
                1 if has_data else 0,
                now,
                now,
            ),
        )
        log.info("已创建默认记忆分区（含历史记忆: %s）", bool(has_data))

    # ================================================================= 分区
    def import_legacy_whitelist(
        self, users: list[int], groups: list[int], *, force: bool = False
    ) -> dict[str, list[str]]:
        """把「设置」页里那串扁平白名单一次性迁进 contacts。

        老的 `.env` 白名单没有记忆分区、没有额度、没有停用开关，所以必须落库。
        但迁移只做一次：`meta` 里留标记，否则用户在界面上把谁删了，
        下次重启又会被配置文件里的旧号码加回来——那才是真正的坑。

        `force=True` 是界面上的「重新导入」按钮，用户明确要求时才重跑。
        """
        flag = "legacy_whitelist_imported"
        if not force and self.db.query_one("SELECT key FROM meta WHERE key = ?", (flag,)):
            return {"added": [], "skipped": [], "imported": ["already"]}
        if not users and not groups:
            # 还没填过就当没迁过，以后填了还能自动生效
            return {"added": [], "skipped": [], "imported": []}

        added: list[str] = []
        skipped: list[str] = []
        for kind, ids in (("private", users), ("group", groups)):
            for peer_id in ids:
                if self.get(kind, peer_id) is not None:
                    skipped.append(f"{kind}:{peer_id}")
                    continue
                try:
                    self.add(kind=kind, peer_id=peer_id)  # type: ignore[arg-type]
                except ValueError:
                    skipped.append(f"{kind}:{peer_id}")
                else:
                    added.append(f"{kind}:{peer_id}")

        self.db.execute(
            "INSERT INTO meta(key, value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (flag, _now()),
        )
        if added:
            log.info("已把旧版白名单迁入接入控制: 新增 %d 个对象", len(added))
        return {"added": added, "skipped": skipped, "imported": []}

    def worlds(self, *, include_archived: bool = False, with_stats: bool = True) -> list[World]:
        clause = "" if include_archived else " WHERE archived = 0"
        rows = self.db.query(f"SELECT * FROM worlds{clause} ORDER BY is_legacy DESC, created_at ASC")
        worlds = [self._row_to_world(row) for row in rows]
        if with_stats:
            for world in worlds:
                self._fill_stats(world)
        return worlds

    def get_world(self, world_id: str) -> World | None:
        row = self.db.query_one("SELECT * FROM worlds WHERE world_id = ?", (world_id,))
        if row is None:
            return None
        world = self._row_to_world(row)
        self._fill_stats(world)
        return world

    def create_world(
        self, *, name: str, kind: str = "private", description: str = "", world_id: str = ""
    ) -> World:
        """新建分区。

        允许显式指定 `world_id`——给对象自动建分区时用的是
        `private_<QQ号>` 这种确定性 id，界面上看着比 `w_9f3a…` 明白得多。
        """
        world_id = world_id or f"w_{secrets.token_hex(6)}"
        if self.get_world(world_id) is not None:
            raise ValueError(f"分区已存在: {world_id}")
        now = _now()
        self.db.execute(
            "INSERT INTO worlds(world_id, name, kind, description, is_legacy, archived, created_at, updated_at)"
            " VALUES(?,?,?,?,0,0,?,?)",
            (world_id, name.strip() or world_id, kind, description.strip(), now, now),
        )
        log.info("新建记忆分区: %s (%s)", name, world_id)
        return self.get_world(world_id)  # type: ignore[return-value]

    def update_world(self, world_id: str, **fields: Any) -> bool:
        allowed = {"name", "description", "archived", "kind"}
        updates = {key: value for key, value in fields.items() if key in allowed}
        if not updates:
            return False
        if "archived" in updates:
            updates["archived"] = 1 if updates["archived"] else 0
        assignments = ", ".join(f"{key} = ?" for key in updates)
        params: list[Any] = list(updates.values())
        params.extend([_now(), world_id])
        cursor = self.db.execute(
            f"UPDATE worlds SET {assignments}, updated_at = ? WHERE world_id = ?", params
        )
        return bool(cursor.rowcount)

    def delete_world(self, world_id: str, *, purge: bool = False) -> dict[str, int]:
        """删除分区，两种做法：

        · **归档**（默认）：世界行留着并标 `archived=1`，**记忆一行都不动**，
          占用它的对象挪回默认分区。以后能取消归档、把记忆找回来。
        · **彻底删除**（`purge=True`）：连事实、情景、画像、对话一起抹掉，
          不可逆，界面上必须二次确认。

        两种做法都会先解绑指向它的对象——不然那些人就被留在一个
        列表里看不见的分区里了。
        """
        if world_id == DEFAULT_WORLD:
            raise ValueError("默认分区不能删除")

        # 包括联系人解绑和所有扩展表在内，整次删除只有一个事务。
        with self.db.write():
            return self._delete_world(world_id, purge=purge)

    def _delete_world(self, world_id: str, *, purge: bool) -> dict[str, int]:
        moved = self.db.execute(
            "UPDATE contacts SET world_id = ?, updated_at = ? WHERE world_id = ?",
            (DEFAULT_WORLD, _now(), world_id),
        ).rowcount

        if not purge:
            self.db.execute(
                "UPDATE worlds SET archived = 1, updated_at = ? WHERE world_id = ?",
                (_now(), world_id),
            )
            log.info("已归档记忆分区: %s（记忆保留），%d 个对象挪回默认分区", world_id, moved)
            return {"movedContacts": moved, "archived": 1}

        removed: dict[str, int] = {}
        from app.memory.world_data import purge_extras

        removed.update(purge_extras(self.db, world_id, {
            "facts", "episodes", "claims", "evidence", "candidates", "pinned", "messages", "state", "proactive_log",
        }))
        for table in (
            "facts", "episodes", "claims", "evidence", "candidates",
            "pinned", "messages", "state", "proactive_log",
        ):
            removed[table] = self.db.execute(
                f"DELETE FROM {table} WHERE world_id = ?", (world_id,)
            ).rowcount
        self.db.execute("DELETE FROM worlds WHERE world_id = ?", (world_id,))
        log.info("已彻底删除记忆分区: %s，%d 个对象挪回默认分区", world_id, moved)
        return {"movedContacts": moved, "archived": 0, **removed}

    def unarchive_world(self, world_id: str) -> bool:
        """把归档的分区放回列表。记忆一直都在，只是刚才藏起来了。"""
        world = self.get_world(world_id)
        if world is None or not world.archived:
            return False
        return self.update_world(world_id, archived=False)

    def merge_worlds(
        self, source: str, target: str, *, delete_source: bool = True
    ) -> dict[str, int]:
        """把 source 分区的内容整体搬进 target。

        两种用法：

        · **合并**（默认）：小号并进主号，搬完把源分区删掉。
        · **清空默认分区**（`delete_source=False`）：把早期堆在默认分区里的记忆
          归到某个人名下。默认分区是兜底，**必须在**，所以只留一个空壳——顺手把
          `is_legacy` 标记和名字复位，免得界面上继续写着「含有历史记忆」误导人。

        另外会一并搬 `state`（心情 / 对谁的态度 / 关系阶段）。这一步以前漏了：
        `state` 是按 world_id 做主键的，不能像其它表那样直接改 world_id，
        于是合并之后源分区的心情和关系进度就无声无息地没了。
        """
        if source == target:
            raise ValueError("源分区和目标分区相同")
        if source == DEFAULT_WORLD and delete_source:
            raise ValueError("默认分区不能删除；要清空它请用「搬空」而不是「合并」")
        if self.get_world(target) is None:
            raise ValueError(f"目标分区不存在: {target}")

        counts: dict[str, int] = {}
        # **整段必须是一个事务**：早先是一张表一条自动提交的 UPDATE，遇到唯一键冲突
        # 就前功尽弃——实测会出现「事实搬过去了、断言还在源分区、联系人还指着源分区」
        # 的半合并状态，而且源分区还在。合并本来就是为了收拾乱账，不能再制造乱账。
        with self.db.write():
            # 先清掉会和目标分区撞唯一键的行（两边都从同一份桌宠存档导入时是常态）。
            # 这些行语义上是重复的，留着也进不了库。
            dedupe = (
                ("facts", "fingerprint IN (SELECT fingerprint FROM facts WHERE world_id = ?)"),
                ("claims", "claim_id IN (SELECT claim_id FROM claims WHERE world_id = ?)"),
                ("evidence", "evidence_id IN (SELECT evidence_id FROM evidence WHERE world_id = ?)"),
                ("pinned", "title IN (SELECT title FROM pinned WHERE world_id = ?)"),
            )
            for table, condition in dedupe:
                counts[f"{table}_duplicates"] = self.db.execute(
                    f"DELETE FROM {table} WHERE world_id = ? AND {condition}", (source, target)
                ).rowcount
            counts["candidates_duplicates"] = self.db.execute(
                "DELETE FROM candidates WHERE world_id = ? AND EXISTS ("
                " SELECT 1 FROM candidates AS other WHERE other.world_id = ?"
                " AND other.slot_key = candidates.slot_key AND other.text = candidates.text)",
                (source, target),
            ).rowcount

            for table in (
                "facts", "episodes", "claims", "evidence", "candidates",
                "pinned", "messages", "proactive_log",
            ):
                counts[table] = self.db.execute(
                    f"UPDATE {table} SET world_id = ? WHERE world_id = ?", (target, source)
                ).rowcount

            from app.memory.world_data import merge_extras

            counts.update(merge_extras(self.db, source, target, {
                "facts", "episodes", "claims", "evidence", "candidates", "pinned", "messages", "proactive_log", "state",
            }))

            # state 是主键 = world_id，得先看目标有没有，再决定搬还是丢
            target_has_state = self.db.query_one(
                "SELECT world_id FROM state WHERE world_id = ?", (target,)
            )
            if target_has_state:
                self.db.execute("DELETE FROM state WHERE world_id = ?", (source,))
                counts["state"] = 0
            else:
                counts["state"] = self.db.execute(
                    "UPDATE state SET world_id = ? WHERE world_id = ?", (target, source)
                ).rowcount

            self.db.execute(
                "UPDATE contacts SET world_id = ?, updated_at = ? WHERE world_id = ?",
                (target, _now(), source),
            )
            if delete_source:
                self.db.execute("DELETE FROM worlds WHERE world_id = ?", (source,))
            else:
                # 清空后的默认分区：复位名字和「历史记忆」标记。
                # 留着这两个的话，界面上会一直写着「默认分区（已导入的历史记忆）」，
                # 而里面其实一条都没有——比不写还误导。
                self.db.execute(
                    "UPDATE worlds SET name = ?, is_legacy = 0,"
                    " description = ?, updated_at = ? WHERE world_id = ?",
                    (
                        "默认分区",
                        "空的兜底分区。没有指定分区的对象会落在这里。",
                        _now(),
                        source,
                    ),
                )
        log.info("分区内容搬迁: %s → %s（删除源: %s）", source, target, delete_source)
        return counts

    def _fill_stats(self, world: World) -> None:
        for table, attr in (
            ("facts", "facts"),
            ("episodes", "episodes"),
            ("claims", "claims"),
            ("messages", "messages"),
        ):
            setattr(
                world,
                attr,
                int(self.db.scalar(f"SELECT COUNT(*) FROM {table} WHERE world_id = ?", (world.world_id,), default=0)),
            )

    @staticmethod
    def _row_to_world(row: Any) -> World:
        return World(
            world_id=row["world_id"],
            name=row["name"],
            kind=row["kind"],
            description=row["description"],
            is_legacy=bool(row["is_legacy"]),
            archived=bool(row["archived"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    # ============================================================= 会话对象
    def contacts(self, *, kind: str | None = None, enabled: bool | None = None) -> list[Contact]:
        clauses: list[str] = []
        params: list[Any] = []
        if kind:
            clauses.append("kind = ?")
            params.append(kind)
        if enabled is not None:
            clauses.append("enabled = ?")
            params.append(1 if enabled else 0)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self.db.query(f"SELECT * FROM contacts{where} ORDER BY kind, peer_id", params)
        return [self._row_to_contact(row) for row in rows]

    def get(self, kind: str, peer_id: int) -> Contact | None:
        row = self.db.query_one(
            "SELECT * FROM contacts WHERE kind = ? AND peer_id = ?", (kind, peer_id)
        )
        return self._row_to_contact(row) if row else None

    def get_by_id(self, contact_id: int) -> Contact | None:
        row = self.db.query_one("SELECT * FROM contacts WHERE id = ?", (contact_id,))
        return self._row_to_contact(row) if row else None

    def is_allowed(self, kind: str, peer_id: int) -> tuple[bool, str]:
        """白名单判定。返回 (是否允许, 不允许的原因)。"""
        contact = self.get(kind, peer_id)
        if contact is None:
            return False, "不在白名单里"
        if not contact.enabled:
            return False, "已被停用"
        return True, ""

    def add(
        self,
        *,
        kind: str,
        peer_id: int,
        display_name: str = "",
        world_id: str = "",
        note: str = "",
        enabled: bool = True,
        share_default_world: bool = False,
    ) -> Contact:
        if kind not in ("private", "group"):
            raise ValueError("kind 只能是 private 或 group")
        if peer_id <= 0:
            raise ValueError("号码必须是正整数")
        if self.get(kind, peer_id) is not None:
            raise ValueError("这个号码已经在列表里了")

        if not world_id:
            world_id = DEFAULT_WORLD if share_default_world else new_world_id(kind, peer_id)

        now = _now()
        if self.get_world(world_id) is None:
            label = display_name or f"{'群 ' if kind == 'group' else ''}{peer_id}"
            self.create_world(
                name=f"与 {label} 的记忆" if kind == "private" else f"{label} 的记忆",
                kind=kind,
                world_id=world_id,
            )

        self.db.execute(
            "INSERT INTO contacts(kind, peer_id, world_id, display_name, enabled, note,"
            " first_seen_at, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (kind, peer_id, world_id, display_name.strip(), 1 if enabled else 0, note.strip(), now, now, now),
        )
        log.info("新增会话对象: %s:%s -> 分区 %s", kind, peer_id, world_id)
        return self.get(kind, peer_id)  # type: ignore[return-value]

    def update(self, contact_id: int, **fields: Any) -> bool:
        allowed = {
            "display_name", "enabled", "note", "world_id",
            "daily_reply_limit", "daily_token_limit",
            "proactive_override", "proactive_daily_max",
        }
        updates: dict[str, Any] = {}
        for key, value in fields.items():
            if key not in allowed:
                continue
            if key == "enabled":
                updates[key] = 1 if value else 0
            elif key in ("daily_reply_limit", "daily_token_limit", "proactive_daily_max"):
                updates[key] = max(0, int(value))
            elif key == "proactive_override":
                updates[key] = max(-1, min(1, int(value)))
            elif key == "world_id":
                # 空分区必须拒绝：写进去之后对象就「没有记忆房间」了，
                # 而 for_world("") 会静默退化成默认分区——这种坏数据不报错最难查。
                target = str(value or "").strip()
                if not target:
                    raise ValueError("记忆分区不能为空")
                if self.get_world(target) is None:
                    raise ValueError(f"分区不存在: {target}")
                updates[key] = target
            else:
                updates[key] = str(value).strip()
        if not updates:
            return False

        assignments = ", ".join(f"{key} = ?" for key in updates)
        params: list[Any] = list(updates.values())
        params.extend([_now(), contact_id])
        cursor = self.db.execute(
            f"UPDATE contacts SET {assignments}, updated_at = ? WHERE id = ?", params
        )
        return bool(cursor.rowcount)

    def delete(self, contact_id: int, *, purge_memory: bool = False) -> dict[str, Any]:
        with self.db.write():
            return self._delete_contact(contact_id, purge_memory=purge_memory)

    def _delete_contact(self, contact_id: int, *, purge_memory: bool = False) -> dict[str, Any]:
        contact = self.get_by_id(contact_id)
        if contact is None:
            return {"ok": False}

        self.db.execute("DELETE FROM contacts WHERE id = ?", (contact_id,))
        removed: dict[str, int] = {}

        # 只给这个对象单独建的分区才跟着走；共享分区绝不能删
        if purge_memory:
            others = int(
                self.db.scalar(
                    "SELECT COUNT(*) FROM contacts WHERE world_id = ?", (contact.world_id,), default=0
                )
            )
            if others == 0 and contact.world_id != DEFAULT_WORLD:
                removed = self.delete_world(contact.world_id, purge=True)

        self.db.execute("DELETE FROM quota_usage WHERE contact_key = ?", (contact.key,))
        log.info("移除会话对象: %s（连带删除记忆: %s）", contact.key, bool(purge_memory))
        return {"ok": True, "contact": contact.to_dict(), "removed": removed}

    def touch(self, kind: str, peer_id: int) -> None:
        """记下「最近说过话」。用于列表排序，也让用户看得出谁在用。"""
        now = _now()
        self.db.execute(
            "UPDATE contacts SET last_active_at = ?,"
            " first_seen_at = CASE WHEN first_seen_at = '' THEN ? ELSE first_seen_at END"
            " WHERE kind = ? AND peer_id = ?",
            (now, now, kind, peer_id),
        )

    @staticmethod
    def _row_to_contact(row: Any) -> Contact:
        return Contact(
            id=int(row["id"]),
            kind=row["kind"],
            peer_id=int(row["peer_id"]),
            world_id=row["world_id"],
            display_name=row["display_name"],
            enabled=bool(row["enabled"]),
            note=row["note"],
            daily_reply_limit=int(row["daily_reply_limit"]),
            daily_token_limit=int(row["daily_token_limit"]),
            proactive_override=int(row["proactive_override"]),
            proactive_daily_max=int(row["proactive_daily_max"]),
            first_seen_at=row["first_seen_at"],
            last_active_at=row["last_active_at"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    # ============================================================== 用量额度
    def usage(self, key: str, *, day: str | None = None) -> QuotaUsage:
        today = day or date.today().isoformat()
        row = self.db.query_one(
            "SELECT * FROM quota_usage WHERE day = ? AND contact_key = ?", (today, key)
        )
        if row is None:
            return QuotaUsage(day=today)
        return QuotaUsage(
            day=row["day"],
            replies=int(row["replies"]),
            prompt_tokens=int(row["prompt_tokens"]),
            completion_tokens=int(row["completion_tokens"]),
            blocked_count=int(row["blocked_count"]),
        )

    def usage_all(self, *, day: str | None = None) -> dict[str, QuotaUsage]:
        today = day or date.today().isoformat()
        rows = self.db.query("SELECT * FROM quota_usage WHERE day = ?", (today,))
        return {
            row["contact_key"]: QuotaUsage(
                day=row["day"],
                replies=int(row["replies"]),
                prompt_tokens=int(row["prompt_tokens"]),
                completion_tokens=int(row["completion_tokens"]),
                blocked_count=int(row["blocked_count"]),
            )
            for row in rows
        }

    def record_reply(
        self, key: str, *, prompt_tokens: int = 0, completion_tokens: int = 0
    ) -> None:
        today = date.today().isoformat()
        self.db.execute(
            "INSERT INTO quota_usage(day, contact_key, replies, prompt_tokens, completion_tokens,"
            " blocked_count, updated_at) VALUES(?,?,1,?,?,0,?)"
            " ON CONFLICT(day, contact_key) DO UPDATE SET"
            " replies = replies + 1,"
            " prompt_tokens = prompt_tokens + excluded.prompt_tokens,"
            " completion_tokens = completion_tokens + excluded.completion_tokens,"
            " updated_at = excluded.updated_at",
            (today, key, prompt_tokens, completion_tokens, _now()),
        )

    def record_blocked(self, key: str) -> None:
        today = date.today().isoformat()
        self.db.execute(
            "INSERT INTO quota_usage(day, contact_key, replies, prompt_tokens, completion_tokens,"
            " blocked_count, updated_at) VALUES(?,?,0,0,0,1,?)"
            " ON CONFLICT(day, contact_key) DO UPDATE SET"
            " blocked_count = blocked_count + 1, updated_at = excluded.updated_at",
            (today, key, _now()),
        )

    def prune_usage(self, *, keep_days: int = 90) -> int:
        from datetime import timedelta

        cutoff = (date.today() - timedelta(days=keep_days)).isoformat()
        return self.db.execute("DELETE FROM quota_usage WHERE day < ?", (cutoff,)).rowcount

    # ============================================================== 拦截记录
    def log_access(
        self, *, contact_key_value: str, peer_id: int, kind: str, reason: str, detail: str = ""
    ) -> None:
        now = datetime.now()
        self.db.execute(
            "INSERT INTO access_log(iso, epoch, contact_key, peer_id, kind, reason, detail)"
            " VALUES(?,?,?,?,?,?,?)",
            (
                now.isoformat(timespec="seconds"),
                now.timestamp(),
                contact_key_value,
                peer_id,
                kind,
                reason,
                detail[:400],
            ),
        )

    def access_log(self, *, limit: int = 200) -> list[dict[str, Any]]:
        rows = self.db.query("SELECT * FROM access_log ORDER BY epoch DESC LIMIT ?", (limit,))
        return [dict(row) for row in rows]


class QuotaService:
    """额度判定与记账。

    「先判后扣」而不是「先扣后判」：超了就直接不回，而不是先回一条再发现超了。

    持有 `settings` 的引用而不是拷贝数值：后台改「全局每日上限」要立刻生效。
    """

    def __init__(self, contacts: ContactStore, settings: Any) -> None:
        self.contacts = contacts
        self.settings = settings

    @property
    def global_reply_limit(self) -> int:
        return int(getattr(self.settings, "daily_send_limit", 0) or 0)

    @property
    def global_token_limit(self) -> int:
        return int(getattr(self.settings, "daily_token_limit", 0) or 0)

    def limits_for(self, contact: Contact) -> tuple[int, int]:
        """返回 (每日回复上限, 每日 token 上限)。0 表示不限。"""
        replies = contact.daily_reply_limit or self.global_reply_limit
        tokens = contact.daily_token_limit or self.global_token_limit
        return replies, tokens

    def check(self, contact: Contact) -> AccessVerdict:
        usage = self.contacts.usage(contact.key)
        reply_limit, token_limit = self.limits_for(contact)

        remaining_replies = None if reply_limit <= 0 else max(0, reply_limit - usage.replies)
        remaining_tokens = None if token_limit <= 0 else max(0, token_limit - usage.total_tokens)

        if remaining_replies is not None and remaining_replies <= 0:
            self.contacts.record_blocked(contact.key)
            return AccessVerdict(
                False,
                "今日额度已用完",
                f"已回复 {usage.replies} / {reply_limit} 条",
                contact=contact,
                world_id=contact.world_id,
            )
        if remaining_tokens is not None and remaining_tokens <= 0:
            self.contacts.record_blocked(contact.key)
            return AccessVerdict(
                False,
                "今日 token 额度已用完",
                f"已用 {usage.total_tokens} / {token_limit}",
                contact=contact,
                world_id=contact.world_id,
            )
        return AccessVerdict(
            True,
            contact=contact,
            world_id=contact.world_id,
            reply_remaining=remaining_replies,
            token_remaining=remaining_tokens,
        )

    def record(
        self, contact: Contact, *, prompt_tokens: int = 0, completion_tokens: int = 0
    ) -> None:
        self.contacts.record_reply(
            contact.key, prompt_tokens=prompt_tokens, completion_tokens=completion_tokens
        )
