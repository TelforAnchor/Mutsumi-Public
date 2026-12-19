"""主线和背景底账仅供已鉴权的控制台使用。"""

from contextlib import contextmanager

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.admin.api import Ctx
from app.life import main_arcs as arcs
from app.life import world_ledger as book

router = APIRouter(prefix="/api/main-arcs", tags=["main-arcs"])


class ArcIn(BaseModel):
    title: str
    premise: str
    notes: str = Field("", max_length=2000)


class EditIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = None
    premise: str | None = None
    notes: str | None = None
    paused: bool | None = None


class BeatIn(BaseModel):
    note: str


class PreviewIn(BaseModel):
    climax_summary: str


class SettlementIn(BaseModel):
    proposal: dict


class EntryIn(BaseModel):
    category: str
    title: str
    detail: str


@contextmanager
def checked():
    try:
        yield
    except KeyError as exc:
        raise HTTPException(404, "记录不存在或缺少必填字段") from exc
    except (TypeError, ValueError, OverflowError) as exc:
        raise HTTPException(409, str(exc)) from exc


def public(arc):
    return {k: v for k, v in arc.items() if k not in ("rollback_snapshot", "signal_key")}


def models(ctx):
    return getattr(ctx, "models", None) or getattr(getattr(ctx.memory, "consolidator", None), "models", None)


@router.get("")
def listing(context: Ctx):
    with checked():
        data = arcs.listing(context.memory)
        return {**data, "arcs": [public(a) for a in data["arcs"]]}


@router.post("")
def create(context: Ctx, payload: ArcIn):
    with checked():
        return arcs.create_arc(context.memory, **payload.model_dump(), now=context.clock.now())


@router.post("/scan")
async def scan(context: Ctx):
    with checked():
        draft = await arcs.detect_drafts(context.memory, models(context), context.clock.now())
        return {"draft": public(draft) if draft else None}


@router.get("/ledger")
def ledger(context: Ctx):
    with checked():
        return book.ledger(context.memory)


@router.get("/ledger/{entry_id}")
def detail_entry(context: Ctx, entry_id: str):
    with checked():
        return book.find(book.ledger(context.memory)["entries"], entry_id)


@router.post("/ledger")
def add_entry(context: Ctx, payload: EntryIn):
    with checked():
        return book.change_entry(context.memory, payload.model_dump(), context.clock.now())


@router.put("/ledger/{entry_id}")
def edit_entry(context: Ctx, entry_id: str, payload: EntryIn):
    with checked():
        return book.change_entry(
            context.memory, {"id": entry_id, "action": "update", **payload.model_dump()}, context.clock.now()
        )


@router.delete("/ledger/{entry_id}")
def delete_entry(context: Ctx, entry_id: str):
    with checked():
        return book.change_entry(context.memory, {"id": entry_id, "action": "delete"}, context.clock.now())


@router.post("/ledger/{entry_id}/{action}")
def archive_entry(context: Ctx, entry_id: str, action: str):
    if action not in ("archive", "restore"):
        raise HTTPException(400, "请选择归档或恢复")
    with checked():
        return book.change_entry(context.memory, {"id": entry_id, "action": action}, context.clock.now())


@router.get("/{arc_id}")
def detail(context: Ctx, arc_id: str):
    with checked():
        return public(book.find(arcs.listing(context.memory)["arcs"], arc_id))


@router.put("/{arc_id}")
def edit(context: Ctx, arc_id: str, payload: EditIn):
    with checked():
        return public(
            arcs.update_arc(
                context.memory, arc_id, "edit", context.clock.now(), **payload.model_dump(exclude_none=True)
            )
        )


@router.post("/{arc_id}/confirm")
def confirm(context: Ctx, arc_id: str):
    with checked():
        return public(arcs.confirm_draft(context.memory, arc_id, context.clock.now()))


@router.post("/{arc_id}/dismiss")
def dismiss(context: Ctx, arc_id: str):
    with checked():
        return public(arcs.dismiss_draft(context.memory, arc_id, context.clock.now()))


@router.post("/{arc_id}/beats")
def beat(context: Ctx, arc_id: str, payload: BeatIn):
    with checked():
        return public(arcs.append_beat(context.memory, arc_id, payload.note, context.clock.now()))


@router.post("/{arc_id}/preview")
async def preview(context: Ctx, arc_id: str, payload: PreviewIn):
    with checked():
        return await arcs.preview_settlement(
            context.memory, models(context), arc_id, payload.climax_summary, context.clock.now()
        )


@router.post("/{arc_id}/settle")
def settle(context: Ctx, arc_id: str, payload: SettlementIn):
    with checked():
        return public(
            arcs.apply_settlement(
                context.memory, arc_id, payload.proposal, context.settings.data_dir, context.clock.now()
            )
        )


@router.post("/{arc_id}/rollback")
def rollback(context: Ctx, arc_id: str):
    with checked():
        return public(arcs.rollback_settlement(context.memory, arc_id, context.clock.now()))
