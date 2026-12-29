"""计划与提醒的后台接口。"""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.admin.api import Ctx
from app.life import plan_lifecycle as L
from app.life import plans as P

router = APIRouter(prefix="/api/plans", tags=["plans"])


class PlanIn(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    detail: str = ""
    steps: list[str] = Field(default_factory=list)
    cadence_hours: int = Field(default=24, ge=1, le=720)


class PlanPatch(BaseModel):
    title: str | None = None
    steps: list[str] | None = None
    status: str | None = None
    cadence_hours: int | None = Field(default=None, ge=1, le=720)
    check_enabled: bool | None = None
    expected_revision: int | None = None


class ReminderIn(BaseModel):
    wake: bool = False
    at: datetime
    text: str = Field(min_length=1, max_length=200)
    conversation_id: str = ""
    plan_id: int | None = None


class UndoIn(BaseModel):
    expected_revision: int


class ReviewItem(BaseModel):
    id: int
    expected_revision: int


class ReviewIn(BaseModel):
    items: list[ReviewItem] = Field(min_length=1, max_length=100)


class SemanticPreviewIn(BaseModel):
    history: bool = True


class SemanticApplyIn(BaseModel):
    review_id: str
    plan_ids: list[int] = Field(min_length=1, max_length=8)


@router.get('/semantic-review')
async def semantic_state(context: Ctx, world: str = Query(default='')):
    from app.life.semantic_review import PlanReview

    stack = context.memory.for_world(world) if world else context.memory
    return PlanReview(stack).state()


@router.post('/semantic-review')
async def semantic_preview(context: Ctx, payload: SemanticPreviewIn, world: str = Query(default='')):
    stack = context.memory.for_world(world) if world else context.memory
    conversation = stack.active_conversation()
    if not conversation:
        raise HTTPException(status_code=400, detail='当前分区没有可核对的对话')
    return await stack.review_plans(conversation, force=True, history=payload.history, dry_run=True)


@router.post('/semantic-review/apply')
async def semantic_apply(context: Ctx, payload: SemanticApplyIn, world: str = Query(default='')):
    from app.life.semantic_review import PlanReview

    stack = context.memory.for_world(world) if world else context.memory
    async with stack._continuity_lock:
        review = PlanReview(stack)
        state = review.state()
        if state.get('review_id') != payload.review_id:
            raise HTTPException(status_code=409, detail='复盘结果已更新，请刷新后确认')
        selected = [value for value in state.get('updates', []) if value['plan_id'] in payload.plan_ids]
        result = review.apply(selected, state['conversation_id'], payload.review_id, confirmed=True)
        previous = {r['plan_id']: r for r in state.get('results', [])}
        previous.update({r['plan_id']: r for r in result})
        state['results'] = list(previous.values())
        review._save(state)
        return {'ok': True, 'results': result}


@router.get("")
async def list_plans(
    context: Ctx, world: str = Query(default=""), includeDone: bool = False
) -> dict[str, Any]:
    world_id = world or context.memory.world_id
    partner = context.access.owner()
    historical = context.memory.db.query(
        "SELECT at,text FROM reminders WHERE conversation_id=? AND world_id<>? ORDER BY at DESC,id DESC",
        (partner.key, world_id),
    ) if partner else []
    return {
        "historicalReminders": [dict(row) for row in historical],
        "items": [{**asdict(plan), 'occurrences': json.loads(context.memory.db.get_meta(f'plan_occurrences:{plan.id}:{world_id}') or '[]')}
                  for plan in P.list_plans(context.memory.db, world_id, include_done=includeDone)],
        "reminders": [
            {**asdict(item), "wake": P.wake_allowed(context.memory.db, item.id)}
            for item in P.pending_reminders(context.memory.db, limit=20, world_id=world_id)
            if not item.sent and item.world_id == world_id
        ],
        "world": world_id,
    }


@router.post("")
async def create_plan(context: Ctx, payload: PlanIn, world: str = Query(default="")) -> dict[str, Any]:
    previous = {p.id for p in P.list_plans(context.memory.db, world or context.memory.world_id, include_done=True)}
    plan_id = P.add_plan(
        context.memory.db,
        world or context.memory.world_id,
        payload.title,
        detail=payload.detail,
        steps=payload.steps,
        cadence_hours=payload.cadence_hours,
    )
    if not plan_id:
        raise HTTPException(status_code=400, detail="标题不能为空")
    return {"ok": True, "id": plan_id, "existing": plan_id in previous}


@router.get("/duplicates")
async def duplicate_plans(context: Ctx, world: str = Query(default="")) -> dict[str, Any]:
    return {"items": L.duplicate_groups(context.memory.db, world or context.memory.world_id)}


@router.post("/reconcile")
async def reconcile_plans(context: Ctx, payload: ReviewIn, world: str = Query(default="")) -> dict[str, Any]:
    try:
        with context.memory.db.write():
            for item in payload.items:
                _require_owned(context, "plans", item.id, world)
                P.update_plan(context.memory.db, item.id, status="done", source_ref="web:history-review",
                              expected_revision=item.expected_revision)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"ok": True, "count": len(payload.items)}


