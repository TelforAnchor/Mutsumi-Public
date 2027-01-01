"""Local management and desktop chat. Paired phones use the separate pinned TLS listener."""
import base64
import io
import ipaddress
import json
import socket
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, ValidationError, field_validator
from starlette.datastructures import UploadFile

from app.admin.api import Ctx, get_context, require_admin
from app.companion.media_input import CHUNK, Upload, uploads
from app.companion.quotes import normalize_quote
from app.desktop.companion_stage import STAGE
from clients.sync.avatars import AVATAR_ROLES, MAX_AVATAR_DATA, avatar_path, avatar_versions, store_avatar
from clients.sync.control import Conflict
from clients.sync.link import MAX_APK_BASE64_BYTES, MAX_APK_BYTES


def same_origin(request:Request):
    from urllib.parse import urlsplit
    origin=request.headers.get("origin")
    if request.method not in ("GET","HEAD") and origin and urlsplit(origin).netloc!=request.headers.get("host"):
        raise HTTPException(403,"请从本机伴侣界面操作")

router=APIRouter(dependencies=[Depends(same_origin)])

def host(context):
    channels=getattr(context,"channels",None)
    if channels is None:
        raise HTTPException(409,"在配置中开启「运行手机配对服务」并重启")
    return channels


class AppReleaseFields(BaseModel):
    version_code: int = Field(ge=1)
    version_name: str
    notes: str = ""


@router.get("/api/clients/app-release")
def app_release(context: Ctx):
    return host(context).link.app_release()


@router.post("/api/clients/app-release")
async def publish_app_release(context: Ctx, request: Request):
    link = host(context).link
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type not in {"multipart/form-data", "application/json"}:
        raise HTTPException(415, "请使用 multipart/form-data 或 application/json")

    limit = MAX_APK_BYTES if content_type == "multipart/form-data" else MAX_APK_BASE64_BYTES
    try:
        if int(request.headers.get("content-length", "0")) > limit + 1024 * 1024:
            raise HTTPException(413, "APK 上传超过大小限制")
        if content_type == "multipart/form-data":
            async with request.form(max_files=1, max_fields=3) as form:
                file = form.get("file")
                if not isinstance(file, UploadFile):
                    raise HTTPException(400, "请提供 APK 文件")
                fields = AppReleaseFields.model_validate(dict(form))
                raw = await file.read(MAX_APK_BYTES + 1)
        else:
            body = await request.json()
            fields = AppReleaseFields.model_validate(body, strict=True)
            encoded = body.get("data_b64")
            if not isinstance(encoded, str):
                raise HTTPException(400, "请提供 APK 的 data_b64")
            if len(encoded) > MAX_APK_BASE64_BYTES:
                raise HTTPException(413, "APK 上传超过大小限制")
            raw = await run_in_threadpool(base64.b64decode, encoded, validate=True)
        if len(raw) > MAX_APK_BYTES:
            raise HTTPException(413, "APK 上传超过大小限制")
        return await run_in_threadpool(link.publish_apk, raw, **fields.model_dump())
    except ValidationError as exc:
        raise HTTPException(422, "请提供有效的 version_code、version_name 和 notes") from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/companion",include_in_schema=False)
def window():
    return FileResponse(Path(__file__).with_name("companion.html"),headers={"Cache-Control":"no-store"})

@router.get("/companion/picture",include_in_schema=False)
def picture_editor():
    return FileResponse(Path(__file__).with_name("picture-editor.html"),headers={"Cache-Control":"no-store"})


COMPANION_ART = Path(__file__).with_name("companion_art")


@router.get("/companion/art/icons/{name}.png", include_in_schema=False)
def companion_icon(name: str):
    if name not in {"app", "remote", "together", "tools", "settings", "action", "send", "life", "records", "photo"}:
        raise HTTPException(404)
    path = COMPANION_ART / "icons" / (name + ".png")
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(path)


@router.get("/companion/art/masks", include_in_schema=False)
def companion_masks():
    return [{"name": path.stem.replace("_", " · "), "id": path.stem[:2]}
            for path in sorted((COMPANION_ART / "masks").glob("[0-9][0-9]_*.png"))]


