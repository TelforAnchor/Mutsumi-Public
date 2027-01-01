"""生活后台接口：作息、生活线、待分享、意愿底线。

全部即时生效，不需要重启。读接口不调模型，写接口只改 SQLite。
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import timedelta
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.admin.api import Ctx
from app.life import boundaries as B
from app.life import interest_views, interests
from app.life import threads as T
from app.life.dashboard import director_view
from app.life.time import local_time

router = APIRouter(prefix="/api/life", tags=["life"])


def _companion_stack(context: Any, world: str) -> Any:
    return context.memory


@router.get("/companion")
async def companion_status(context: Ctx, world: str = Query(default="")) -> dict[str, Any]:
    stack = _companion_stack(context, world)
    from app.companion.initiative import task_status
    now = context.clock.now()
    view = stack.role_snapshot(now)
    import json
    runs = [dict(row) for row in stack.db.query(
        "SELECT id,created_at,status,prompt_tokens,completion_tokens,steps_json FROM companion_runs"
        " WHERE world_id=? ORDER BY created_at DESC LIMIT 15", (stack.world_id,))]
    for run in runs:
        run["steps"] = json.loads(run.pop("steps_json") or "[]")
    associations = [dict(row) for row in stack.db.query(
        "SELECT m.id, m.iso, e.id AS packet_id, e.title FROM messages m "
        "JOIN episodes e ON e.world_id=m.world_id AND e.id=CASE WHEN json_valid(m.meta_json) "
        "THEN json_extract(m.meta_json,'$.association_id') END "
        "WHERE m.world_id=? AND m.role='assistant' ORDER BY m.id DESC LIMIT 12",
        (stack.world_id,))]
    return {"schedule": {"event": (view.phase or {}).get("event"), "location": (view.phase or {}).get("location")},
            "memory_mode": context.settings.companion_memory_mode, "current": view.public(), "state": view.scene, "tasks": [dict(row, status=task_status(row, now)) for row in stack.db.query(
        "SELECT * FROM companion_tasks WHERE world_id=? ORDER BY id DESC LIMIT 60", (stack.world_id,))],
        "runs": runs, "associations": associations}


class CompanionEdit(BaseModel):
    scene: Literal["remote", "together", "uncertain"]
    location: str = Field(default="", max_length=120)
    revision: int = Field(ge=0)
    minutes: int = Field(default=120, ge=5, le=1440)
    policy: Literal["instant", "locked", "permanent", "keep", "legacy"] = "legacy"
    shared_home: bool | None = None


class SceneRevision(BaseModel):
    revision: int = Field(ge=0)


@router.post("/companion/scene")
async def companion_scene(context: Ctx, payload: CompanionEdit, world: str = Query(default="")) -> dict[str, Any]:
    from app.companion.state import update

    stack = _companion_stack(context, world)
    now = context.clock.now()
    channels = getattr(context, "channels", None)
    if channels and not channels.acquire():
        raise HTTPException(status_code=409, detail="电脑还未取得总控，请等交接完成")
    try:
        override = {"scene": payload.scene, "location": payload.location,
                    "until": (now + timedelta(minutes=payload.minutes)).isoformat()}
        home = {} if payload.shared_home is None else {"shared_home":payload.shared_home}
        if payload.policy == "instant":
            from app.companion.state import _binding, _closed, snapshot
            role = stack.role_snapshot(now)
            patch = _closed(snapshot(stack), now, "correction")
            patch.update(scene=payload.scene, location=payload.location, web_override=None,
                         scene_note="", user_position={}, scene_source="correction")
            if payload.scene == "together":
                place = payload.location.strip() or role.character.location
                owner = context.access.owner()
                patch.update(co_location=place, presence="together", proximity="同处", scene_confirmed_at=now.isoformat(),
                             binding=_binding(place, role, now, source="correction",
                                              conversation=owner.key if owner else "", quote="即时修正"))
            return update(stack, {**patch,**home}, source="correction", now=now, expected_revision=payload.revision)
        if payload.policy == "keep":
            from app.companion.state import _time, snapshot
            previous = snapshot(stack).get("web_override") or {}
            deadline = _time(previous.get("until"), now)
            if not previous.get("locked") or previous.get("permanent") or not deadline or deadline <= now:
                raise ValueError("原限时锁定已失效，请刷新后重新选择。")
            override["until"] = previous["until"]
        if payload.policy in ("locked", "permanent", "keep"):
            if payload.policy == "permanent":
                override.update(permanent=True,until="")
            place = payload.location.strip() or stack.role_snapshot(now).character.location
            override.update(locked=True, location=place, proximity="同处" if payload.scene == "together" else "",
                            co_location=place if payload.scene == "together" else "", scene_note="", farewell_at="",
                            binding={"active": payload.scene == "together", "location": place, "started_at": now.isoformat()})
        return update(stack, {"web_override": override, **home}, source="web", now=now, expected_revision=payload.revision)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    finally:
        if channels:
            channels.release()


@router.post("/companion/scene/undo")
async def companion_scene_undo(context: Ctx, payload: SceneRevision) -> dict[str, Any]:
    from app.companion.state import update

    channels = getattr(context, "channels", None)
    if channels and not channels.acquire():
        raise HTTPException(status_code=409, detail="电脑还未取得总控，请等交接完成")
    try:
        from app.companion.state import release_scene, snapshot
        return update(context.memory, release_scene(snapshot(context.memory),context.clock.now()), source="web_undo",
                      now=context.clock.now(), expected_revision=payload.revision)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    finally:
        if channels:
            channels.release()


@router.post("/companion/tasks/{task_id}/cancel")
async def companion_cancel(context: Ctx, task_id: int, world: str = Query(default="")) -> dict[str, bool]:
    stack = _companion_stack(context, world)
    cursor = stack.db.execute("UPDATE companion_tasks SET status='cancelled' WHERE id=? AND world_id=?"
                              " AND status IN ('pending','ready')", (task_id, stack.world_id))
    return {"ok": bool(cursor.rowcount)}


def _voice_status(context: Any, stack: Any) -> dict[str, Any]:
    from app.voice_policy import VoicePreferences

    result = context.tts.status()
    conversation = stack.active_conversation()
    result.update(VoicePreferences(stack.db, stack.world_id, conversation).status(context.clock.now()))
    result['conversation_id'] = conversation
    return result


# ------------------------------------------------------------------ 请求体


class PauseIn(BaseModel):
    paused: bool = True


class AnchorIn(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    kind: str = Field(default="object", max_length=20)
    named_by: Literal["her", "user"] = "user"


class ShareIn(BaseModel):
    eventIds: list[int] = Field(default_factory=list)


class BoundaryIn(BaseModel):
    tier: Literal["soft", "conditional", "absolute"]
    topic: str = Field(min_length=1, max_length=120)
    condition: str = Field(default="", max_length=200)
    resistance: int = Field(default=3, ge=1, le=5)
    enabled: bool = True


class BoundaryPatch(BaseModel):
    topic: str | None = None
    condition: str | None = None
    resistance: int | None = Field(default=None, ge=1, le=5)
    enabled: bool | None = None


# ------------------------------------------------------------------ 读取


def _thread_payload(db: Any, thread: T.LifeThread) -> dict[str, Any]:
    data = asdict(thread)
    data["anchors"] = T.anchors_for(db, thread.id)
    return data


class InterestChange(BaseModel):
    op: Literal["start", "pause", "resume", "stopped", "redirect", "enable", "disable", "mute_view", "restore_view"]
    view_id: int | None = Field(default=None, gt=0, strict=True)
    next: str = Field(default="", max_length=100)
    why: str = Field(default="", max_length=100)
    revision: int | None = Field(default=None, gt=0, strict=True)
    title: str = Field(default="", max_length=60)


@router.post("/interests")
async def edit_interest(context: Ctx, payload: InterestChange, world: str = Query(default="")):
    stack = context.memory.for_world(world) if world else context.memory
    now = local_time(context.clock.now(), context.settings.timezone)
    if payload.op in {"enable", "disable"}:
        stack.db.set_meta("interest-off:" + stack.world_id, "1" if payload.op == "disable" else "")
        return {"ok": True}
    if payload.op in {"mute_view", "restore_view"}:
        if not interest_views.toggle(stack, payload.revision, payload.view_id, use=payload.op == "restore_view"):
            raise HTTPException(409, "做法已经更新，请刷新后再试")
        return {"ok": True}
    if not interests.apply(stack, now, payload.model_dump(), manual=True):
        raise HTTPException(409, "名称过短、重复或状态已更新，请刷新后再试")
    return {"ok": True}


def interest_activity(stack, now):
    """Observed writes only. A review need not turn into an ongoing interest."""
    from app.companion.continuity import active
    counts = stack.db.query_one("""
        SELECT count(*) FILTER (WHERE kind='personal_review') AS reviews,
               count(*) FILTER (WHERE kind='personal_goal' AND json_extract(details_json,'$.op')='start'
                                AND coalesce(json_extract(details_json,'$.manual'),0)=0) AS starts,
               count(*) FILTER (WHERE kind='interest_view') AS views
        FROM life_events WHERE kind IN ('personal_review','personal_goal','interest_view')
          AND at BETWEEN ? AND ? AND json_valid(details_json) AND json_extract(details_json,'$.world_id')=?
    """, ((now - timedelta(days=7)).isoformat(), now.isoformat(), stack.world_id))
    return dict(counts, canReview=active(stack) and interests.enabled(stack))


@router.get("/overview")
async def overview(context: Ctx, world: str = Query(default="")) -> dict[str, Any]:
    stack = context.memory.for_world(world) if world else context.memory
    # 后台第一次打开时就该看得到默认生活线/底线，不必等心跳
    T.ensure_defaults(stack.db, now=local_time(context.clock.now(), context.settings.timezone))
    B.ensure_defaults(stack.db)
    now = context.clock.now()
    role = stack.role_snapshot(now)
    slot = role.slot
    goals = interests.snapshot(stack)
    from app.companion.learning import practice_in_progress
    adjustment = (role.phase or {}).get("adjustment") or {}
    trial = None
    if adjustment.get("personal"):
        current = dict(activity=role.phase["event"], end=role.phase["end"], practice=practice_in_progress(stack, role))
        if adjustment.get("reading_id"):
            trial = dict(current, reading_id=adjustment["reading_id"])
        for goal in goals:
            if goal["revision"] == adjustment.get("goal_revision"):
                goal["slot"] = current
    from app.llm.context import current_detail
    detail = current_detail(stack, role) if goals else ""
    threads = [_thread_payload(stack.db, thread) for thread in T.list_threads(stack.db, include_done=True)]
    for thread in threads:
        if thread["progression_mode"] == "schedule":
            thread["stage"] = slot.activity
    pending = [asdict(event) for event in T.pending_shares(stack.db, limit=10, world_id=stack.world_id)]
    events = [
        dict(row)
        for row in stack.db.query(
            "SELECT e.*, COALESCE(t.title, '') AS thread_title FROM life_events e"
            " LEFT JOIN life_threads t ON t.id = e.thread_id ORDER BY e.id DESC LIMIT 20"
        )
    ]
    return {
        "now": now.isoformat(timespec="seconds"),
        "current": role.public(),
        "director": director_view(stack, role, weather=context.weather, moments=context.moments),
        "slot": {
            "activity": slot.activity,
            "location": slot.location,
            "is_free": slot.is_free,
            "replyDelayMult": slot.reply_delay_mult,
            "start": slot.start.strftime("%H:%M"),
            "end": slot.end.strftime("%H:%M"),
        },
        "threads": threads,
        "interests": goals,
        "interestActivity": interest_activity(stack, now),
        "readingTrial": trial,
        "foreground": interests.foreground(goals, role, detail) if interests.enabled(stack) else None,
        "interestEnabled": interests.enabled(stack),
        "interestViewsEnabled": interest_views.enabled(stack),
        "pendingShares": pending,
        "events": events,
        "duePlans": T.due_plans(stack.db, now=local_time(now, context.settings.timezone), world_id=stack.world_id),
        "boundaries": [asdict(item) for item in B.list_boundaries(stack.db)],
        "weather": context.weather.status(),
        "voice": _voice_status(context, stack),
        "asr": context.asr.status(),
        "media": context.media.status(),
        "video": context.videos.status(),
    }


class VoiceIn(BaseModel):
    enabled: bool = True


@router.get("/tts/setup")
async def voice_setup(context: Ctx) -> dict[str, Any]:
    sample = context.tts.ref_audio("calm")
    return {"refDir": str(context.tts.ref_dir), "sample": sample.name if sample else ""}


@router.post("/tts/preview")
async def preview_tts(context: Ctx) -> Response:
    result = await context.tts.synthesize("今天的风很轻。我在这里。", emotion="calm")
    if not result.ok:
        raise HTTPException(422, result.error)
    return Response(result.audio, media_type="audio/wav", headers={"Cache-Control": "no-store"})


@router.post("/tts/start")
async def start_tts(context: Ctx) -> dict[str, Any]:
    return await context.tts.start_server()


@router.post("/tts/stop")
async def stop_tts(context: Ctx) -> dict[str, Any]:
    return await context.tts.stop_server()


@router.get("/voice")
async def voice_status(context: Ctx, world: str = Query(default='')) -> dict[str, Any]:
    return _voice_status(context, context.memory.for_world(world) if world else context.memory)


@router.post("/voice")
async def set_voice(context: Ctx, payload: VoiceIn, world: str = Query(default='')) -> dict[str, Any]:
    from app.voice_policy import VoicePreferences

    stack = context.memory.for_world(world) if world else context.memory
    conversation = stack.active_conversation()
    if not conversation:
        raise HTTPException(status_code=400, detail='当前分区没有会话，暂不能设置语音偏好')
    VoicePreferences(stack.db, stack.world_id, conversation).set_enabled(payload.enabled)
    return {"ok": True, **_voice_status(context, stack)}


@router.get("/weather")
async def weather_status(context: Ctx) -> dict[str, Any]:
    return context.weather.status()


@router.post("/weather/refresh")
async def weather_refresh(context: Ctx) -> dict[str, Any]:
    await context.weather.refresh(force=True)
    return context.weather.status()


@router.get("/threads")
async def list_threads(context: Ctx, includeDone: bool = False) -> dict[str, Any]:
    db = context.memory.db
    T.ensure_defaults(db)
    return {
        "items": [_thread_payload(db, thread) for thread in T.list_threads(db, include_done=includeDone)]
    }


@router.post("/threads/restore")
async def restore_threads(context: Ctx) -> dict[str, Any]:
    created = T.restore_defaults(context.memory.db)
    return {"ok": True, "created": created}


@router.delete("/threads/{thread_id}")
async def delete_thread(context: Ctx, thread_id: int) -> dict[str, Any]:
    if not T.delete_thread(context.memory.db, thread_id):
        raise HTTPException(status_code=404, detail="没有这条生活线")
    return {"ok": True}


@router.post("/threads/{thread_id}/advance")
async def advance_thread(context: Ctx, thread_id: int) -> dict[str, Any]:
    event = T.force_advance(context.memory.db, thread_id, now=local_time(context.clock.now(), context.settings.timezone))
    if event is None:
        raise HTTPException(status_code=404, detail="没有这条生活线")
    return {"ok": True, "event": asdict(event)}


@router.post("/threads/{thread_id}/pause")
async def pause_thread(context: Ctx, thread_id: int, payload: PauseIn) -> dict[str, Any]:
    if not T.set_paused(context.memory.db, thread_id, payload.paused, now=local_time(context.clock.now(), context.settings.timezone)):
        raise HTTPException(status_code=404, detail="没有这条生活线")
    return {"ok": True, "paused": payload.paused}


@router.post("/threads/{thread_id}/anchors")
async def add_anchor(context: Ctx, thread_id: int, payload: AnchorIn) -> dict[str, Any]:
    anchor_id = T.add_anchor(
        context.memory.db,
        thread_id,
        name=payload.name,
        kind=payload.kind,
        named_by=payload.named_by,
    )
    if anchor_id is None:
        raise HTTPException(status_code=400, detail="名字不能为空")
    return {"ok": True, "id": anchor_id, "anchors": T.anchors_for(context.memory.db, thread_id)}


@router.get("/events")
async def list_events(context: Ctx, limit: int = Query(default=50, ge=1, le=200)) -> dict[str, Any]:
    rows = context.memory.db.query(
        "SELECT e.*, COALESCE(t.title, '') AS thread_title FROM life_events e"
        " LEFT JOIN life_threads t ON t.id = e.thread_id ORDER BY e.id DESC LIMIT ?",
        (limit,),
    )
    return {"items": [dict(row) for row in rows]}


class ReviewPlanIn(BaseModel):
    action: Literal["simulate", "record", "cancel"]
    result: str = Field(default="", max_length=1000)


@router.post("/plans/{event_id}/review")
async def review_plan(context: Ctx, event_id: int, payload: ReviewPlanIn) -> dict[str, Any]:
    try:
        changed = T.review_plan(context.memory.db, event_id, action=payload.action, result=payload.result,
                                now=context.clock.now())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not changed:
        raise HTTPException(status_code=404, detail="安排不存在或已经处理")
    if payload.action == "simulate":
        T.complete_plan(context.memory.db, event_id, now=context.clock.now())
    return {"ok": True}


@router.post("/share")
async def mark_shared(context: Ctx, payload: ShareIn) -> dict[str, Any]:
    changed = T.mark_shared(context.memory.db, payload.eventIds)
    return {"ok": True, "shared": changed}


# ------------------------------------------------------------------ 底线


@router.get("/boundaries")
async def list_boundaries(context: Ctx) -> dict[str, Any]:
    B.ensure_defaults(context.memory.db)
    return {"items": [asdict(item) for item in B.list_boundaries(context.memory.db)]}


@router.post("/boundaries")
async def create_boundary(context: Ctx, payload: BoundaryIn) -> dict[str, Any]:
    try:
        boundary_id = B.upsert_boundary(
            context.memory.db,
            tier=payload.tier,
            topic=payload.topic,
            condition=payload.condition,
            resistance=payload.resistance,
            enabled=payload.enabled,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "id": boundary_id}


@router.post("/boundaries/restore")
async def restore_boundaries(context: Ctx) -> dict[str, Any]:
    created = B.restore_defaults(context.memory.db)
    return {"ok": True, "created": created}


@router.patch("/boundaries/{boundary_id}")
async def patch_boundary(context: Ctx, boundary_id: int, payload: BoundaryPatch) -> dict[str, Any]:
    changed = B.update_boundary(context.memory.db, boundary_id, **payload.model_dump(exclude_none=True))
    if not changed:
        raise HTTPException(status_code=404, detail="没有这条底线")
    return {"ok": True}


@router.delete("/boundaries/{boundary_id}")
async def delete_boundary(context: Ctx, boundary_id: int) -> dict[str, Any]:
    if not B.delete_boundary(context.memory.db, boundary_id):
        raise HTTPException(status_code=404, detail="没有这条底线")
    return {"ok": True}