@router.patch("/{plan_id}")
async def patch_plan(context: Ctx, plan_id: int, payload: PlanPatch, world: str = Query(default="")) -> dict[str, Any]:
    _require_owned(context, "plans", plan_id, world)
    try:
        changed = P.update_plan(context.memory.db, plan_id, **payload.model_dump(exclude_none=True))
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not changed:
        raise HTTPException(status_code=404, detail="没有这条计划")
    return {"ok": True}


@router.get("/{plan_id}/history")
async def plan_history(context: Ctx, plan_id: int, world: str = Query(default="")) -> dict[str, Any]:
    _require_owned(context, "plans", plan_id, world)
    return {"items": L.history(context.memory.db, world or context.memory.world_id, plan_id)}


@router.post("/{plan_id}/undo")
async def undo_plan(context: Ctx, plan_id: int, payload: UndoIn, world: str = Query(default="")) -> dict[str, Any]:
    _require_owned(context, "plans", plan_id, world)
    try:
        changed = L.undo(context.memory.db, world or context.memory.world_id, plan_id, payload.expected_revision)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not changed:
        raise HTTPException(status_code=400, detail="没有可撤销的修改")
    return {"ok": True}


@router.delete("/{plan_id}")
async def delete_plan(context: Ctx, plan_id: int, world: str = Query(default="")) -> dict[str, Any]:
    _require_owned(context, "plans", plan_id, world)
    if not P.delete_plan(context.memory.db, plan_id):
        raise HTTPException(status_code=404, detail="没有这条计划")
    return {"ok": True}


@router.post("/reminders")
async def create_reminder(context: Ctx, payload: ReminderIn, world: str = Query(default="")) -> dict[str, Any]:
    world_id = world or context.memory.world_id
    partner = context.access.owner()
    if not partner or partner.world_id != world_id or payload.conversation_id not in ("", partner.key):
        raise HTTPException(status_code=400, detail="提醒只能发给已绑定的本人私聊")
    recipient = partner.key
    try:
        if payload.plan_id is None and getattr(context.settings, "day_assistant_enabled", False):
            from app.companion import desk
            now = context.clock.now()
            at = payload.at if payload.at.tzinfo else payload.at.replace(tzinfo=now.tzinfo)
            item = desk.apply(context.memory, recipient, desk.Entry(action="add", kind="reminder",
                              at=at.isoformat(), title=payload.text, punctual=payload.wake), now, manual=True)
            reminder_id = item["reminder"]
        else:
            reminder_id = P.add_reminder(context.memory.db, world_id, recipient, payload.at, payload.text,
                                         plan_id=payload.plan_id, wake=payload.wake, timezone=context.settings.timezone)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "id": reminder_id}


@router.delete("/reminders/{reminder_id}")
async def delete_reminder(context: Ctx, reminder_id: int, world: str = Query(default="")) -> dict[str, Any]:
    _require_owned(context, "reminders", reminder_id, world)
    from app.companion import desk
    stack = context.memory.for_world(world) if world else context.memory
    conversation = stack.db.scalar("SELECT conversation_id FROM reminders WHERE id=? AND world_id=?",
                                   (reminder_id, stack.world_id))
    try:
        if not desk.cancel_reminder(stack, conversation, reminder_id, context.clock.now()):
            raise HTTPException(status_code=404, detail="没有这条提醒")
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"ok": True}


def _require_owned(context: Any, table: str, row_id: int, world: str) -> None:
    if table not in {"plans", "reminders"}:
        raise ValueError(table)
    if context.memory.db.query_one(f"SELECT id FROM {table} WHERE id=? AND world_id=?", (row_id, world or context.memory.world_id)) is None:
        raise HTTPException(status_code=404, detail="当前分区没有这条记录")
