"""事件/作品专名库后台接口。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.admin.api import Ctx
from app.memory.nouns import add_noun, delete_noun, list_nouns, update_noun

router = APIRouter(prefix="/api/memory/nouns", tags=["nouns"])


class NounIn(BaseModel):
    term: str = Field(min_length=1, max_length=60)
    category: str = Field(default="未分类", max_length=30)
    aliases: list[str] = Field(default_factory=list)


class NounPatch(BaseModel):
    term: str | None = Field(default=None, min_length=1, max_length=60)
    category: str | None = Field(default=None, max_length=30)
    aliases: list[str] | None = None
    pinned: bool | None = None
    enabled: bool | None = None


def _stack(context: Ctx, world: str):
    return context.memory.for_world(world) if world else context.memory


@router.get("")
async def get_nouns(context: Ctx, world: str = Query(default="")) -> dict[str, Any]:
    stack = _stack(context, world)
    return {"items": list_nouns(stack.db, stack.world_id), "world": stack.world_id}


@router.post("")
async def create_noun(context: Ctx, payload: NounIn, world: str = Query(default="")) -> dict[str, Any]:
    stack = _stack(context, world)
    noun_id = add_noun(
        stack.db,
        stack.world_id,
        payload.term,
        category=payload.category,
        aliases=payload.aliases,
        source="manual",
    )
    if not noun_id:
        raise HTTPException(status_code=400, detail="专名不能为空，或已经存在")
    return {"ok": True, "id": noun_id}


@router.patch("/{noun_id}")
async def patch_noun(
    context: Ctx, noun_id: int, payload: NounPatch, world: str = Query(default="")
) -> dict[str, Any]:
    stack = _stack(context, world)
    fields = payload.model_dump(exclude_none=True)
    if not fields:
        return {"ok": True, "changed": False}
    if not update_noun(stack.db, stack.world_id, noun_id, **fields):
        raise HTTPException(status_code=404, detail="没有这条专名")
    return {"ok": True, "changed": True}


@router.delete("/{noun_id}")
async def remove_noun(context: Ctx, noun_id: int, world: str = Query(default="")) -> dict[str, Any]:
    stack = _stack(context, world)
    if not delete_noun(stack.db, stack.world_id, noun_id):
        raise HTTPException(status_code=404, detail="没有这条专名")
    return {"ok": True}
