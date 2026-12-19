"""事件/作品专名库。

用户和角色提到书名、曲名、作品名、软件名时，保留同一个词，不要改写成
近义词或另造名字。内置少量常用词，其余可由用户手动增删改。
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

BUILTIN_NOUNS: tuple[dict[str, Any], ...] = (
    {"term": "BanG Dream!", "category": "作品", "aliases": ["邦邦"]},
    {"term": "MyGO!!!!!", "category": "作品", "aliases": ["MyGO"]},
    {"term": "Ave Mujica", "category": "作品", "aliases": ["AveMujica"]},
    {"term": "CRYCHIC", "category": "作品", "aliases": []},
    {"term": "春日影", "category": "曲名", "aliases": []},
    {"term": "迷星叫", "category": "曲名", "aliases": []},
    {"term": "诗超绊", "category": "曲名", "aliases": ["詩超絆"]},
    {"term": "栞", "category": "曲名", "aliases": []},
    {"term": "潜在表明", "category": "曲名", "aliases": []},
    {"term": "音一会", "category": "曲名", "aliases": []},
    {"term": "Revit", "category": "软件", "aliases": ["revit"]},
    {"term": "AutoCAD", "category": "软件", "aliases": ["CAD"]},
    {"term": "BIM", "category": "工作/学习", "aliases": []},
    {"term": "月之森女子学园", "category": "地点", "aliases": ["月之森"]},
)

_QUOTED = re.compile(r"《([^》]{1,40})》|「([^」]{1,40})」|“([^”]{1,40})”|\"([^\"]{1,40})\"")
_NAMED = re.compile(r"(?:叫|名为|名字是|标题是|书名是|曲名是|歌名是)\s*[《「“\"]?([^\s，。！？、「」“”\"']{2,30})")


def _json_list(raw: Any) -> list[str]:
    try:
        value = json.loads(str(raw or "[]"))
    except (TypeError, ValueError):
        return []
    return [str(item) for item in value] if isinstance(value, list) else []


def ensure_builtin_nouns(db: Any, world_id: str) -> None:
    """只补内置词，不覆盖用户改过的同名条目。"""
    now = datetime.now().isoformat(timespec="seconds")
    for item in BUILTIN_NOUNS:
        db.execute(
            "INSERT OR IGNORE INTO event_nouns"
            "(world_id, term, category, aliases_json, source, usage_count, pinned,"
            " enabled, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                world_id,
                item["term"],
                item["category"],
                json.dumps(item.get("aliases") or [], ensure_ascii=False),
                "builtin",
                0,
                1,
                1,
                now,
                now,
            ),
        )


def list_nouns(db: Any, world_id: str, *, limit: int = 300) -> list[dict[str, Any]]:
    rows = db.query(
        "SELECT * FROM event_nouns WHERE world_id = ? ORDER BY pinned DESC, usage_count DESC, id ASC"
        " LIMIT ?",
        (world_id, limit),
    )
    return [
        {
            "id": int(row["id"]),
            "term": str(row["term"]),
            "category": str(row["category"]),
            "aliases": _json_list(row["aliases_json"]),
            "source": str(row["source"]),
            "usageCount": int(row["usage_count"]),
            "pinned": bool(row["pinned"]),
            "enabled": bool(row["enabled"]),
            "createdAt": str(row["created_at"]),
            "updatedAt": str(row["updated_at"]),
        }
        for row in rows
    ]


def add_noun(
    db: Any,
    world_id: str,
    term: str,
    *,
    category: str = "未分类",
    aliases: list[str] | None = None,
    source: str = "manual",
) -> int | None:
    cleaned = str(term or "").strip()[:60]
    if not cleaned:
        return None
    now = datetime.now().isoformat(timespec="seconds")
    cursor = db.execute(
        "INSERT OR IGNORE INTO event_nouns"
        "(world_id, term, category, aliases_json, source, usage_count, pinned,"
        " enabled, created_at, updated_at) VALUES(?,?,?,?,?,?,0,1,?,?)",
        (
            world_id,
            cleaned,
            str(category or "未分类")[:30],
            json.dumps([str(item)[:60] for item in (aliases or []) if str(item).strip()], ensure_ascii=False),
            source,
            1 if source == "user" else 0,
            now,
            now,
        ),
    )
    return int(cursor.lastrowid or 0)


def update_noun(db: Any, world_id: str, noun_id: int, **fields: Any) -> bool:
    allowed = {"term", "category", "aliases", "pinned", "enabled"}
    updates = {key: value for key, value in fields.items() if key in allowed}
    if not updates:
        return False
    assignments: list[str] = []
    params: list[Any] = []
    for key, value in updates.items():
        if key == "aliases":
            assignments.append("aliases_json = ?")
            params.append(json.dumps([str(item) for item in value or []], ensure_ascii=False))
        elif key in ("pinned", "enabled"):
            assignments.append(f"{key} = ?")
            params.append(1 if value else 0)
        else:
            assignments.append(f"{key} = ?")
            params.append(str(value)[:60])
    assignments.append("updated_at = ?")
    params.append(datetime.now().isoformat(timespec="seconds"))
    params.extend([noun_id, world_id])
    result = db.execute(
        f"UPDATE event_nouns SET {', '.join(assignments)} WHERE id = ? AND world_id = ?",
        params,
    )
    return bool(result.rowcount)


def delete_noun(db: Any, world_id: str, noun_id: int) -> bool:
    result = db.execute(
        "DELETE FROM event_nouns WHERE id = ? AND world_id = ?", (noun_id, world_id)
    )
    return bool(result.rowcount)


def _candidates(text: str) -> list[str]:
    out: list[str] = []
    for match in _QUOTED.finditer(text):
        value = next((part for part in match.groups() if part), "").strip()
        if 2 <= len(value) <= 40:
            out.append(value)
    for match in _NAMED.finditer(text):
        value = match.group(1).strip().strip("，。！？、")
        if 2 <= len(value) <= 30:
            out.append(value)
    return list(dict.fromkeys(out))


def record_mentions(db: Any, world_id: str, text: str) -> None:
    """记录命中，并把用户引号/命名句里的新专名加入库。"""
    body = str(text or "")
    if not body:
        return
    rows = db.query(
        "SELECT id, term, aliases_json FROM event_nouns WHERE world_id = ? AND enabled = 1",
        (world_id,),
    )
    for row in rows:
        terms = [str(row["term"]), *_json_list(row["aliases_json"])]
        if any(term and term in body for term in terms):
            db.execute(
                "UPDATE event_nouns SET usage_count = usage_count + 1, updated_at = ? WHERE id = ?",
                (datetime.now().isoformat(timespec="seconds"), int(row["id"])),
            )
    existing = {str(row["term"]) for row in rows}
    for term in _candidates(body):
        if term not in existing:
            add_noun(db, world_id, term, category="用户提到", source="user")
            existing.add(term)


def prompt_block(db: Any, world_id: str, text: str) -> str:
    """只注入当前提到的专名 + 少量高频词，避免整库塞进 prompt。"""
    body = str(text or "")
    rows = db.query(
        "SELECT term, category, aliases_json, usage_count FROM event_nouns"
        " WHERE world_id = ? AND enabled = 1 ORDER BY pinned DESC, usage_count DESC, id ASC LIMIT 80",
        (world_id,),
    )
    matched: list[dict[str, Any]] = []
    for row in rows:
        terms = [str(row["term"]), *_json_list(row["aliases_json"])]
        if any(term and term in body for term in terms):
            matched.append(dict(row))
    if not matched:
        matched = [dict(row) for row in rows[:3] if int(row["usage_count"] or 0) > 0]
    if not matched:
        return ""
    lines = [
        f"{row['term']}（{row['category']}）" for row in matched[:8]
    ]
    return "【专名】保持这些名称原样，不要改写成近义词或另造名字：" + "、".join(lines) + "。"