@router.get("/companion/art/masks/{number}", include_in_schema=False)
def companion_mask(number: int):
    if not 1 <= number <= 99:
        raise HTTPException(404)
    path = next((COMPANION_ART / "masks").glob(f"{number:02d}_*.png"), None)
    if path is None:
        raise HTTPException(404)
    return FileResponse(path, media_type="image/png")

@router.get("/api/clients/status")
def status(context:Ctx):
    channels=getattr(context,"channels",None)
    settings = context.settings
    result = {
        "timezone": getattr(settings, "timezone", None),
        "running": bool(channels), "qq": settings.qq_channel_enabled, "app": settings.client_channel_enabled,
        "mode": "cloud_brain" if settings.cloud_brain_mode else "local", "peers": [], "online": False,
        "handoff_stage": "idle", "handoff_remaining_seconds": 0,
        "handoff_timeout_seconds": settings.handoff_timeout_seconds,
        "tts_worker_online": bool(channels and channels.link.worker_online()),
        "avatars": avatar_versions(channels.link.data) if channels else dict.fromkeys(AVATAR_ROLES, ""),
    }
    if channels:
        link=channels.link
        with link.lock:
            state = link.control.status()
            handoff = link.handoff_info()
            peers = link.list_peers()
            client_peer = next((peer for peer in peers if peer["role"] == "client"), None)
            with link.control.transaction() as db:
                receipts = {f"{c}:{s}": n for c, s, n in db.execute(
                    "SELECT channel,status,count(*) FROM deliveries GROUP BY channel,status"
                )}
            result.update({key: state[key] for key in ("epoch", "phase", "owner")})
            result.update({
                "online": bool(client_peer and link.last_contact > 0 and time.monotonic() - link.last_contact < 20),
                "peer": client_peer["name"] if client_peer else "",
                "pending": link.pending["name"] if link.pending else "", "receipts": receipts,
                "verified_rows": dict(link.last_counts), "mode": link.mode, "peers": peers,
                **{f"handoff_{key}": handoff[key] for key in ("stage", "remaining_seconds", "timeout_seconds")},
            })
            if notice := link.moments_notice():
                result["moments_notice"] = notice
    return result


def resolve_input_scene(context, scene):
    if scene != "auto":
        return scene
    from app.companion.state import contact_scene

    owner = context.access.owner()
    return contact_scene(context.memory.role_snapshot(context.clock.now()), owner.key) if owner else "remote"


class ChatOpen(BaseModel):
    scene: Literal["remote", "together", "auto"] = "auto"


@router.post("/api/clients/open")
def open_chat(context: Ctx, body: ChatOpen):
    try:
        return host(context).queue_open(resolve_input_scene(context, body.scene))
    except Conflict as exc:
        raise HTTPException(409, str(exc)) from exc

class ChannelsIn(BaseModel):
    qq:bool
    app:bool

@router.put("/api/clients/channels")
def switches(context:Ctx,body:ChannelsIn):
    values={"qq_channel_enabled":body.qq,"client_channel_enabled":body.app}
    context.settings.apply_config(values)
    context.config_store.save(values)
    return status(context)

class Invite(BaseModel):
    address:str=""
    allow_additional: bool = False
    role: Literal["client", "worker"] = "client"

@router.post("/api/clients/pair")
def pair(context:Ctx,body:Invite):
    import base64

    import qrcode
    link=host(context).link
    address = body.address.strip()
    if not address:
        try:
            addresses = socket.gethostbyname_ex(socket.gethostname())[2]
        except socket.gaierror:
            addresses = []
        local_networks = [ipaddress.ip_network(n) for n in ("192.168.0.0/16","10.0.0.0/8","172.16.0.0/12")]
        address = next((ip for ip in addresses if any(ipaddress.ip_address(ip) in n for n in local_networks)),
                       next((ip for ip in addresses if not ip.startswith(("127.","169.254."))),"127.0.0.1"))
    try:
        uri = link.invite(address, allow_additional=body.allow_additional, role=body.role)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    buf=io.BytesIO()
    qrcode.make(uri).save(buf,format="PNG")
    return {"uri":uri,"address":address,"image":"data:image/png;base64,"+base64.b64encode(buf.getvalue()).decode()}

