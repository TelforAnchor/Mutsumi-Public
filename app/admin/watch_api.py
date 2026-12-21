"""Admin controls for shared viewing. Device permissions remain local."""
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.admin.api import Ctx
from app.admin.config_api import SaveConfigIn, save_config
from app.companion.watch import CONFIG

router = APIRouter(prefix="/api/watch", tags=["watch"])


class WatchConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool | None = None
    activity: Literal["video", "game"] | None = None
    title: str | None = Field(None, max_length=120)
    sample_interval_seconds: int | None = None
    audio_capture_enabled: bool | None = None
    audio_seconds: int | None = None
    auto_speak: bool | None = None
    instant_ptt: bool | None = None
    video_voice: bool | None = None
    autoplay: bool | None = None
    split_voice: bool | None = None
    min_speak_gap_seconds: int | None = None


@router.get("/policy")
async def runtime_policy(context: Ctx):
    from app.companion.modes import policy
    link = getattr(getattr(context, "channels", None), "link", None)
    state = link.control.status() if link else {}
    return {**policy(context.settings), "ready": state.get("owner") == "pc" and state.get("phase") == "ready"}


@router.get("/status")
async def status(context: Ctx):
    return context.watch.status()


@router.put("/config")
async def configure(context: Ctx, payload: WatchConfig):
    patch = {CONFIG[k]: v for k, v in payload.model_dump(exclude_unset=True).items()}
    if not patch or None in patch.values():
        raise HTTPException(422, "请填写有效的陪伴设置")
    await save_config(context, SaveConfigIn(values=patch))
    return context.watch.status()


@router.post("/tick")
async def tick(context: Ctx):
    return {"result": await context.watch.tick(force=True), "status": context.watch.status()}


@router.post("/clear")
async def clear(context: Ctx):
    context.watch.clear()
    return context.watch.status()
