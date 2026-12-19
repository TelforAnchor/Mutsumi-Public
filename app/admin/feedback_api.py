"""R41 聊天反馈接口：赞/踩落盘与 SFT/DPO 导出。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.admin.api import Ctx
from app.memory.feedback import FeedbackStore

router = APIRouter(prefix="/api/memory/feedback", tags=["feedback"])

ROOT = Path(__file__).resolve().parents[2]


class FeedbackIn(BaseModel):
    message_key: str = Field(min_length=1, max_length=240)
    rating: Literal["up", "down"]
    message_id: int | None = None
    event_id: str | None = Field(default=None, max_length=240)
    conversation_id: str | None = Field(default=None, max_length=240)
    scene: str | None = Field(default=None, max_length=80)
    user_text: str | None = Field(default=None, max_length=16000)
    assistant_text: str | None = Field(default=None, max_length=32000)
    defect_tags: list[str] | None = None
    ideal_rewrite: str | None = Field(default=None, max_length=8000)
    note: str | None = Field(default=None, max_length=4000)


def _world(context: Ctx, world: str = "") -> str:
    return (world or "").strip() or context.memory.world_id


def _relative_path(path: Path, data_dir: Path) -> str:
    resolved = path.resolve()
    for base in (Path(data_dir).resolve().parent, Path.cwd().resolve(), ROOT.resolve()):
        try:
            return resolved.relative_to(base).as_posix()
        except ValueError:
            continue
    return resolved.as_posix()


@router.get("")
def list_feedback(
    context: Ctx,
    world: str = Query(default=""),
    rating: Literal["up", "down"] | None = Query(default=None),
) -> dict[str, Any]:
    store = FeedbackStore(context.memory.db, _world(context, world))
    return store.listing(rating=rating)


@router.post("")
def submit_feedback(
    context: Ctx,
    payload: FeedbackIn,
    world: str = Query(default=""),
) -> dict[str, Any]:
    store = FeedbackStore(context.memory.db, _world(context, world))
    try:
        item = store.upsert(
            message_key=payload.message_key,
            rating=payload.rating,
            message_id=payload.message_id,
            event_id=payload.event_id or "",
            conversation_id=payload.conversation_id,
            scene=payload.scene,
            user_text=payload.user_text,
            assistant_text=payload.assistant_text,
            defect_tags=payload.defect_tags,
            ideal_rewrite=payload.ideal_rewrite,
            note=payload.note,
            provided=set(payload.model_fields_set),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"ok": True, **item, "item": item}


@router.delete("/{message_key}")
def delete_feedback(
    context: Ctx,
    message_key: str,
    world: str = Query(default=""),
) -> dict[str, Any]:
    store = FeedbackStore(context.memory.db, _world(context, world))
    if not store.delete(message_key):
        raise HTTPException(status_code=404, detail="反馈不存在")
    return {"ok": True}


@router.post("/export")
def export_feedback(
    context: Ctx,
    world: str = Query(default=""),
) -> dict[str, Any]:
    store = FeedbackStore(context.memory.db, _world(context, world))
    target = Path(context.settings.data_dir) / "eval_datasets" / "feedback_dpo.jsonl"
    try:
        stats = store.export_jsonl(target)
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"导出失败：{exc}") from exc
    relative = _relative_path(target, Path(context.settings.data_dir))
    return {
        "ok": True,
        "sft_chosen": stats["sft_chosen"],
        "dpo_pairs": stats["dpo_pairs"],
        "records": stats["records"],
        "path": relative,
        "relative_path": relative,
    }
