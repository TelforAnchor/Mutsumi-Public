"""记忆包的写入辅助：packet_key、链指针、内容链。

放在单独模块是为了让 `MemoryStore`（写入）和后续的检索/GC 都能复用，
同时不把 SQL 细节散到业务代码里。
"""

from __future__ import annotations

import contextlib
import json
import secrets
from datetime import datetime

from app.core.logging import get_logger
from app.memory.db import Database

log = get_logger("memory.packet")

_RECENT_FOR_LINKS = 300
_TOP_LINKS = 5


def new_packet_key(iso: str | None = None) -> str:
    """生成 `pkt_YYYYMMDD_HHMMSS_xxxx`。不依赖自增 id，插入前就能算出来。"""
    moment = datetime.now()
    if iso:
        with contextlib.suppress(ValueError):
            moment = datetime.fromisoformat(iso)
    return f"pkt_{moment:%Y%m%d_%H%M%S}_{secrets.token_hex(2)}"


def _load_list(raw: object) -> list[str]:
    try:
        value = json.loads(str(raw or "[]"))
    except (TypeError, ValueError):
        return []
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if str(item).strip()]


def _load_ids(raw: object) -> list[int]:
    out: list[int] = []
    for item in _load_list(raw):
        try:
            out.append(int(item))
        except ValueError:
            continue
    return out


def link_new_packet(db: Database, world_id: str, packet_id: int, *, top: int = _TOP_LINKS) -> None:
    """给刚写入的包接上时间链与双向内容链。

    - 时间链：找到同分区里时间上最近的那条，互指；
    - 内容链：与最近 300 条包的标签求交集，Top-N 双向写入。
    """
    row = db.query_one(
        "SELECT id, created_at, tags_json, content_link_ids FROM episodes WHERE id = ?", (packet_id,)
    )
    if row is None:
        return

    previous = db.query_one(
        "SELECT id FROM episodes WHERE world_id = ? AND source <> 'main_arc_milestone' AND id <> ?"
        " ORDER BY created_at DESC, id DESC LIMIT 1",
        (world_id, packet_id),
    )
    if previous is not None:
        prev_id = int(previous["id"])
        db.execute("UPDATE episodes SET time_next_id = ? WHERE id = ?", (packet_id, prev_id))
        db.execute("UPDATE episodes SET time_prev_id = ? WHERE id = ?", (prev_id, packet_id))

    tags = set(_load_list(row["tags_json"]))
    if not tags:
        return
    neighbours = db.query(
        "SELECT id, tags_json, content_link_ids FROM episodes"
        " WHERE world_id = ? AND id <> ? AND archived = 0"
        " ORDER BY id DESC LIMIT ?",
        (world_id, packet_id, _RECENT_FOR_LINKS),
    )
    counts: list[tuple[int, int]] = []
    for other in neighbours:
        overlap = len(tags & set(_load_list(other["tags_json"])))
        if overlap:
            counts.append((overlap, int(other["id"])))
    counts.sort(reverse=True)
    chosen = [other_id for _score, other_id in counts[:top]]
    if not chosen:
        return

    mine = sorted({*_load_ids(row["content_link_ids"]), *chosen})
    db.execute(
        "UPDATE episodes SET content_link_ids = ? WHERE id = ?", (json.dumps(mine), packet_id)
    )
    for other_id in chosen:
        other = db.query_one("SELECT content_link_ids FROM episodes WHERE id = ?", (other_id,))
        if other is None:
            continue
        theirs = sorted({*_load_ids(other["content_link_ids"]), packet_id})
        db.execute(
            "UPDATE episodes SET content_link_ids = ? WHERE id = ?",
            (json.dumps(theirs), other_id),
        )