@router.post("/api/clients/approve")
def approve(context:Ctx):
    try:
        host(context).link.approve()
    except ValueError as exc:
        raise HTTPException(409,str(exc)) from exc
    return status(context)

class Revoke(BaseModel):
    device_id: str | None = None


@router.post("/api/clients/revoke")
def revoke(context: Ctx, body: Revoke | None = None):
    try:
        host(context).link.revoke(body.device_id if body else None)
    except Conflict as exc:
        raise HTTPException(409, str(exc)) from exc
    return status(context)


@router.post("/api/clients/cancel-handoff")
def cancel_handoff(context: Ctx):
    try:
        cancelled = host(context).link.cancel_handoff()
    except Conflict as exc:
        raise HTTPException(409, str(exc)) from exc
    return {**status(context), "cancelled": cancelled}


def takeover_link(request: Request, authorization: str | None = Header(None), x_admin_token: str | None = Header(None)):
    waiting = getattr(request.app.state, "phone_handoff", None)
    if waiting and request.app.state.startup_state == "waiting_for_phone":
        link, settings = waiting
        context = SimpleNamespace(settings=settings, memory=SimpleNamespace(world_id=None))
        require_admin(context, request, authorization, x_admin_token)
        return link
    context = require_admin(get_context(), request, authorization, x_admin_token)
    return host(context).link


@router.post("/api/clients/force-pc-takeover")
def force_pc_takeover(link=Depends(takeover_link)):
    state = link.force_pc_takeover()
    return {key: state[key] for key in ("owner", "phase", "epoch")}

class Input(BaseModel):
    interaction: str | None = Field(default=None, max_length=16)
    id:UUID
    source: Literal["companion", "companion_ptt"] | None = None
    scene: Literal["remote", "together", "auto"] = "auto"
    text:str=Field(max_length=32000)
    at:int
    picture:str|None=None
    original:str|None=None
    quote:dict | None = None

    @field_validator("quote", mode="before")
    @classmethod
    def clean_quote(cls, value):
        return normalize_quote(value)

class DocumentIn(BaseModel):
    name:str=Field(max_length=240)
    data:str=Field(max_length=22369624)
    scene:Literal["remote","together"]
    at:int
    id:UUID

@router.post("/api/clients/documents")
def send_document(context:Ctx, body:DocumentIn):
    from app.companion.document_study import submit_document
    try:
        return submit_document(host(context).link, body.model_dump(mode="json"))
    except ValueError as exc:
        raise HTTPException(422,str(exc)) from exc

class PictureIn(BaseModel):
    data:str=Field(max_length=MAX_AVATAR_DATA)


def avatar_payload(versions: dict[str, str]) -> dict:
    return {"avatars": versions, **{
        role: {"version": version, "url": f"/api/clients/avatars/{role}?v={version}" if version else ""}
        for role, version in versions.items()
    }}


@router.get("/api/clients/avatars")
def get_avatars(context: Ctx):
    return avatar_payload(avatar_versions(host(context).link.data))


@router.post("/api/clients/avatars/{role}")
def upload_avatar(context: Ctx, role: Literal["user", "assistant"], body: PictureIn):
    try:
        return avatar_payload(store_avatar(host(context).link.data, role, body.data))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/api/clients/avatars/{role}")
def get_avatar(context: Ctx, role: Literal["user", "assistant"]):
    path = avatar_path(host(context).link.data, role)
    if path is None:
        raise HTTPException(404, "头像尚未设置")
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "private, no-store"})

class PersonalSticker(BaseModel):
    data: str = Field(max_length=11184812)


