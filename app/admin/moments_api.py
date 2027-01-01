"""Authenticated management and feed endpoints for private Moments."""

from __future__ import annotations

from contextlib import contextmanager
from math import ceil
from typing import Literal

from fastapi import APIRouter, HTTPException, Path, Query
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from app.admin.api import Ctx
from app.companion.moments import MAX_IMAGES

router = APIRouter(prefix="/api/moments", tags=["moments"])
_MAX_ID = 2**63 - 1


class PostIn(BaseModel):
    request_id: str | None = Field(None, min_length=8, max_length=80)
    text: str = Field("", max_length=6000)
    images: list[str] = Field(default_factory=list, max_length=MAX_IMAGES)
    images_data: list[str] = Field(default_factory=list, max_length=MAX_IMAGES)
    location: str = Field("", max_length=100)


class CommentIn(BaseModel):
    request_id: str | None = Field(None, min_length=8, max_length=80)
    text: str = Field(max_length=1000)
    reply_to_id: int | None = Field(None, gt=0, le=_MAX_ID)


class TriggerIn(BaseModel):
    kind: Literal["auto", "life", "reading"] = "auto"
    topic: str = Field("", max_length=180)


def _plan_view(plan: dict, now: float) -> dict:
    at = plan["next_at"]
    return {
        "status": plan["status"], "nextAt": at,
        "nextRemainingMinutes": max(0, ceil((at - now) / 60)) if at is not None else None,
        "plannedKind": plan["planned_kind"], "plannedIdea": plan["planned_idea"],
        "reason": plan["reason"], "phaseLabel": plan["phase_label"],
    }


@contextmanager
def _moment_errors():
    try:
        yield
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/status")
def moments_status(context: Ctx) -> dict:
    service, settings = context.moments, context.settings
    now = context.clock.now()
    from app.companion.initiative import event_shares
    source_stats = service.source_stats(now)
    images = getattr(context, "image_gen", None)
    budget = images.usage_today(now) if images and settings.moments_auto_image else {}
    image_status = ("配图额度可用" if budget.get("canAutoGenerate") else budget.get("blockReason") or "未启用配图")
    return {
        "eventMode": settings.event_autonomy_enabled,
        "unlimited": settings.event_autonomy_enabled and not settings.autonomy_limits_enabled,
        "enabled": settings.moments_enabled,
        "sleeping": service.sleeping(),
        "pendingReactions": service.pending_count(),
        "timezone": settings.timezone,
        "captionStyle": settings.moments_caption_style,
        "captionReview": settings.moments_caption_review,
        "dailyMax": settings.moments_daily_max,
        "cooldownHours": settings.moments_cooldown_hours,
        "autoImage": settings.moments_auto_image,
        "commentDelayMinSec": settings.moments_comment_delay_min_sec,
        "commentDelayMaxSec": settings.moments_comment_delay_max_sec,
        "postedToday": service.posted_today(now),
        "independent": settings.companion_enabled and settings.initiative_enabled and settings.initiative_post_checks > 0,
        "candidates": len(service.life_candidates(now)), "imageStatus": image_status,
        "softCooldownMinutes": service.cooldown_minutes(now),
        "sourceStats28Days": {kind: source_stats.get(kind, 0) for kind in ("life", "reading")},
        "locationProjection": {"source": "live_location", "mode": "model_opt_in"},
        "checks": event_shares(context.memory).get("checks", []) if settings.event_autonomy_enabled else [],
        "plan": (_plan_view(dict(next_at=None, status="event", planned_kind="", planned_idea="",
                                 reason="有新素材时独立考虑分享", phase_label=""), now.timestamp())
                 if settings.event_autonomy_enabled else _plan_view(service.get_plan(now), now.timestamp())),
        "notice": service.latest_notice(),
    }


@router.get("/posts")
def moments_posts(
    context: Ctx, limit: int = Query(30, ge=1, le=100), before_id: int = Query(0, ge=0, le=_MAX_ID),
) -> dict:
    return {"items": context.moments.list_posts(limit, before_id), "notice": context.moments.latest_notice()}


@router.post("/posts")
async def create_post(body: PostIn, context: Ctx) -> dict:
    context.moments.bind_loop()
    with _moment_errors():
        return {"post": await run_in_threadpool(context.moments.create_user_post, **body.model_dump())}


@router.post("/posts/{post_id}/like")
def like_post(context: Ctx, post_id: int = Path(gt=0, le=_MAX_ID)) -> dict:
    with _moment_errors():
        return {"post": context.moments.toggle_like(post_id)}


@router.post("/posts/{post_id}/comments")
async def comment_on_post(body: CommentIn, context: Ctx, post_id: int = Path(gt=0, le=_MAX_ID)) -> dict:
    with _moment_errors():
        return context.moments.add_comment(post_id, "user", body.text, body.reply_to_id, request_id=body.request_id)


@router.delete("/posts/{post_id}")
def delete_post(context: Ctx, post_id: int = Path(gt=0, le=_MAX_ID)) -> dict:
    if not context.moments.delete_post(post_id):
        raise HTTPException(404, "动态不存在")
    return {"ok": True}


@router.delete("/comments/{comment_id}")
def delete_comment(context: Ctx, comment_id: int = Path(gt=0, le=_MAX_ID)) -> dict:
    if not context.moments.delete_comment(comment_id):
        raise HTTPException(404, "评论不存在")
    return {"ok": True}


@router.post("/trigger")
async def trigger_moment(context: Ctx, body: TriggerIn = TriggerIn()) -> dict:
    now = context.clock.now()
    result = await context.moments.maybe_post_moment(now, force=True, **body.model_dump())
    return {**result, "plan": _plan_view(result["plan"], now.timestamp())}


@router.post("/replan")
async def replan_moment(context: Ctx) -> dict:
    now = context.clock.now()
    plan = await context.moments.plan_next_moment(now, force_refresh=True)
    return {"plan": _plan_view(plan, now.timestamp())}
