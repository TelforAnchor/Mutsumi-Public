"""聊天回复的赞/踩反馈：落盘 persona_feedback，并导出为 SFT/DPO JSONL。

表结构由 ``ensure_r41_feedback_schema`` 幂等创建；这里只负责读写与导出。
原始文本默认原样保留，不做脱敏，方便后续盲评与后训练。
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any

from app.core.logging import get_logger
from app.memory.db import Database

log = get_logger("memory.feedback")

RATING_VALUES = ("up", "down")

# 前端展示的常见缺陷标签（表里接受任意去重后的标签，保持扩展性）。
DEFECT_TAGS: tuple[tuple[str, str], ...] = (
    ("ai_counselor", "AI客服/咨询腔"),
    ("turning_word", "转折腔"),
    ("over_talk", "话太多"),
    ("scene_leak", "场景/位置穿帮"),
    ("ooc_sweet", "出戏甜宠"),
    ("sycophancy", "迎合吹捧"),
    ("memory_hallucination", "记错事实"),
)

FEEDBACK_COLUMNS = (
    "id",
    "world_id",
    "conversation_id",
    "message_id",
    "message_key",
    "rating",
    "defect_tags_json",
    "ideal_rewrite",
    "note",
    "scene",
    "context_json",
    "user_text",
    "assistant_text",
    "created_at",
    "updated_at",
)


def ensure_r41_feedback_schema(db: Database) -> None:
    """兼容从本模块或 migrate 导入；实际 DDL 定义在 migrate。"""
    from app.memory.migrate import ensure_r41_feedback_schema as ensure

    ensure(db)


def _json_list(raw: Any) -> list[Any]:
    if isinstance(raw, list):
        return raw
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return value if isinstance(value, list) else []


def _json_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _clean_tags(value: Any) -> list[str]:
    if isinstance(value, str):
        items = [part for part in re.split(r"[\s,，]+", value) if part]
    elif isinstance(value, list | tuple):
        items = list(value)
    else:
        items = []
    out: list[str] = []
    for item in items:
        try:
            text = str(item).strip()[:80]
        except Exception:  # noqa: BLE001 - 脏输入不影响保存反馈
            continue
        if text and text not in out:
            out.append(text)
    return out[:20]


def _scene_from_meta(meta: dict[str, Any]) -> str:
    for key in ("scene", "presence", "received_scene"):
        raw = meta.get(key)
        if not isinstance(raw, str) or not raw.strip():
            continue
        value = raw.strip()
        if key in ("presence", "received_scene") and value in ("together", "remote"):
            return value
        if value == "together":
            return "together"
        if value == "remote":
            return "remote"
        if key == "scene":
            return value
    return ""


def _field(row: sqlite3.Row | dict[str, Any], key: str, default: Any = None) -> Any:
    keys = row.keys()
    return row[key] if key in keys else default


def _context_entry(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    meta = _json_dict(_field(row, "meta_json", "{}"))
    entry: dict[str, Any] = {
        "role": str(_field(row, "role", "") or ""),
        "content": str(_field(row, "content", "") or ""),
    }
    message_id = _field(row, "id")
    if message_id is not None:
        entry["message_id"] = int(message_id)
    scene = _scene_from_meta(meta)
    if scene:
        entry["scene"] = scene
    return entry


def _row_to_item(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    def get(key: str) -> Any:
        return row[key]

    context_raw = get("context_json")
    tags_raw = get("defect_tags_json")
    return {
        "id": int(get("id")),
        "world_id": str(get("world_id") or ""),
        "conversation_id": str(get("conversation_id") or ""),
        "message_id": int(get("message_id")) if get("message_id") is not None else None,
        "message_key": str(get("message_key") or ""),
        "rating": str(get("rating") or ""),
        "defect_tags": _clean_tags(_json_list(tags_raw)),
        "defect_tags_json": str(tags_raw or "[]"),
        "ideal_rewrite": str(get("ideal_rewrite") or ""),
        "note": str(get("note") or ""),
        "scene": str(get("scene") or ""),
        "context": _json_list(context_raw),
        "context_json": str(context_raw or "[]"),
        "user_text": str(get("user_text") or ""),
        "assistant_text": str(get("assistant_text") or ""),
        "created_at": int(get("created_at") or 0),
        "updated_at": int(get("updated_at") or 0),
    }


def resolve_message_context(
    db: Database,
    world_id: str,
    *,
    message_id: int | None = None,
    event_id: str = "",
    conversation_id: str = "",
    scene: str = "",
    user_text: str = "",
    assistant_text: str = "",
) -> dict[str, Any]:
    """从 messages 回溯这条回复的用户原话、场景与之前 1–2 轮上下文。"""
    resolved: dict[str, Any] = {
        "message_id": message_id,
        "conversation_id": str(conversation_id or "").strip(),
        "scene": str(scene or "").strip(),
        "user_text": str(user_text or "").strip(),
        "assistant_text": str(assistant_text or "").strip(),
        "context": [],
    }
    select = "SELECT id,world_id,conversation_id,role,content,meta_json FROM messages"
    target: sqlite3.Row | None = None

    def lookup(mid: int | None) -> sqlite3.Row | None:
        if mid is None:
            return None
        try:
            value = int(mid)
        except (TypeError, ValueError):
            return None
        return db.query_one(f"{select} WHERE id=? AND world_id=?", (value, world_id))

    if message_id is not None:
        target = lookup(message_id)
    event = str(event_id or "").strip()
    if event.startswith("ev:"):
        event = event[3:].strip()
    if target is None and event:
        if event.lstrip("-").isdigit():
            target = lookup(int(event))
        if target is None:
            target = db.query_one(
                f"{select} WHERE world_id=? AND ("
                " json_extract(meta_json, '$.event_id') = ?"
                " OR json_extract(meta_json, '$.delivery_id') = ?"
                " OR json_extract(meta_json, '$.client_id') = ?"
                ") ORDER BY id DESC LIMIT 1",
                (world_id, event, event, event),
            )
        if target is None:
            for row in db.query(f"{select} WHERE world_id=? ORDER BY id DESC LIMIT 800", (world_id,)):
                meta = _json_dict(row["meta_json"])
                ids: list[str] = []
                for field in ("event_id", "delivery_id", "client_id"):
                    if meta.get(field):
                        ids.append(str(meta[field]))
                batch = meta.get("batch_ids")
                if isinstance(batch, list):
                    ids.extend(str(item) for item in batch if item)
                if event in ids:
                    target = row
                    break
            if target is not None and str(target["role"]) == "user":
                nxt = db.query_one(
                    f"{select} WHERE world_id=? AND conversation_id=? AND role='assistant'"
                    " AND id>? ORDER BY id ASC LIMIT 1",
                    (world_id, target["conversation_id"], target["id"]),
                )
                if nxt is not None:
                    target = nxt
        if target is None and resolved["assistant_text"]:
            target = db.query_one(
                f"{select} WHERE world_id=? AND role='assistant' AND content=?"
                " ORDER BY id DESC LIMIT 1",
                (world_id, resolved["assistant_text"]),
            )
            if target is None:
                target = db.query_one(
                    f"{select} WHERE world_id=? AND role='assistant' AND content LIKE ?"
                    " ORDER BY id DESC LIMIT 1",
                    (world_id, "%" + resolved["assistant_text"] + "%"),
                )

    if target is not None:
        target_role = str(target["role"] or "")
        target_conv = str(target["conversation_id"] or "")
        if not resolved["conversation_id"]:
            resolved["conversation_id"] = target_conv
        if not resolved["scene"]:
            resolved["scene"] = _scene_from_meta(_json_dict(target["meta_json"]))

        if target_role == "assistant":
            if not resolved["assistant_text"]:
                resolved["assistant_text"] = str(target["content"] or "")
            if resolved["message_id"] is None:
                resolved["message_id"] = int(target["id"])
            user_row = db.query_one(
                f"{select} WHERE world_id=? AND conversation_id=? AND role='user' AND id<?"
                " ORDER BY id DESC LIMIT 1",
                (world_id, target_conv, target["id"]),
            )
            if user_row is not None:
                if not resolved["user_text"]:
                    resolved["user_text"] = str(user_row["content"] or "")
                if not resolved["scene"]:
                    resolved["scene"] = _scene_from_meta(_json_dict(user_row["meta_json"]))
            rows = db.query(
                f"{select} WHERE world_id=? AND conversation_id=?"
                " AND role IN ('user','assistant') AND id<? ORDER BY id DESC LIMIT 4",
                (world_id, target_conv, target["id"]),
            )
            resolved["context"] = [_context_entry(row) for row in reversed(rows)]
            if not resolved["scene"]:
                for row in reversed(rows):
                    value = _scene_from_meta(_json_dict(row["meta_json"]))
                    if value:
                        resolved["scene"] = value
                        break
        elif target_role == "user":
            if not resolved["user_text"]:
                resolved["user_text"] = str(target["content"] or "")
            assistant_row = db.query_one(
                f"{select} WHERE world_id=? AND conversation_id=? AND role='assistant'"
                " AND id>? ORDER BY id ASC LIMIT 1",
                (world_id, target_conv, target["id"]),
            )
            if assistant_row is not None:
                if not resolved["assistant_text"]:
                    resolved["assistant_text"] = str(assistant_row["content"] or "")
                if resolved["message_id"] is None:
                    resolved["message_id"] = int(assistant_row["id"])
                if not resolved["scene"]:
                    resolved["scene"] = _scene_from_meta(_json_dict(assistant_row["meta_json"]))
            rows = db.query(
                f"{select} WHERE world_id=? AND conversation_id=?"
                " AND role IN ('user','assistant') AND id<=? ORDER BY id DESC LIMIT 4",
                (world_id, target_conv, target["id"]),
            )
            resolved["context"] = [_context_entry(row) for row in reversed(rows)]
            if not resolved["scene"]:
                for row in reversed(rows):
                    value = _scene_from_meta(_json_dict(row["meta_json"]))
                    if value:
                        resolved["scene"] = value
                        break
    elif resolved["message_id"] is not None:
        try:
            resolved["message_id"] = int(resolved["message_id"])
        except (TypeError, ValueError):
            resolved["message_id"] = None
    return resolved


class FeedbackStore:
    """按 world_id 隔离的 persona_feedback 读写门面。"""

    def __init__(self, db: Database, world_id: str = "default") -> None:
        self.db = db
        self.world_id = str(world_id or "default")

    def stats(self) -> dict[str, int]:
        row = self.db.query_one(
            "SELECT"
            " COALESCE(SUM(CASE WHEN rating='up' THEN 1 ELSE 0 END),0) AS up_count,"
            " COALESCE(SUM(CASE WHEN rating='down' THEN 1 ELSE 0 END),0) AS down_count,"
            " COALESCE(SUM(CASE WHEN TRIM(ideal_rewrite)<>'' THEN 1 ELSE 0 END),0) AS with_rewrite_count"
            " FROM persona_feedback WHERE world_id=?",
            (self.world_id,),
        )
        return {
            "up_count": int(row["up_count"] if row else 0),
            "down_count": int(row["down_count"] if row else 0),
            "with_rewrite_count": int(row["with_rewrite_count"] if row else 0),
        }

    def listing(self, *, rating: str | None = None) -> dict[str, Any]:
        where = ["world_id = ?"]
        args: list[Any] = [self.world_id]
        if rating in RATING_VALUES:
            where.append("rating = ?")
            args.append(rating)
        rows = self.db.query(
            "SELECT * FROM persona_feedback WHERE "
            + " AND ".join(where)
            + " ORDER BY updated_at DESC, id DESC",
            args,
        )
        items = [_row_to_item(row) for row in rows]
        counts = self.stats()
        return {"items": items, "total": len(items), **counts, "counts": counts}

    def get(self, message_key: str) -> dict[str, Any] | None:
        row = self.db.query_one(
            "SELECT * FROM persona_feedback WHERE world_id=? AND message_key=?",
            (self.world_id, str(message_key)),
        )
        return _row_to_item(row) if row is not None else None

    def upsert(
        self,
        *,
        message_key: str,
        rating: str,
        message_id: int | None = None,
        event_id: str = "",
        conversation_id: str | None = None,
        scene: str | None = None,
        user_text: str | None = None,
        assistant_text: str | None = None,
        defect_tags: list[str] | None = None,
        ideal_rewrite: str | None = None,
        note: str | None = None,
        provided: set[str] | None = None,
    ) -> dict[str, Any]:
        if rating not in RATING_VALUES:
            raise ValueError("rating 必须是 up 或 down")
        key = str(message_key or "").strip()
        if not key:
            raise ValueError("message_key 不能为空")
        explicit = set(provided or ())
        existing = self.db.query_one(
            "SELECT * FROM persona_feedback WHERE world_id=? AND message_key=?",
            (self.world_id, key),
        )
        effective_event_id = (event_id or "").strip()
        if not effective_event_id and key.startswith("ev:"):
            effective_event_id = key[3:].strip()
        resolved = resolve_message_context(
            self.db,
            self.world_id,
            message_id=message_id
            if message_id is not None
            else (int(existing["message_id"]) if existing is not None and existing["message_id"] is not None else None),
            event_id=effective_event_id,
            conversation_id=conversation_id or "",
            scene=scene or "",
            user_text=user_text or "",
            assistant_text=assistant_text or "",
        )

        existing_tags = _clean_tags(_json_list(existing["defect_tags_json"])) if existing is not None else []
        existing_rewrite = str(existing["ideal_rewrite"] or "") if existing is not None else ""
        existing_note = str(existing["note"] or "") if existing is not None else ""
        existing_context = str(existing["context_json"] or "[]") if existing is not None else "[]"

        conv = (conversation_id or "").strip()
        if not conv:
            conv = resolved["conversation_id"] or (str(existing["conversation_id"] or "") if existing is not None else "")
        final_scene = (scene or "").strip() or resolved["scene"] or (str(existing["scene"] or "") if existing is not None else "")
        final_user = (user_text or "").strip() or resolved["user_text"] or (str(existing["user_text"] or "") if existing is not None else "")
        final_assistant = (
            (assistant_text or "").strip()
            or resolved["assistant_text"]
            or (str(existing["assistant_text"] or "") if existing is not None else "")
        )
        if resolved["context"]:
            context_json = json.dumps(resolved["context"], ensure_ascii=False)
        else:
            context_json = existing_context

        if message_id is not None:
            final_message_id: int | None = int(message_id)
        elif resolved["message_id"] is not None:
            final_message_id = int(resolved["message_id"])
        elif existing is not None and existing["message_id"] is not None:
            final_message_id = int(existing["message_id"])
        else:
            final_message_id = None

        if "defect_tags" in explicit or defect_tags is not None:
            tags = _clean_tags(defect_tags or [])
        elif rating == "up":
            tags = []
        else:
            tags = existing_tags
        if "ideal_rewrite" in explicit or ideal_rewrite is not None:
            rewrite = str(ideal_rewrite or "").strip()
        elif rating == "up":
            rewrite = ""
        else:
            rewrite = existing_rewrite
        final_note = str(note or "") if ("note" in explicit or note is not None) else existing_note

        now = int(time.time())
        if existing is None:
            with self.db.write() as conn:
                cursor = conn.execute(
                    "INSERT INTO persona_feedback(world_id,conversation_id,message_id,message_key,"
                    " rating,defect_tags_json,ideal_rewrite,note,scene,context_json,user_text,"
                    " assistant_text,created_at,updated_at)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        self.world_id,
                        conv,
                        final_message_id,
                        key,
                        rating,
                        json.dumps(tags, ensure_ascii=False),
                        rewrite,
                        final_note,
                        final_scene,
                        context_json,
                        final_user,
                        final_assistant,
                        now,
                        now,
                    ),
                )
                item_id = int(cursor.lastrowid or 0)
        else:
            item_id = int(existing["id"])
            with self.db.write() as conn:
                conn.execute(
                    "UPDATE persona_feedback SET conversation_id=?, message_id=?, rating=?,"
                    " defect_tags_json=?, ideal_rewrite=?, note=?, scene=?, context_json=?,"
                    " user_text=?, assistant_text=?, updated_at=? WHERE id=?",
                    (
                        conv,
                        final_message_id,
                        rating,
                        json.dumps(tags, ensure_ascii=False),
                        rewrite,
                        final_note,
                        final_scene,
                        context_json,
                        final_user,
                        final_assistant,
                        now,
                        item_id,
                    ),
                )
        row = self.db.query_one("SELECT * FROM persona_feedback WHERE id=?", (item_id,))
        assert row is not None
        return _row_to_item(row)

    def delete(self, message_key: str) -> bool:
        cursor = self.db.execute(
            "DELETE FROM persona_feedback WHERE world_id=? AND message_key=?",
            (self.world_id, str(message_key)),
        )
        return bool(cursor.rowcount)

    def export_jsonl(self, path: Path) -> dict[str, int]:
        rows = self.db.query(
            "SELECT * FROM persona_feedback WHERE world_id=? ORDER BY id", (self.world_id,)
        )
        return export_feedback_rows(rows, Path(path))


def _format_context(entries: list[Any], scene: str) -> str:
    lines: list[str] = []
    for entry in entries:
        if isinstance(entry, dict):
            content = str(entry.get("content") or entry.get("text") or "").strip()
            if not content:
                continue
            role = str(entry.get("role") or "")
            label = "他" if role == "user" else "睦" if role == "assistant" else role
            lines.append(f"{label}：{content}" if label else content)
        else:
            text = str(entry).strip()
            if text:
                lines.append(text)
    if not lines and scene:
        return f"场景：{scene}"
    return "\n".join(lines)


def _actor_side(text: str) -> dict[str, Any]:
    return {"action": "", "bubbles": [text] if text else []}


def build_feedback_records(rows: list[sqlite3.Row | dict[str, Any]]) -> tuple[list[dict[str, Any]], int, int]:
    """把反馈行转换成与 golden DPO 数据集同构的条目。返回 (records, sft_chosen, dpo_pairs)。"""
    records: list[dict[str, Any]] = []
    sft_chosen = 0
    dpo_pairs = 0
    for row in rows:
        item = _row_to_item(row)
        rating = item["rating"]
        assistant = item["assistant_text"].strip()
        rewrite = item["ideal_rewrite"].strip()
        tags = item["defect_tags"]
        if rating == "up":
            chosen_text = assistant
            rejected_text = ""
            pair = False
        elif rating == "down":
            chosen_text = rewrite
            rejected_text = assistant if rewrite else ""
            pair = bool(rewrite and assistant)
        else:
            continue
        if not chosen_text:
            continue
        sft_chosen += 1
        if pair:
            dpo_pairs += 1
        rejected_type = tags[0] if tags else ("" if rating == "up" else "feedback")
        rubric = item["note"] or (("缺陷：" + "、".join(tags)) if tags else "")
        records.append(
            {
                "id": f"FB{item['id']:04d}",
                "split": "dev",
                "category": tags[0] if tags else "persona_feedback",
                "source": "persona_feedback",
                "scene": item["scene"],
                "context": _format_context(item["context"], item["scene"]),
                "user": item["user_text"],
                "chosen": _actor_side(chosen_text),
                "rejected": _actor_side(rejected_text),
                "rejected_type": rejected_type,
                "violation_regex": "",
                "rubric_note": rubric,
                "rating": rating,
                "defect_tags": tags,
                "ideal_rewrite": item["ideal_rewrite"],
                "assistant_text": item["assistant_text"],
                "message_key": item["message_key"],
                "conversation_id": item["conversation_id"],
                "message_id": item["message_id"],
                "feedback_note": item["note"],
                "context_messages": item["context"],
                "created_at": item["created_at"],
                "updated_at": item["updated_at"],
            }
        )
    return records, sft_chosen, dpo_pairs


def export_feedback_rows(rows: list[sqlite3.Row | dict[str, Any]], path: Path) -> dict[str, int]:
    records, sft_chosen, dpo_pairs = build_feedback_records(rows)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return {"sft_chosen": sft_chosen, "dpo_pairs": dpo_pairs, "records": len(records)}


def export_feedback_db(db_path: Path, out_path: Path) -> dict[str, int]:
    """供 CLI 使用：直接读取 SQLite 文件导出全部 world 的反馈。"""
    source = Path(db_path)
    if not source.is_file():
        raise FileNotFoundError(f"数据库不存在: {source}")
    with closing(sqlite3.connect(source)) as conn:
        conn.row_factory = sqlite3.Row
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='persona_feedback'"
        ).fetchone()
        if exists is None:
            raise ValueError("数据库里没有 persona_feedback 表")
        rows = conn.execute("SELECT * FROM persona_feedback ORDER BY id").fetchall()
    return export_feedback_rows(rows, Path(out_path))
