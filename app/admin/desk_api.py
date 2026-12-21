"""Personal tasks and private attention history, behind the normal console auth."""
import json
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.admin.api import Ctx
from app.companion import desk
from app.life import belongings

router = APIRouter(prefix="/api/desk", tags=["desk"])
PREFS = ("event_autonomy_enabled","autonomy_limits_enabled","autonomy_album_enabled",
         "autonomy_care","autonomy_curiosity","autonomy_depth","autonomy_share",
         "day_assistant_enabled","day_infer_enabled","schedule_reading_daily_max",
         "moments_daily_max","proactive_daily_max","schedule_reading_enabled","moments_enabled","proactive_enabled")


def owner(context):
    contact = context.access.owner()
    if not contact:
        raise HTTPException(409, "请先绑定伴侣")
    return contact.key


@router.get("")
def overview(context: Ctx, phone: bool = False):
    stack, now = context.memory, context.clock.now()
    rows = desk.entries(stack)
    if phone:
        return {"items": [{k:r[k] for k in ("id","revision","kind","title","at","repeat","device","check_clock")}
                          for r in rows if r["check_clock"] or (r["status"] == "active" and r["device"] and
                          r["device"] != "expired" and datetime_valid(r, now))]}
    return {"items":rows, "photos":desk.photos(stack), "now":now.isoformat(),
            "settings":{k:getattr(context.settings,k) for k in PREFS},
            "last":json.loads(stack.db.get_meta(f"autonomy:{stack.world_id}") or "{}")}


def datetime_valid(r, now):
    from datetime import datetime
    return datetime.fromisoformat(r["at"]) > now


@router.post("")
def manage(context: Ctx, body: desk.Entry):
    try:
        return desk.apply(context.memory, owner(context), body, context.clock.now(), manual=True)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


class DeviceStatus(BaseModel):
    id: str
    revision: int
    state: Literal["requested", "confirmed", "failed", "checked"]


@router.post("/device")
def device(context: Ctx, body: DeviceStatus):
    try:
        return desk.dispatch(context.memory, body.id, body.revision, body.state, context.clock.now())
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/objects")
def objects(context: Ctx, history: bool = False):
    return belongings.view(context.memory, context.clock.now(), history=history)


@router.post("/objects")
def save_object(context: Ctx, body: belongings.Observation):
    from uuid import uuid4

    now = context.clock.now()
    stack = context.memory
    try:
        belongings.observe(stack, stack.role_snapshot(now), now, body, f"web:{uuid4().hex}", origin="后台")
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return belongings.view(stack, now)
