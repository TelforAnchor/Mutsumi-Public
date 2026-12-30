"""Admin controls for shared viewing. Device permissions remain local."""
import asyncio
import secrets
import time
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
    quiet_reaction: bool | None = None
    min_speak_gap_seconds: int | None = None


@router.get("/policy")
async def runtime_policy(context: Ctx):
    from app.companion.modes import policy
    link = getattr(getattr(context, "channels", None), "link", None)
    state = link.control.status() if link else {}
    reaction = getattr(getattr(context, "watch", None), "reaction", lambda: None)()
    return {**policy(context.settings), **({"reaction": reaction} if reaction else {}), "ready": state.get("owner") == "pc" and state.get("phase") == "ready"}


@router.get("/history-preview")
async def viewing_history(context: Ctx):
    from app.companion.viewing_history import replay

    owner = context.access.owner()
    if not owner:
        raise HTTPException(409, "未找到伴侣会话")
    return replay(context.memory.for_world(owner.world_id), owner.key, context.clock.now())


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


class PlayCommand(BaseModel):
    id: str = Field(pattern=r"^[0-9a-f]{24}$")
    op: Literal["pause", "resume", "volume", "stop", "transfer"]
    volume: int | None = Field(default=None, strict=True, ge=0, le=100)


class PlayState(BaseModel):
    id: str = Field(pattern=r"^[0-9a-f]{24}$")
    position: int = Field(ge=0)
    duration: int = Field(ge=0)
    volume: int = Field(ge=0, le=100)
    paused: bool


class Segment(BaseModel):
    key: str = Field(pattern=r"^[0-9a-f]{64}$")
    position: int = Field(ge=0, le=3600000)


class PlayerReport(BaseModel):
    state: PlayState | None = None
    ack: str = ""
    accepted: bool = False
    segments: list[Segment] = Field(default_factory=list, max_length=8)


@router.post("/player/report")
async def player_report(context: Ctx, payload: PlayerReport):
    """One active gateway. No waveform or recording is sent over the control channel."""
    watch = context.watch
    request = watch.player_request
    if request and payload.ack == request[0] and not request[2].done():
        request[2].set_result(payload)
    watch.player_state = payload.state.model_dump() if payload.state else {}
    watch.player_seen = time.monotonic()
    if request and not request[2].done() and payload.state and payload.state.id == request[1].id:
        return {"command": request[1].model_dump(), "nonce": request[0]}
    return {}


@router.post("/player")
async def control_player(context: Ctx, payload: PlayCommand):
    watch = context.watch
    if watch.playback().get("id") != payload.id or watch.player_request:
        raise HTTPException(409, "播放已切换或正在处理上次操作")
    pending = asyncio.get_running_loop().create_future()
    watch.player_request = secrets.token_hex(16), payload, pending
    try:
        report = await asyncio.wait_for(pending, 4)
        if not report.accepted:
            raise HTTPException(409, "电脑已停止或切换到下一段")
        return {"ok": True, "playback": watch.playback(),
                "segments": report.segments if payload.op == "transfer" else []}
    except TimeoutError:
        raise HTTPException(504, "未收到电脑确认，请查看播放状态或从原消息重播") from None
    finally:
        watch.player_request = None
