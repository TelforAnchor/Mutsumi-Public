"""Personal tasks and private attention history, behind the normal console auth."""
import json
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.admin.api import Ctx
from app.companion import affairs, desk, invitations, rhythm
from app.life import belongings, pace, reminder_delivery

router = APIRouter(prefix="/api/desk", tags=["desk"])
PREFS = ("autonomy_activity_enabled","autonomy_continuity","autonomy_curiosity_traces","event_autonomy_enabled","autonomy_limits_enabled","autonomy_album_enabled",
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
    partner = context.access.owner() if getattr(context, "access", None) else None
    role = stack.role_snapshot(now)
    from app.companion.continuity import journal, sparks
    private = json.loads(stack.db.get_meta(f"private-life:{stack.world_id}") or "{}")
    return {"privateSlot": rhythm.private_slot(role, private), "privateReturn": private.get("return_at", 0),
            "sparks": sparks(stack, now), "privateChecks": private.get("checks", [])[::-1], "continuity": journal(stack, now), "items": rows, "photos": desk.photos(stack), "now": now.isoformat(),
            "deliveryChecks": reminder_delivery.checks(stack.db, stack.world_id, partner.key) if partner else [],
            "pace": {**role.pace, "activity": role.character.activity,
                     "enabled": not stack.db.get_meta(f"pace-paused:{stack.world_id}"),
                     "inviting": not stack.db.get_meta(f"invitation-off:{stack.world_id}")},
            "invitations": invitations.recent(stack, partner.key, now) if partner else [],
            "proposals": affairs.proposals(stack, rows, now), "questions": affairs.pending_questions(stack, now),
            "promiseEnabled": context.settings.day_assistant_enabled and context.settings.proactive_enabled,
            "settings":{k:getattr(context.settings,k) for k in PREFS},
            "last":json.loads(stack.db.get_meta(f"autonomy:{stack.world_id}") or "{}")}


class PaceChange(BaseModel):
    action: Literal["sleep", "reset", "review", "invite", "dismiss"]
    start: datetime | None = None
    end: datetime | None = None
    enabled: bool | None = None
    message: int | None = None


@router.put("/pace")
def edit_pace(context: Ctx, body: PaceChange):
    stack, now = context.memory, context.clock.now()
    with stack.db.write():
        try:
            if body.action == "sleep":
                if not body.start or not body.end:
                    raise ValueError("请填写睡眠起止时间")
                pace.correct(stack, now, body.start, body.end)
            elif body.action == "reset":
                pace.correct(stack, now, None, None)
            elif body.action == "dismiss":
                invitations.dismiss(stack, owner(context), now, body.message)
            else:
                if body.enabled is None:
                    raise ValueError("请选择是否启用")
                flag = "pace-paused" if body.action == "review" else "invitation-off"
                stack.db.set_meta(f"{flag}:{stack.world_id}", "" if body.enabled else "1")
            affairs.changed(stack.db, stack.world_id)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
    return {"ok": True}


def datetime_valid(r, now):
    return datetime.fromisoformat(r["at"]) > now


@router.post("")
def manage(context: Ctx, body: desk.Entry):
    try:
        return desk.apply(context.memory, owner(context), body, context.clock.now(), manual=True)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


class Link(BaseModel):
    id: str
    revision: int
    kind: Literal["care", "followup", "plan", "reminder"]
    target: int
    version: int | float
    detach: bool = False


@router.post("/link")
def link_entry(context: Ctx, body: Link):
    try:
        return affairs.link(context.memory, body.id, body.revision, body.kind, body.target,
                            body.version, body.detach, context.clock.now())
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/deliveries/{reminder_id}/ack")
def acknowledge_delivery(context: Ctx, reminder_id: int):
    stack = context.memory
    if not reminder_delivery.acknowledge(stack.db, stack.world_id, owner(context), reminder_id, context.clock.now()):
        raise HTTPException(404, "找不到待核对的投递记录")
    return {"ok": True}


@router.post("/questions/{question_id}/dismiss")
def dismiss(context: Ctx, question_id: int):
    if not affairs.dismiss_question(context.memory.db, context.memory.world_id, question_id):
        raise HTTPException(409, "这个问题已处理")
    return {"ok": True}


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


@router.get("/calendar")
def calendar(context: Ctx, month: str = ""):
    from app.companion import album
    try:
        return album.calendar(context.memory, context.clock.now(), month)
    except ValueError as exc:
        raise HTTPException(422, "月份无效") from exc


class AlbumChange(BaseModel):
    op: Literal["favorite", "group", "hidden", "enabled", "kept"]
    id: str = Field(default="", max_length=48)
    month: str = Field(default="", max_length=7)
    enabled: bool = False
    group: str = Field(default="", max_length=40)
    revision: int = Field(default=0, ge=0)


@router.put("/calendar")
def change_album(context: Ctx, body: AlbumChange):
    from app.companion import album
    try:
        album.annotate(context.memory, context.clock.now(), body)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"ok": True}
