"""相处习惯候选、依据与人工应用，不允许自动改写基础人设。"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.admin.api import Ctx
from app.memory.adaptation import AdaptationStore
from app.memory.habit_maintenance import preview_organization

router = APIRouter(tags=["adaptation"])
legacy = APIRouter(prefix="/api/memory/adaptation")


class FreezeIn(BaseModel):
    frozen: bool


class ActionIn(BaseModel):
    action: Literal["apply", "reject", "revoke", "lock", "unlock", "restore", "delete"]
    expected_revision: int | None = Field(default=None, ge=1)


class HabitIn(BaseModel):
    domain: str
    trigger: str = Field(min_length=1, max_length=60)
    behavior: str = Field(min_length=1, max_length=120)
    reason: str = Field(default="由用户在网页中指定", min_length=1, max_length=200)
    expected_revision: int | None = Field(default=None, ge=1)
    activate: bool = False
    tier: Literal["habit", "milestone"] | None = None
    locked: bool = False


class UndoIn(BaseModel):
    expected_revision: int | None = Field(default=None, ge=1)


class MaintenanceIn(BaseModel):
    expected_version: int = Field(ge=0)


@legacy.post("/maintenance/undo")
async def undo_maintenance(context: Ctx, payload: MaintenanceIn, world: str = Query(default="")):
    from app.memory.habit_maintenance import undo

    try:
        return undo(_store(context, world), payload.expected_version, context.clock.now())
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@legacy.post("/maintenance/apply")
async def confirm_maintenance(context: Ctx, payload: MaintenanceIn, world: str = Query(default="")):
    from app.memory.habit_maintenance import apply

    store = _store(context, world)
    try:
        with store.db.write():
            result = apply(
                store,
                store.snapshot().get("maintenance_proposals", []),
                data_dir=context.settings.data_dir,
                now=context.clock.now(),
                expected_version=payload.expected_version,
                automatic=False,
            )
            data = store.snapshot()
            data["maintenance_proposals"] = []
            store._save(data)
        return result
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def _store(context: Ctx, world: str) -> AdaptationStore:
    stack = context.memory.for_world(world) if world else context.memory
    return AdaptationStore(stack.db, stack.world_id)


@legacy.get("")
async def listing(context: Ctx, world: str = Query(default="")):
    try:
        return {
            **_store(context, world).listing(context.settings.data_dir),
            "auto_apply": getattr(context.settings, "adaptation_auto_apply", True),
        }
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@legacy.post("/freeze")
async def freeze(context: Ctx, payload: FreezeIn, world: str = Query(default="")):
    try:
        return _store(context, world).freeze(payload.frozen, now=context.clock.now())
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@legacy.post("/review")
async def review(
    context: Ctx,
    world: str = Query(default=""),
    scope: Literal["recent", "history"] = Query(default="recent"),
):
    stack = context.memory.for_world(world) if world else context.memory
    return await _store(context, world).review(
        stack.consolidator.models,
        data_dir=context.settings.data_dir,
        now=context.clock.now(),
        force=True,
        scope=scope,
        auto_apply=getattr(context.settings, "adaptation_auto_apply", True),
    )


@legacy.post("")
async def create(context: Ctx, payload: HabitIn, world: str = Query(default="")):
    try:
        return _store(context, world).create_manual(
            payload.model_dump(exclude_none=True), activate=payload.activate, now=context.clock.now()
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@legacy.put("/{item_id}")
async def edit(context: Ctx, item_id: str, payload: HabitIn, world: str = Query(default="")):
    try:
        return _store(context, world).edit(
            item_id,
            payload.model_dump(exclude_none=True),
            now=context.clock.now(),
            expected_revision=payload.expected_revision,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="相处习惯不存在") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@legacy.post("/{item_id}/undo-edit")
async def undo(context: Ctx, item_id: str, payload: UndoIn, world: str = Query(default="")):
    try:
        return _store(context, world).edit(
            item_id, {}, undo=True, now=context.clock.now(), expected_revision=payload.expected_revision
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="相处习惯不存在") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@legacy.post("/{item_id}/action")
async def action(context: Ctx, item_id: str, payload: ActionIn, world: str = Query(default="")):
    try:
        return _store(context, world).act(
            item_id,
            payload.action,
            data_dir=context.settings.data_dir,
            now=context.clock.now(),
            expected_revision=payload.expected_revision,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="相处习惯不存在") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


class OrganizeIn(BaseModel):
    dry_run: bool = True
    expected_version: int | None = None
    operations: list[dict] | None = None


@router.post("/api/adaptation/organize")
@legacy.post("/organize")
async def organize_habits(context: Ctx, payload: OrganizeIn, world: str = Query(default="")):
    try:
        if payload.operations is not None and payload.expected_version is None:
            raise ValueError("应用预览需要档案版本")
        store = _store(context, world)
        if payload.dry_run and payload.operations is None:
            return await preview_organization(
                store,
                getattr(context, "models", None),
                now=context.clock.now(),
                expected_version=payload.expected_version,
            )
        return store.organize(now=context.clock.now(), **payload.model_dump())
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


router.include_router(legacy)