@router.get("/api/clients/my-stickers")
@router.get("/api/clients/my-stickers/{key}")
@router.delete("/api/clients/my-stickers/{key}")
@router.post("/api/clients/my-stickers")
def my_stickers(context: Ctx, request: Request, key: str = "", thumb: bool = False,
                body: PersonalSticker | None = None):
    from fastapi import Response
    from app.companion.user_stickers import picker
    try:
        result = picker(context, request.method, key, body.data if body else None, thumb)
    except FileNotFoundError:
        raise HTTPException(404, "表情已移除") from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if isinstance(result, bytes):
        return Response(result, media_type="application/octet-stream", headers={"Cache-Control": "no-store"})
    return result


@router.post("/api/clients/pictures")
def upload_picture(context:Ctx,body:PictureIn):
    from clients.sync.pictures import store_picture
    if not context.settings.client_channel_enabled:
        raise HTTPException(409,"伴侣收发已关闭")
    try:
        return {"picture":store_picture(host(context).link.data,body.data)}
    except ValueError as exc:
        raise HTTPException(422,str(exc)) from exc

@router.get("/api/clients/pictures/{key}")
def get_picture(context:Ctx,key:str):
    from clients.sync.pictures import picture_path
    try:
        path=picture_path(host(context).link.data,key)
    except ValueError as exc:
        raise HTTPException(422,str(exc)) from exc
    if not path.is_file():
        raise HTTPException(404,"原图不存在")
    from PIL import Image
    with Image.open(path) as image:
        mime=Image.MIME[image.format]
    return FileResponse(path,media_type=mime,headers={"Cache-Control":"private, no-store"})

@router.post("/api/clients/media-input")
async def start_media(context: Ctx, body: Upload):
    link = host(context).link
    return await uploads(link).start(context, link, body)


@router.post("/api/clients/media-input/{key}/chunk")
async def media_chunk(context: Ctx, key: UUID, request: Request, offset: int = Query(ge=0),
                      digest: str = Query(pattern="^[0-9a-f]{64}$")):
    link = host(context).link
    raw = bytearray()
    async for part in request.stream():
        if len(raw) + len(part) > CHUNK:
            raise HTTPException(413, "单块超过 2 MiB")
        raw.extend(part)
    return await uploads(link).chunk(context, link, str(key), offset, digest, raw)


@router.post("/api/clients/media-input/{key}/finish")
async def finish_media(context: Ctx, key: UUID):
    link = host(context).link
    return await uploads(link).finish(context, link, str(key))


@router.post("/api/clients/media-input/{key}/cancel")
async def cancel_media(context: Ctx, key: UUID):
    service = uploads(host(context).link)
    async with service.lock:
        if service.session and service.session["info"]["id"] == str(key):
            service.clear()
    return {"ok": True}


class VoiceDraft(BaseModel):
    pcm: str = Field(min_length=1, max_length=2560000)


@router.post("/api/clients/voice-input")
async def voice_input(context: Ctx, body: VoiceDraft, request: Request):
    from app.companion.voice_input import transcribe
    return await transcribe(context, host(context).link, body.pcm,
                            desktop=request.headers.get("x-companion-desktop") == "1")


@router.post("/api/clients/input")
def send(context:Ctx,body:Input):
    link = host(context).link
    value = {**body.model_dump(exclude={"id"}, exclude_none=True), "role": "user"}
    if body.scene == "auto":
        value.update(scene=resolve_input_scene(context, body.scene), scene_mode="auto")
    try:
        return link.submit_input(str(body.id), value)
    except Conflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc

@router.get("/api/clients/events")
def events(context: Ctx, after: int = 0, tail: int = Query(default=0, ge=0, le=500),
           desktop_after: int | None = None):
    control = host(context).link.control
    page = control.tail(tail) if tail and after == 0 else {"events": control.feed(after)}
    if desktop_after is not None:
        from app.companion.modes import game_budget
        page["gameMode"] = game_budget(context.settings)
        page["watchMode"] = getattr(context.settings, "companion_watch_enabled", False)
        page["speech"] = (context.desktop_bridge.speech_since(desktop_after)
                          if context.desktop_bridge and (page["gameMode"] or page["watchMode"]) else [])
    return page


