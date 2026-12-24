"""记忆包图谱接口：列表、详情、链邻居、原始冷库、固定/取消固定。"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field, Field

from app.admin.api import Ctx
from app.memory.archive import verify_raw_archive

router = APIRouter(prefix="/api/memory/packets", tags=["packets"])


def _owned_packet(context: Any, packet_id: int, world: str):
    stack = context.memory.for_world(world) if world else context.memory
    row = stack.db.query_one(
        "SELECT * FROM episodes WHERE id = ? AND world_id = ?", (packet_id, stack.world_id)
    )
    if row is None:
        raise HTTPException(status_code=404, detail="当前分区没有这条记忆包")
    return stack, row


class OrganizeSettings(BaseModel):
    enabled: bool
    nightOnly: bool
    limit: int = Field(ge=1, le=100)
    retry: bool = False


class RestoreVersion(BaseModel):
    eid: int = Field(0, ge=0)
    run: str = Field("", max_length=90)


@router.post("/reviews/organize")
def control_organizer(context: Ctx, body: OrganizeSettings):
    from app.memory import organize

    organize.configure(context.memory, body.model_dump(exclude={"retry"}), body.retry)
    return organize.overview(context.memory)


@router.post("/reviews/restore")
def restore_version(context: Ctx, body: RestoreVersion):
    from app.memory import organize

    if bool(body.eid) == bool(body.run):
        raise HTTPException(422, "请选择单包或批次")
    try:
        return {"count": organize.undo(context.memory, run=body.run, eid=body.eid)}
    except organize.Changed as exc:
        raise HTTPException(409, str(exc)) from exc


class PinIn(BaseModel):
    pinned: bool = True


class PacketPatch(BaseModel):
    title: str | None = Field(default=None, max_length=120)
    summary: str | None = Field(default=None, max_length=2000)
    thoughts: str | None = Field(default=None, max_length=1000)
    tags: list[str] | None = None
    importance: float | None = Field(default=None, ge=0.0, le=1.0)


SortOrder = Literal["reference", "retrieved", "importance", "recent", "last_reference", "oldest"]
ArchiveState = Literal["active", "archived", "all"]
_SORT_SQL = {
    "reference": "injected_count DESC, created_at DESC, id DESC",
    "retrieved": "retrieved_count DESC, created_at DESC, id DESC",
    "importance": "importance DESC, created_at DESC, id DESC",
    "recent": "created_at DESC, id DESC", "oldest": "created_at, id",
    "last_reference": "last_injected_at DESC, id DESC",
}


def _listing_filter(world: str, q: str, state: str, pinned: bool | None):
    clauses, params = ["world_id = ?"], [world]
    if state != "all":
        clauses.append("archived = ?")
        params.append(int(state == "archived"))
    if pinned is not None:
        clauses.append("pinned = ?")
        params.append(int(pinned))
    if q.strip():
        clauses.append("(title LIKE ? OR summary LIKE ? OR thoughts LIKE ?)")
        params.extend([f"%{q.strip()}%"] * 3)
    return " AND ".join(clauses), params


def _tags(raw: Any) -> list[str]:
    try:
        value = json.loads(str(raw or "[]"))
    except (TypeError, ValueError):
        return []
    return [str(item) for item in value] if isinstance(value, list) else []


def _ids(raw: Any) -> list[int]:
    out: list[int] = []
    for item in _tags(raw):
        try:
            out.append(int(item))
        except ValueError:
            continue
    return out


def _summary(row: Any) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "packetKey": str(row["packet_key"]),
        "day": str(row["day"]),
        "title": str(row["title"]),
        "summary": str(row["summary"]),
        "thoughts": str(row["thoughts"]),
        "tags": _tags(row["tags_json"]),
        "importance": float(row["importance"]),
        "hitCount": int(row["hit_count"]),
        "retrievedCount": int(row["retrieved_count"] or 0),
        "injectedCount": int(row["injected_count"] or 0),
        "usedCount": int(row["used_count"] or 0),
        "lastInjectedAt": str(row["last_injected_at"] or ""),
        "lastUsedAt": str(row["last_used_at"] or ""),
        "lockReason": str(row["lock_reason"] or ""),
        "lockedAt": str(row["locked_at"] or ""),
        "pinned": bool(row["pinned"]),
        "archived": bool(row["archived"]),
        "compressionLevel": int(row["compression_level"]),
        "createdAt": str(row["created_at"]),
        "linkCount": len(_ids(row["content_link_ids"])),
    }


@router.get("")
async def list_packets(
    context: Ctx,
    world: str = Query(default=""),
    q: str = Query(default=""),
    archived: bool = Query(default=False),
    pinned: bool | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    sort_by: SortOrder = "recent", archive_state: ArchiveState | None = None,
    ids: str = Query(default="", max_length=2400),
) -> dict[str, Any]:
    db = context.memory.db if not world else context.memory.for_world(world).db
    world_id = world or context.memory.world_id
    if ids:
        try:
            selected = list(dict.fromkeys(int(i) for i in ids.split(",")))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="记忆索引参数不正确") from exc
        if len(selected) > 200 or any(i < 1 for i in selected):
            raise HTTPException(status_code=422, detail="每页最多查看 200 个包")
        found = db.query(
            "SELECT * FROM episodes WHERE world_id=? AND id IN (" + ",".join("?" * len(selected)) + ")",
            [world_id, *selected],
        )
        by_id = {row["id"]: row for row in found}
        return {"world": world_id, "total": len(selected),
                "items": [_summary(by_id[i]) for i in selected if i in by_id],
                "missingIds": [i for i in selected if i not in by_id]}
    where, params = _listing_filter(world_id, q, archive_state or ("archived" if archived else "active"), pinned)
    total = int(db.scalar(f"SELECT COUNT(*) FROM episodes WHERE {where}", tuple(params), default=0) or 0)
    rows = db.query(
        f"SELECT * FROM episodes WHERE {where} ORDER BY {_SORT_SQL[sort_by]} LIMIT ? OFFSET ?",
        (*params, limit, offset),
    )
    return {"total": total, "items": [_summary(row) for row in rows], "world": params[0]}


@router.get("/index")
async def packet_index(
    context: Ctx, world: str = "", q: str = "", sort_by: SortOrder = "recent",
    archive_state: ArchiveState = "active", pinned: bool | None = None,
) -> dict[str, Any]:
    world_id = world or context.memory.world_id
    where, params = _listing_filter(world_id, q, archive_state, pinned)
    rows = context.memory.db.query(
        f"SELECT id FROM episodes WHERE {where} ORDER BY {_SORT_SQL[sort_by]} LIMIT 20001", params,
    )
    if len(rows) > 20000:
        raise HTTPException(status_code=400, detail="结果较多，请输入关键词缩小查看范围")
    return {"ids": [row["id"] for row in rows], "total": len(rows), "world": world_id,
            "snapshotAt": datetime.now().isoformat(timespec="seconds")}


@router.get("/reviews/recent")
async def recent_reviews(context: Ctx, world: str = "", status: Literal["all", "organized", "source_only", "fuzzy", "matched", "pending", "applied", "suggested", "reverted", "manual"] = "all",
                         offset: int = Query(default=0, ge=0)) -> dict[str, Any]:
    from app.memory.summary_review import policy

    stack = context.memory.for_world(world) if world else context.memory
    rows = stack.db.query(
        "SELECT e.id,e.title,e.day,r.status,r.created_at FROM summary_reviews r JOIN episodes e ON e.id=r.episode_id"
        " WHERE e.world_id=? AND (?='all' OR r.status=?) ORDER BY e.id DESC LIMIT 11 OFFSET ?",
        (stack.world_id, status, status, offset),
    )
    usage = {}
    samples = stack.db.query(
        "SELECT r.detail FROM summary_reviews r JOIN episodes e ON r.episode_id=e.id"
        " WHERE e.world_id=? ORDER BY r.episode_id DESC LIMIT 50", (stack.world_id,))
    for sample in samples:
        for call in json.loads(sample["detail"]).get("calls", []):
            total = usage.setdefault(call["model"], dict(count=0, failed=0, prompt=0, output=0, ms=0))
            total["count"] += 1
            total["failed"] += int(not call.get("ok"))
            for key in ("prompt", "output", "ms"):
                total[key] += int(call.get(key) or 0)
    from app.memory.organize import overview
    return dict(organizer=overview(stack), policy=policy(stack.consolidator.models), items=[dict(row) for row in rows[:10]], more=len(rows)>10,
                usage=usage, samples=len(samples))


@router.post("/{packet_id}/review/unlink")
async def unlink_review(context: Ctx, packet_id: int, world: str = "") -> dict[str, Any]:
    stack, _ = _owned_packet(context, packet_id, world)
    with stack.db.write():
        changed = stack.db.execute(
            "UPDATE summary_clarifications SET reverted_at=? WHERE source_id=? AND reverted_at IS NULL",
            (datetime.now().isoformat(timespec="seconds"), packet_id))
        if not changed.rowcount:
            raise HTTPException(409, "该更正关联已撤销或不存在")
        stack.db.bump_revision()
    return {"ok": True}


class ConfirmReview(BaseModel):
    title: str = Field(min_length=1, max_length=60)
    summary: str = Field(min_length=1, max_length=800)
    expectedTitle: str
    expectedSummary: str


@router.post("/{packet_id}/review/confirm")
async def confirm_review(context: Ctx, packet_id: int, payload: ConfirmReview, world: str = "") -> dict[str, Any]:
    from app.memory import text as T
    from app.memory.store import vec_to_blob

    stack, packet = _owned_packet(context, packet_id, world)
    title, summary = T.normalize(payload.title), T.normalize(payload.summary)
    if not title or not summary or summary.startswith("〔待核"):
        raise HTTPException(422, "请填写核对后的标题和经过")

    def check(row):
        record = stack.db.query_one("SELECT status,detail FROM summary_reviews WHERE episode_id=?", (packet_id,))
        if (not record or record["status"] not in {"pending", "suggested"} or row["archived"]
                or row["compression_level"] or row["pinned"] or row["title"] != payload.expectedTitle
                or row["summary"] != payload.expectedSummary or not json.loads(record["detail"]).get("held")):
            raise HTTPException(409, "记忆包已变化、已固定或无需确认，请刷新后核对")
        return json.loads(record["detail"])

    check(packet)
    vectors = await stack.consolidator._embed([f"{title} {summary}"])
    with stack.db.write():
        _, current = _owned_packet(context, packet_id, world)
        data = check(current)
        data.update(held=False, manualAt=datetime.now().isoformat(timespec="seconds"),
                    originalReason=data.get("reason"), reason="已按人工核对的经过更新")
        stack.store.update_episode(packet_id, title=title, summary=summary)
        if vectors:
            stack.db.execute("UPDATE episodes SET embedding=? WHERE id=? AND world_id=?",
                             (vec_to_blob(vectors[0]), packet_id, stack.world_id))
        stack.db.execute("UPDATE summary_reviews SET status='manual',detail=? WHERE episode_id=?",
                         (json.dumps(data, ensure_ascii=False), packet_id))
        _invalidate_portrait(stack, packet_id)
    return {"ok": True, "embeddingReady": bool(vectors)}


def _invalidate_portrait(stack, packet_id):
    key = f"portrait:{stack.world_id}"
    if packet_id in json.loads(stack.db.get_meta(key + ":source_ids") or "[]"):
        stack.db.set_meta(key + ":input", "")
        stack.db.set_meta(key + ":source_ids", "[]")
        stack.refresh_portrait()


@router.post("/{packet_id}/review/undo")
async def undo_review(context: Ctx, packet_id: int, world: str = "") -> dict[str, Any]:
    from app.memory.store import vec_to_blob
    from app.memory.summary_review import details

    stack, packet = _owned_packet(context, packet_id, world)
    review = details(stack, packet)
    if not review or not review["canUndo"]:
        raise HTTPException(409, "摘要已变更、固定、归档或已撤销，请刷新后核对")
    before = review["before"]
    vectors = await stack.consolidator._embed([f"{packet['title']} {before}"])
    with stack.db.write():
        _, current = _owned_packet(context, packet_id, world)
        latest = details(stack, current)
        if latest != review or current["title"] != packet["title"]:
            raise HTTPException(409, "记忆包已变化，未覆盖新内容")
        stack.store.update_episode(packet_id, summary=before)
        _invalidate_portrait(stack, packet_id)
        if vectors:
            stack.db.execute("UPDATE episodes SET embedding=? WHERE id=? AND world_id=?",
                             (vec_to_blob(vectors[0]), packet_id, stack.world_id))
        stack.db.execute("UPDATE summary_reviews SET status='reverted',reverted_at=? WHERE episode_id=?",
                         (datetime.now().isoformat(timespec="seconds"), packet_id))
    return {"ok": True, "embeddingReady": bool(vectors)}


@router.get("/{packet_id}")
async def packet_detail(context: Ctx, packet_id: int, world: str = Query(default="")) -> dict[str, Any]:
    stack, row = _owned_packet(context, packet_id, world)
    db = stack.db
    from app.memory.summary_review import clarification, details

    data = _summary(row)
    data["clarification"] = clarification(db, stack.world_id, packet_id)
    data["review"] = details(stack, row)
    data["eventElements"] = json.loads(row["event_elements"] or "{}")
    data["quotes"] = _tags(row["quotes_json"])
    data["unresolved"] = _tags(row["unresolved_json"])
    data["sensory"] = str(row["sensory"])
    data["location"] = str(row["location"])
    data["people"] = _tags(row["people_json"])
    data["rawArchiveRef"] = str(row["raw_archive_ref"])

    neighbour_ids = {row["time_prev_id"], row["time_next_id"], *_ids(row["content_link_ids"])}
    neighbours = [int(item) for item in neighbour_ids if item is not None]
    data["neighbours"] = (
        [
            {"id": int(item["id"]), "title": str(item["title"]), "day": str(item["day"])}
            for item in db.query(
                "SELECT id, title, day FROM episodes WHERE id IN ("
                + ",".join("?" * len(neighbours))
                + ") AND world_id = ?",
                [*neighbours, stack.world_id],
            )
        ]
        if neighbours
        else []
    )
    return data


@router.get("/{packet_id}/archive")
async def packet_archive(
    context: Ctx, packet_id: int, limit: int = Query(default=100, ge=1, le=400),
    offset: int = Query(default=0, ge=0), world: str = Query(default=""),
) -> dict[str, Any]:
    _, row = _owned_packet(context, packet_id, world)
    ref = str(row["raw_archive_ref"] or "")
    if not ref:
        return {"ref": "", "items": [], "total": 0, "status": "legacy",
                "reason": "这条记忆没有保存原文（旧记忆）"}
    try:
        items = verify_raw_archive(context.settings.data_dir, ref)
    except (OSError, ValueError, EOFError, UnicodeError) as exc:
        raise HTTPException(status_code=503, detail="原始对话暂时不可读，原记录已保留") from exc
    return {"ref": ref, "items": items[offset:offset + limit], "total": len(items), "status": "ok"}


@router.patch("/{packet_id}")
async def patch_packet(
    context: Ctx, packet_id: int, payload: PacketPatch, world: str = Query(default="")
) -> dict[str, Any]:
    stack, _ = _owned_packet(context, packet_id, world)
    changes = payload.model_dump(exclude_none=True)
    if not changes:
        return {"ok": True, "changed": False}
    with stack.db.write():
        stack.store.update_episode(packet_id, **changes)
        stack.db.execute(
            "UPDATE summary_reviews SET status='manual',detail=json_set(detail,'$.held',json('false')) "
            "WHERE episode_id=? AND status IN ('pending','suggested')", (packet_id,))
        _invalidate_portrait(stack, packet_id)
    return {"ok": True, "changed": True}


@router.post("/{packet_id}/pin")
async def pin_packet(
    context: Ctx, packet_id: int, payload: PinIn, world: str = Query(default=""),
) -> dict[str, Any]:
    stack, _ = _owned_packet(context, packet_id, world)
    result = stack.db.execute(
        "UPDATE episodes SET pinned = ?, lock_reason = ?, locked_at = ? WHERE id = ? AND world_id = ?",
        (
            1 if payload.pinned else 0,
            "手动固定" if payload.pinned else "",
            datetime.now().isoformat(timespec="seconds") if payload.pinned else "",
            packet_id,
            stack.world_id,
        ),
    )
    if not result.rowcount:
        raise HTTPException(status_code=404, detail="没有这条记忆包")
    return {"ok": True, "pinned": payload.pinned}