@router.get("/api/clients/readings")
def readings(context: Ctx, limit: int = Query(default=20, ge=1, le=50), id: int = Query(default=0, ge=0)):
    return host(context).link.readings(limit, reading_id=id or None)


@router.get("/api/clients/messages/search")
def search_messages(context: Ctx, q: str = "", limit: int = Query(default=50, ge=1, le=100)):
    keyword = q.strip()
    if not keyword or len(keyword) > 120:
        raise HTTPException(400, "请输入搜索关键词")
    return host(context).link.search_messages(keyword, limit)

@router.get("/api/clients/voice/{key}")
def voice(context:Ctx,key:str):
    path=host(context).link.voice_file(key)
    if path is None:
        raise HTTPException(404,"这段语音的原件已不可用")
    return FileResponse(path,media_type="audio/wav",headers={"Cache-Control":"private, no-store"})

@router.get("/api/clients/life")
def life(context:Ctx):
    from app.desktop.reactions import mood_emotion
    from app.life.dashboard import director_view

    channels = getattr(context, "channels", None)
    if channels and not channels.acquire():
        return channels.view
    try:
        stack = context.memory
        view = stack.role_snapshot(context.clock.now())
        return {"current": {**view.public(), "scene_note": view.scene.get("scene_note", ""), "mood_emotion": mood_emotion(view.character)},
                "phases": (view.plan or {}).get("phases", []),
                **director_view(stack, view, weather=context.weather, moments=context.moments)}
    finally:
        if channels:
            channels.release()

@router.get("/api/clients/media")
def media(context:Ctx):
    db = context.memory.db
    if not db.scalar("SELECT count(*) FROM sqlite_master WHERE name='shared_media_notes'"):
        return {"items":[]}
    originals = db.scalar("SELECT count(*) FROM sqlite_master WHERE name='media_originals'")
    items = []
    for row in db.query("SELECT content FROM shared_media_notes WHERE world=? ORDER BY rowid DESC LIMIT 80",(context.memory.world_id,)):
        note = json.loads(row["content"])
        key = note.get("digest", "")
        expiry = db.scalar("SELECT expires FROM media_originals WHERE digest=?",(key,)) if originals else None
        available = bool(expiry and expiry > time.time() and (Path(db.path).parent/"media"/"shared-originals"/key).is_file())
        items.append({"title":note["title"],"scope":note["scope"],"available":available,"expires":expiry,
                      "details":[e["detail"] for w in [*note.get("windows",[]),note] for e in w["notes"]],
                      "related":[v["title"] for v in note.get("related",[])]})
    return {"items":items}

class StageSetup(BaseModel):
    sdk_zip:str=Field(min_length=1,max_length=2048)

@router.post("/api/clients/stage")
def create_stage(context:Ctx,body:StageSetup):
    return prepare_stage(context.settings.data_dir, body.sdk_zip)


def prepare_stage(data_dir: Path, sdk_zip: str, *, filename: str = STAGE):
    from urllib.error import URLError
    from zipfile import BadZipFile

    from app.desktop.companion_stage import prepare
    sdk = Path(sdk_zip.strip().strip('"'))
    if sdk.suffix.lower()!=".zip" or not sdk.is_file():
        raise HTTPException(422,"请选择电脑上的 Cubism SDK for Web ZIP 文件")
    try:
        return prepare(data_dir, sdk, filename=filename)
    except (OSError,ValueError,BadZipFile,KeyError,URLError) as exc:
        raise HTTPException(422,"制作主世界模型失败 · "+str(exc)) from exc

@router.get("/api/clients/stage")
def current_stage(context:Ctx):
    return stage_file(context.settings.data_dir)


def stage_file(data_dir: Path, filename: str = STAGE):
    path = data_dir / filename
    if not path.is_file():
        raise HTTPException(404,"请在连接与渠道中配置主世界模型")
    return FileResponse(path,media_type="application/octet-stream",headers={"Cache-Control":"no-store","X-Content-Type-Options":"nosniff","Content-Security-Policy":"sandbox"})
