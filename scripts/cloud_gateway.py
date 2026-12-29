"""本机云端伴侣网关：在 http://127.0.0.1:8080/ 透明呈现云端完整 Web 控制台，
同时本地托管 Live2D 桌宠、本地 GPU 语音外设桥（GPT-SoVITS）与每小时全量镜像备份。
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import socket
import subprocess
import sys
import time
from contextlib import asynccontextmanager, closing
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit
from uuid import UUID

import anyio
import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.admin.audit_api import Change, _snapshot  # noqa: E402
from app.admin.clients_api import (  # noqa: E402
    DocumentIn,
    Input,
    PictureIn,
    StageSetup,
    prepare_stage,
    stage_file,
)
from app.bootstrap import load_runtime_settings  # noqa: E402
from app.companion.media_input import CHUNK, Upload  # noqa: E402
from app.config import Settings  # noqa: E402
from app.desktop.catalog import catalog, model_root, normalize  # noqa: E402
from app.desktop.manager import DesktopPet  # noqa: E402
from app.desktop.reactions import EMOTIONS, gesture_for  # noqa: E402
from app.memory.db import Database  # noqa: E402
from app.tts import TTSService  # noqa: E402
from scripts.cloud_continuity import CloudOutbox  # noqa: E402
from scripts.desktop_capture import LocalCapture  # noqa: E402
from scripts.local_edge_worker import (  # noqa: E402
    DEFAULT_BACKUP_DIR,
    DEFAULT_BACKUP_KEEP,
    DEFAULT_CONFIG,
    PinnedClient,
    backup_loop,
    tts_loop,
)
from scripts.ptt_mic import PttController  # noqa: E402

log = logging.getLogger("mutsumi.cloud_gateway")
CLOUD_ADMIN_CONFIG = Path.home() / ".mutsumi-public" / "cloud-admin.json"
SSH_KEY_PATH = Path.home() / ".ssh" / "mutsumi_public_cloud_ed25519"
HOP_BY_HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
              "proxy-connection", "te", "trailer", "trailers", "transfer-encoding", "upgrade"}
POLL_PATHS = {"api/status", "api/clients/status", "api/clients/events"}
PC_STAGE = "companion-stage-pc.html"


def connection_headers(headers) -> set[str]:
    return HOP_BY_HOP | {name.strip().lower() for name in headers.get("connection", "").split(",")}


def cloud_mode_configured() -> bool:
    return os.getenv("MUTSUMI_FORCE_LOCAL", "") != "1" and CLOUD_ADMIN_CONFIG.is_file() and SSH_KEY_PATH.is_file()


def _free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class SSHTunnel:
    def __init__(self, host: str, remote_port: int, local_port: int) -> None:
        self.host = host
        self.remote_port = remote_port
        self.local_port = local_port
        self.proc: subprocess.Popen | None = None
        self._closed = False

    def start(self) -> None:
        if self._closed or (self.proc is not None and self.proc.poll() is None):
            return
        args = [
            "ssh", "-i", str(SSH_KEY_PATH),
            "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
            "-o", "ExitOnForwardFailure=yes",
            "-o", "ServerAliveInterval=20",
            "-o", "ServerAliveCountMax=3",
            "-N", "-L", f"127.0.0.1:{self.local_port}:127.0.0.1:{self.remote_port}",
            f"root@{self.host}",
        ]
        self.proc = subprocess.Popen(
            args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )

    def port_ready(self) -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.3)
            return s.connect_ex(("127.0.0.1", self.local_port)) == 0

    async def wait_ready(self, timeout: float = 15.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.port_ready():
                return True
            if self.proc is None or self.proc.poll() is not None:
                self.start()
            await asyncio.sleep(0.25)
        return self.port_ready()

    async def keepalive(self) -> None:
        while not self._closed:
            if self.proc is None or self.proc.poll() is not None:
                self.start()
            await asyncio.sleep(3.0)

    def stop(self) -> None:
        self._closed = True
        proc = self.proc
        self.proc = None
        if proc is not None and proc.poll() is None:
            proc.terminate()
            with contextlib.suppress(Exception):
                proc.wait(timeout=3)
            if proc.poll() is None:
                proc.kill()


class DesktopSettingsIn(BaseModel):
    values: dict[str, Any]


class DesktopCommandIn(BaseModel):
    action: str
    group: str = ""
    index: int = Field(default=0, ge=0)
    name: str = ""
    emotion: str = "calm"


class GatewayRuntime:
    def __init__(self, admin_cfg: dict[str, Any]) -> None:
        self.admin_cfg = admin_cfg
        self.tunnel_port = _free_loopback_port()
        self.tunnel = SSHTunnel(admin_cfg["host"], int(admin_cfg.get("admin_port", 8000)), self.tunnel_port)
        self.upstream = f"http://127.0.0.1:{self.tunnel_port}"
        self.admin_token = str(admin_cfg["admin_token"])
        self.settings = load_runtime_settings(Settings(_env_file=ROOT / ".env"))
        self.settings.remote_tts_enabled = False
        self.pet = DesktopPet(self.settings.data_dir)
        self.outbox = CloudOutbox(DEFAULT_CONFIG.parent, str(admin_cfg["host"]) + ":" + str(admin_cfg.get("admin_port", 8000)), self.admin_token)
        self.capture = LocalCapture(DEFAULT_CONFIG.with_name("capture-permissions.json"))
        self.ptt = PttController(
            self.settings.data_dir / "local-ptt.json", transcriber=self._transcribe_ptt,
            submitter=lambda body: self.outbox.submit(self, body),
            before_record=lambda: self.tts.interrupt_video(),
            on_input=lambda key, t: self.tts.remember_watch_input(key, t),
        )
        self._tts_db = Database(Path(":memory:"))
        self.tts = TTSService(self._tts_db, self.settings)
        from app.asr import ASRService
        self.asr = ASRService(self.settings.model_copy(update={"resource_game_mode": False,
                                                               "companion_watch_enabled": False}))
        self._mode_lock = asyncio.Lock()
        self._policy = {}
        self._policy_at = 0.0
        self._asr_preload = None
        self.http = httpx.AsyncClient(
            trust_env=False, timeout=httpx.Timeout(10.0, connect=5.0, pool=3.0),
            limits=httpx.Limits(max_connections=24, max_keepalive_connections=12, keepalive_expiry=30.0),
        )
        self.bulk_http = httpx.AsyncClient(
            trust_env=False, timeout=httpx.Timeout(120.0, connect=10.0, pool=10.0),
            limits=httpx.Limits(max_connections=48, max_keepalive_connections=16, keepalive_expiry=30.0),
        )
        self._tasks: list[asyncio.Task] = []
        self._stopping = False
        self._server: uvicorn.Server | None = None

    async def _sync_policy(self):
        async with self._mode_lock:
            response = await self.http.get(self.upstream + "/api/watch/policy",
                                           headers={"X-Admin-Token": self.admin_token}, timeout=5)
            response.raise_for_status()
            mode = response.json()
            reaction = mode.pop("reaction", None)
            if (reaction and reaction.get("id") != getattr(self, "_last_reaction", None)
                    and reaction.get("emotion") in EMOTIONS and mode["activity"] == "video" and mode["ready"]):
                self._last_reaction = reaction["id"]
                self.pet.command("react", packet={"kind": "mood", "emotion": reaction["emotion"], "world": "cloud"})
            current = mode["activity"]
            game = mode["gameBudget"]
            previous = self._policy
            self.settings.resource_game_mode = game
            if type(mode.get("ttsIdleMinutes")) is int and 0 <= mode["ttsIdleMinutes"] <= 1440:
                self.settings.tts_idle_minutes = mode["ttsIdleMinutes"]
            cloud_only = mode.get("cloudOnly", False)
            self.asr.settings.voice_cloud_only = cloud_only
            self.asr.settings.resource_game_mode = game and mode["voiceRoute"] != "local"
            for settings in (self.settings, self.asr.settings):
                settings.companion_watch_enabled = bool(current)
                settings.companion_watch_activity = current or "video"
            self.settings.companion_watch_video_voice = mode.get("videoVoice", True)
            self.settings.companion_watch_autoplay = mode.get("autoplay", False)
            resident = current == "video" and mode["ready"] and mode["ttsAllowed"] and self.settings.companion_watch_video_voice
            if isinstance(self.tts, TTSService):
                if previous.get("autoplay") and not self.settings.companion_watch_autoplay and resident:
                    self.tts.interrupt_video()
                await self.tts.maintain_video(resident)
                if not resident and not game:
                    await self.tts.release_idle()
            if game != previous.get("gameBudget"):
                self.pet.set_game_mode(game)
            if game or cloud_only:
                if self._asr_preload and not self._asr_preload.done():
                    self._asr_preload.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await self._asr_preload
                await self.asr.release_idle(force=True)
            if game:
                await self.tts.cancel_warmup()
                await self.tts.release_idle(force=True)
            elif current == "video" and mode != previous and mode["ready"]:
                if resident and not isinstance(self.tts, TTSService):
                    self.tts.warm_in_background()
                if not cloud_only and mode["voiceEnabled"] and self.asr.available() and (
                        self._asr_preload is None or self._asr_preload.done()):
                    self._asr_preload = asyncio.create_task(self.asr.preload())
            self._policy_at = time.monotonic()
            self._policy = mode
            return mode

    def ptt_status(self):
        server = self.tts._server
        return {
            **self.ptt.status(),
            "policyFresh": bool(self._policy_at and time.monotonic() - self._policy_at < 12),
            "activity": self._policy.get("activity", ""),
            "voiceRoute": self._policy.get("voiceRoute"),
            "asrLoaded": self.asr.status()["worker"],
            "ttsLoaded": server is not None and server.returncode is None,
            "synthesis": self.tts.watch_status() if isinstance(self.tts, TTSService) else {},
        }

    async def _playback_loop(self):
        # Only report while actually playing. Retain a lost acknowledgement briefly, not audio.
        ack, active = {}, False
        while not self._stopping:
            player = self.tts._video_player
            state = player.status() if player else {}
            if state or active or ack:
                try:
                    reply = await self.http.post(self.upstream + "/api/watch/player/report",
                        headers={"X-Admin-Token": self.admin_token}, json={"state": state or None, **ack},
                        timeout=2)
                    reply.raise_for_status()
                    active, ack = bool(state), {}
                    info = reply.json()
                    if cmd := info.get("command"):
                        ack = {"ack": info["nonce"], "accepted": False}
                        if player and player.status().get("id") == cmd["id"]:
                            if cmd["op"] == "transfer":
                                parts = await player.transfer(cmd["id"], self.tts.interrupt_video)
                                ack.update(accepted=bool(parts), segments=parts)
                            elif cmd["op"] == "stop":
                                self.tts.interrupt_video()
                                ack["accepted"] = True
                            else:
                                ack["accepted"] = player.command(cmd["id"], cmd["op"], cmd.get("volume"))
                        continue
                except (httpx.HTTPError, ValueError, KeyError) as exc:
                    log.debug("播放回执暂不可用 · %s", type(exc).__name__)
                    ack = {}
            await asyncio.sleep(.4 if state else .65)

    async def _watch_policy(self):
        while not self._stopping:
            try:
                await self._sync_policy()
            except Exception as exc:
                log.debug("陪伴策略同步暂不可用 · %s", type(exc).__name__)
                if time.monotonic() - self._policy_at > 12 and isinstance(self.tts, TTSService):
                    await self.tts.maintain_video(False)
            await asyncio.sleep(3)

    async def _transcribe_ptt(self, body):
        if getattr(self, "asr", None) is not None:
            mode = await self._sync_policy()
            if mode["voiceRoute"] == "auto" and mode["activity"] == "video" and mode["ready"] and mode["voiceEnabled"]:
                from clients.sync.speech import local_text
                if not self.asr.available():
                    raise RuntimeError("local_unavailable")
                text = await asyncio.wait_for(local_text(self.asr, body["pcm"]), timeout=50)
                if mode != await self._sync_policy():
                    raise RuntimeError("mode_changed")
                if not text:
                    raise RuntimeError("local_empty")
                return {"text": text, "source": "电脑"}
        response = await self.bulk_http.post(
            self.upstream + "/api/clients/voice-input", json=body,
            headers={"X-Admin-Token": self.admin_token, "X-Companion-Desktop": "1"},
        )
        response.raise_for_status()
        return response.json()

    def pet_status(self) -> dict[str, Any]:
        state = self.pet.status()
        state["reactionLink"] = {
            "targets": [{"value": "cloud", "label": "云端心情与回复"}],
            "selected": "cloud",
            "label": "已关联云端心情与回复",
        }
        return state

    async def start(self) -> None:
        self.tunnel.start()
        if not await self.tunnel.wait_ready(timeout=4.0):
            log.warning("云端 SSH 隧道初始化较慢，将在后台继续重连")
        self._tasks.append(asyncio.create_task(self._watch_policy(), name="watch-policy"))
        self._tasks.append(asyncio.create_task(self._playback_loop(), name="playback-controls"))
        self._tasks.append(asyncio.create_task(self.ptt.run(), name="local-ptt"))
        self._tasks.append(asyncio.create_task(self.outbox.run(self), name="pending-inputs"))
        self._tasks.append(asyncio.create_task(self.tunnel.keepalive(), name="ssh-tunnel"))

        if self.pet.config.get("enabled", False):
            self.pet.start()

        if DEFAULT_CONFIG.is_file():
            try:
                wcfg = json.loads(DEFAULT_CONFIG.read_text("utf-8"))
                client = PinnedClient(wcfg["url"], wcfg["pin"], wcfg["token"])
                bdir = Path(wcfg.get("backup_dir") or DEFAULT_BACKUP_DIR).expanduser()
                interval = float(wcfg.get("backup_interval_seconds", 3600))
                self.outbox.worker_config = (bdir, interval)
                keep = int(wcfg.get("backup_keep", DEFAULT_BACKUP_KEEP))
                from clients.sync.speech import serve_speech
                self._tasks.append(asyncio.create_task(serve_speech(client, self.settings, self.asr), name="speech-input"))
                from clients.sync.bili import serve_video
                self._tasks.append(asyncio.create_task(serve_video(client, self.settings), name="public-video"))
                self._tasks.append(asyncio.create_task(self.capture.serve(client), name="desktop-capture"))
                self._tasks.append(asyncio.create_task(tts_loop(client, self.tts), name="remote-tts-bridge"))
                self._tasks.append(asyncio.create_task(backup_loop(client, bdir, interval, keep), name="cloud-backup"))
                log.info("本地 GPU 语音桥与全量镜像备份已挂载 -> %s", wcfg["url"])
            except Exception as exc:
                log.warning("本地语音桥初始化失败: %s", exc)

        self._tasks.append(asyncio.create_task(self._watch_cloud_replies(), name="pet-cloud-react"))
        self._tasks.append(asyncio.create_task(self._watch_cloud_mood(), name="pet-cloud-mood"))

    async def _watch_cloud_replies(self) -> None:
        cursor = 0
        speech_cursor = 0
        process_id = None
        while not self._stopping:
            await asyncio.sleep(2.0)
            process = self.pet.process
            if process is None or process.poll() is not None:
                process_id = None
                continue
            try:
                initial = process.pid != process_id
                params = {"tail": 1} if initial else {"after": cursor}
                params["desktop_after"] = speech_cursor
                response = await self.http.get(
                    f"{self.upstream}/api/clients/events", params=params,
                    headers={"X-Admin-Token": self.admin_token},
                )
                response.raise_for_status()
                page = response.json()
                events = page["events"]
                if "gameMode" in page:
                    self.pet.set_game_mode(bool(page["gameMode"]))
                for speech in page.get("speech", []):
                    if speech["seq"] > speech_cursor:
                        speech_cursor = speech["seq"]
                        if not initial and (page.get("gameMode") or page.get("watchMode")):
                            self.pet.command("speech", text=speech["text"], watch=bool(page.get("watchMode")))
                if initial:
                    cursor = page.get("cursor", max((ev["seq"] for ev in events), default=0))
                    process_id = process.pid
                    continue
                for event in events:
                    cursor = max(cursor, event["seq"])
                    body = event["body"]
                    if self.pet.config["auto_react"] and body.get("role") == "assistant":
                        reaction, cue = body.get("reaction") or {}, body.get("cue") or {}
                        emotion = reaction.get("emotion") or cue.get("emotion")
                        gesture = reaction.get("gesture") or gesture_for(cue.get("action") or "")
                        packet = {"kind": "chat", "emotion": emotion if emotion in EMOTIONS else "calm",
                                  "gesture": gesture, "world": "cloud"}
                        self.pet.command("react", packet=packet)
            except Exception:
                process_id = None
                log.debug("桌宠读取云端回复失败", exc_info=True)

    async def _watch_cloud_mood(self) -> None:
        last = None
        while not self._stopping:
            await asyncio.sleep(5.0)
            process = self.pet.process
            if not self.pet.config["auto_react"] or process is None or process.poll() is not None:
                last = None
                continue
            try:
                response = await self.http.get(
                    f"{self.upstream}/api/clients/life", headers={"X-Admin-Token": self.admin_token},
                )
                response.raise_for_status()
                emotion = response.json().get("current", {}).get("mood_emotion")
                key = (process.pid, emotion)
                if emotion in EMOTIONS and key != last and self.pet.command(
                    "react", packet={"kind": "mood", "emotion": emotion, "world": "cloud"}
                ):
                    last = key
            except Exception:
                log.debug("桌宠读取云端心情失败", exc_info=True)

    async def stop(self) -> None:
        self._stopping = True
        self.capture.running = False
        await self.ptt.stop()
        if self._asr_preload is not None:
            self._asr_preload.cancel()
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._tasks.clear()
        await self.pet.stop()
        await self.asr.shutdown()
        await self.tts.shutdown()
        await self.http.aclose()
        await self.bulk_http.aclose()
        self.tunnel.stop()
        with contextlib.suppress(Exception):
            self._tts_db.close()


def _require_loopback(request: Request) -> None:
    host = request.client.host if request.client else ""
    if host not in {"127.0.0.1", "::1"} and not host.startswith("127."):
        raise HTTPException(status_code=403, detail="本机云端网关仅允许回环访问")


def _browser_origin(request: Request) -> str | None:
    origin = request.headers.get("origin")
    if not origin:
        return None
    authority = urlsplit(origin).netloc
    if request.method not in {"GET", "HEAD", "OPTIONS"} and authority != request.headers.get("host"):
        raise HTTPException(403, "请从本机界面操作")
    return authority


async def _relay_onebot(websocket: WebSocket, upstream) -> None:
    async def to_cloud() -> None:
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                raise WebSocketDisconnect(message["code"], message.get("reason"))
            data = message.get("text")
            await upstream.send(data if data is not None else message["bytes"])

    async def to_napcat() -> None:
        while True:
            data = await upstream.recv()
            if isinstance(data, str):
                await websocket.send_text(data)
            else:
                await websocket.send_bytes(data)

    tasks = {asyncio.create_task(to_cloud()), asyncio.create_task(to_napcat())}
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        results = await asyncio.gather(*tasks, return_exceptions=True)

    disconnected = next((result for result in results if isinstance(result, WebSocketDisconnect)), None)
    if disconnected is not None:
        code = 1011 if disconnected.code in {1005, 1006, 1015} else disconnected.code
        await upstream.close(code=code, reason=disconnected.reason)
        return
    if any(isinstance(result, OSError) for result in results):
        return
    close = next((result.rcvd for result in results if isinstance(result, ConnectionClosed)), None)
    code = int(close.code) if close else 1011
    if code in {1005, 1006, 1015}:
        code = 1011
    with contextlib.suppress(WebSocketDisconnect, OSError):
        await websocket.close(code=code, reason=close.reason if close else "")


def create_gateway_app(runtime: GatewayRuntime) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await runtime.start()
        try:
            yield
        finally:
            await runtime.stop()

    app = FastAPI(title="若叶睦 · 云端伴侣本地网关", lifespan=lifespan)

    async def onebot_bridge(websocket: WebSocket) -> None:
        if websocket.client is None or websocket.client.host != "127.0.0.1":
            await websocket.close(code=1008)
            return
        raw_path = websocket.scope.get("raw_path")
        path = raw_path.decode("ascii") if raw_path else quote(websocket.url.path, safe="/")
        query = websocket.scope["query_string"].decode("ascii")
        target = f"ws://127.0.0.1:{runtime.tunnel_port}{path}" + (f"?{query}" if query else "")
        headers = {name: websocket.headers[name] for name in ("authorization", "origin") if name in websocket.headers}
        try:
            upstream = await connect(
                target, additional_headers=headers, subprotocols=websocket.scope.get("subprotocols") or None,
                max_size=None, open_timeout=10, close_timeout=2,
            )
        except InvalidHandshake:
            await websocket.close(code=1008)
            return
        except (OSError, TimeoutError):
            await websocket.close(code=1013)
            return
        try:
            await websocket.accept(subprotocol=upstream.subprotocol)
            await _relay_onebot(websocket, upstream)
        finally:
            await upstream.close()

    for path in sorted({"/ws/onebot", runtime.settings.onebot_reverse_path}):
        app.add_api_websocket_route(path, onebot_bridge)

    def local_only(request):
        _require_loopback(request)
        _browser_origin(request)
        if urlsplit("//" + request.headers.get("host", "")).hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise HTTPException(403, "请从本机界面操作")

    # The desktop console keeps private acceptance evidence on this PC.
    # Neither reads nor writes may fall through to the cloud proxy.
    @app.get("/api/system/audit")
    def local_audit(request: Request, response: Response):
        local_only(request)
        return {**_snapshot(runtime, response), "local": True}

    @app.put("/api/system/audit")
    def update_local_audit(request: Request, response: Response, change: Change):
        local_only(request)
        return {**_snapshot(runtime, response, change), "local": True}

    @app.get("/api/desktop/continuity")
    async def continuity(request: Request):
        local_only(request)
        return JSONResponse(await asyncio.to_thread(runtime.outbox.status), headers={"Cache-Control":"no-store"})

    @app.post("/api/desktop/continuity/check")
    async def verify_backup(request: Request):
        local_only(request)
        from scripts.cloud_recovery import drill
        from scripts.local_edge_worker import MIRROR_LOCK
        box = runtime.outbox
        if not box.worker_config or box.running:
            raise HTTPException(409, "请确认本机备份已启用并等待当前校验结束")
        box.running = True
        def check():
            with MIRROR_LOCK:
                return drill(box.worker_config[0]/"latest-mirror")
        try:
            box.drill = await asyncio.to_thread(check)
        except Exception as exc:
            box.drill = {"error": "校验未通过，请检查上次完整镜像、配对文件与本机空间", "at": int(time.time())}
            raise HTTPException(409, box.drill["error"]) from exc
        finally:
            box.running = False
        return box.drill

    @app.post("/api/desktop/continuity/{key}/withdraw")
    async def withdraw(request: Request, key: UUID):
        local_only(request)
        box = runtime.outbox
        async with box.flush_lock:
            if box.status()["head"] != str(key):
                raise HTTPException(409, "队列已变化，请刷新")
            await asyncio.to_thread(box._confirm, str(key), False)
            box.reason = ""
            return box.status()

    def attachments(request):
        local_only(request)
        if request.headers.get("content-type","").split(";")[0] not in ("application/json","application/octet-stream"):
            raise HTTPException(415,"请从本机伴侣上传")
        return runtime.outbox.attachments

    @app.post("/api/clients/pictures")
    def store_photo(request: Request, payload: PictureIn):
        return attachments(request).picture(payload.data)

    @app.post("/api/clients/documents")
    def queue_document(request: Request, payload: DocumentIn):
        return attachments(request).document(payload.model_dump(mode="json"))

    @app.post("/api/clients/media-input")
    def start_media(request: Request, payload: Upload):
        return attachments(request).start(payload.description())

    @app.post("/api/clients/media-input/{key}/chunk")
    async def add_chunk(request: Request, key: UUID, offset: int, digest: str):
        files = attachments(request)
        data = bytearray()
        async for part in request.stream():
            if len(data) + len(part)>CHUNK:
                raise HTTPException(413,"单块超过 2 MiB")
            data.extend(part)
        return await asyncio.to_thread(files.update,str(key),"chunk",offset,digest,bytes(data))

    @app.post("/api/clients/media-input/{key}/finish")
    def commit_media(request: Request, key: UUID):
        return attachments(request).update(str(key),"finish")

    @app.post("/api/clients/media-input/{key}/cancel")
    def cancel_media(request: Request, key: UUID):
        return attachments(request).update(str(key),"cancel")

    @app.post("/api/clients/input")
    async def submit_input(request: Request, payload: Input):
        local_only(request)
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            raise HTTPException(415, "请发送 JSON")
        return await runtime.outbox.submit(runtime, payload.model_dump(mode="json", exclude_none=True))

    def offline(request, path):
        if request.method == "GET" and path in {"", "companion", "health"}:
            local_only(request)
            if path == "health":
                return JSONResponse({"status": "degraded", "onebotConnected": False, "cloudOffline": True}, status_code=503)
            if path == "companion":
                return FileResponse(ROOT / "app/admin/companion.html", headers={"Cache-Control": "no-store"})
            return HTMLResponse("""<!DOCTYPE html><html lang="zh"><meta charset="utf-8">
                <meta name="viewport" content="width=device-width, initial-scale=1">
                <title>若叶睦 · 等待云端</title>
                <body style="max-width:34em;margin:15vh auto;padding:2rem;background:#f5f6ef;color:#29443b;font:17px/1.8 sans-serif">
                <h2>云端暂未就绪</h2><p>电脑接口正在重连。可以继续写文字留言，图片和文件请等恢复后发送。</p>
                <p id="pending"></p><a href="/companion">打开伴侣留言</a>　<a href="/">重新连接控制台</a>
                <script>async function check(){try{
                const info=await (await fetch('/api/desktop/continuity')).json();
                document.getElementById('pending').textContent='本机待确认 '+info.pending+' 条 · '+(info.reason||'云端仍是唯一主控');
                if((await fetch('/health',{cache:'no-store'})).ok) location.reload()
                }catch{}finally{setTimeout(check,5000)}}check()</script></body></html>""", headers={"Cache-Control":"no-store"})
        return JSONResponse({"detail":"云端暂不可用，正在重新连接"}, status_code=503)

    @app.get("/api/desktop/ptt")
    async def ptt_status(request: Request):
        local_only(request)
        return JSONResponse(runtime.ptt_status(), headers={"Cache-Control": "no-store"})

    @app.put("/api/desktop/ptt")
    async def ptt_config(request: Request, payload: dict):
        local_only(request)
        try:
            return runtime.ptt.configure(payload)
        except ValueError:
            raise HTTPException(422, "按键开麦设置无效") from None

    @app.post("/api/desktop/ptt/stop-playback")
    async def stop_playback(request: Request, payload: dict):
        local_only(request)
        runtime.tts.interrupt_video()
        return {"ok": True}

    @app.post("/api/desktop/ptt/toggle")
    async def ptt_toggle(request: Request):
        local_only(request)
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            raise HTTPException(415, "请发送 JSON")
        try:
            return runtime.ptt.toggle()
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/desktop/capture-preview")
    async def capture_preview(request: Request, payload: dict):
        local_only(request)
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            raise HTTPException(415, "请发送 JSON")
        try:
            frame = await run_in_threadpool(runtime.capture.preview, payload.get("target"))
        except (ValueError, OSError) as exc:
            raise HTTPException(409, str(exc)) from exc
        return Response(frame, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    @app.put("/api/desktop/capture-permission")
    async def capture_permission(request: Request, payload: DesktopSettingsIn):
        local_only(request)
        if len(payload.values) != 1:
            raise HTTPException(422, "请选择一项本机授权")
        try:
            runtime.capture.configure(*next(iter(payload.values.items())))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return runtime.capture.grants

    @app.get("/api/desktop")
    async def desktop_status(request: Request):
        _require_loopback(request)
        return runtime.pet_status()

    @app.put("/api/desktop")
    async def desktop_configure(request: Request, payload: DesktopSettingsIn):
        _require_loopback(request)
        pet = runtime.pet
        try:
            config = normalize(payload.values, pet.config)
            if "models_dir" in payload.values:
                catalog.cache_clear()
            available = catalog(model_root(config, pet.data_dir))
            if config["models_dir"] and "models_dir" in payload.values and not available:
                raise ValueError("此目录没有可读的 .model3.json 文件")
            complete = {item["id"] for item in available if not item["missing"]}
            if "model" in payload.values and config["model"] not in complete:
                raise ValueError("当前目录没有这套完整模型")
            if "models_dir" in payload.values and config["models_dir"] != pet.config["models_dir"]:
                await pet.stop()
            pet.update(payload.values)
        except (ValueError, TypeError, OverflowError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if pet.config["enabled"]:
            if not pet.status()["running"]:
                pet.start()
        else:
            await pet.stop()
        return runtime.pet_status()

    @app.post("/api/desktop/command")
    async def desktop_command(request: Request, payload: DesktopCommandIn):
        _require_loopback(request)
        pet = runtime.pet
        if payload.action == "start":
            pet.update({"enabled": True, "visible": True})
            pet.start()
        elif payload.action == "stop":
            pet.update({"enabled": False})
            await pet.stop()
        elif payload.action in {"show", "hide", "controls", "reset", "stop_motion"}:
            if payload.action == "show" and not pet.status()["running"]:
                pet.start()
            pet.command(payload.action)
        elif payload.action == "preview":
            if payload.emotion not in EMOTIONS:
                raise HTTPException(status_code=400, detail="不支持的情绪")
            if not pet.command("react", packet={"kind": "preview", "emotion": payload.emotion, "gesture": ""}):
                raise HTTPException(status_code=409, detail="请先启动桌宠")
        elif payload.action in {"motion", "expression"}:
            item = next((m for m in pet.models() if m["id"] == pet.config["model"]), None)
            if not item or (payload.action == "motion" and not any(
                m["group"] == payload.group and m["index"] == payload.index for m in item["motions"]
            )):
                raise HTTPException(status_code=400, detail="当前服装没有这项动作")
            if payload.action == "expression" and payload.name not in ["", *item["expressions"]]:
                raise HTTPException(status_code=400, detail="当前服装没有这项表情")
            if not pet.command(payload.action, group=payload.group, index=payload.index, name=payload.name):
                raise HTTPException(status_code=409, detail="桌宠尚未启动")
        else:
            raise HTTPException(status_code=400, detail="不支持的桌宠命令")
        return runtime.pet_status()

    @app.post("/api/tts/start")
    async def local_tts_start(request: Request):
        _require_loopback(request)
        return await runtime.tts.start_server()

    @app.post("/api/tts/stop")
    async def local_tts_stop(request: Request):
        _require_loopback(request)
        return await runtime.tts.stop_server()

    @app.post("/api/system/shutdown")
    async def local_shutdown(request: Request):
        _require_loopback(request)
        if runtime._server is not None:
            runtime._server.should_exit = True
        return {"ok": True, "message": "已关闭本机桌宠、语音桥与控制台隧道（云端大脑继续 24 小时运行）"}

    @app.post("/api/clients/stage")
    async def configure_pc_stage(request: Request, payload: StageSetup):
        _require_loopback(request)
        _browser_origin(request)
        sdk = Path(payload.sdk_zip.strip().strip('"'))
        if sdk.is_file():
            stage = await run_in_threadpool(prepare_stage, runtime.settings.data_dir, payload.sdk_zip, filename=PC_STAGE)
            return {**stage, "scope": "pc"}
        result = await proxy(request, "api/clients/stage")
        if result.status_code == 200:
            (runtime.settings.data_dir / PC_STAGE).unlink(missing_ok=True)
        return result

    @app.api_route("/api/clients/stage", methods=["GET", "HEAD"])
    async def pc_stage(request: Request):
        _require_loopback(request)
        if (runtime.settings.data_dir / PC_STAGE).is_file():
            return stage_file(runtime.settings.data_dir, PC_STAGE)
        return await proxy(request, "api/clients/stage")

    @app.api_route("/{full_path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"])
    async def proxy(request: Request, full_path: str):
        _require_loopback(request)
        raw_path = request.scope.get("raw_path")
        path = raw_path.decode("ascii") if raw_path else quote(request.url.path, safe="/")
        query = request.scope["query_string"].decode("ascii")
        target = f"{runtime.upstream}{path}" + (f"?{query}" if query else "")
        excluded = connection_headers(request.headers) | {"host", "x-admin-token", "authorization"}
        headers = {
            k: v for k, v in request.headers.items() if k.lower() not in excluded
        }
        headers["X-Admin-Token"] = runtime.admin_token
        if full_path == "api/clients/voice-input":
            headers["X-Companion-Desktop"] = "1"
        authority = urlsplit(runtime.upstream).netloc
        headers["Host"] = authority
        origin = _browser_origin(request)
        if "origin" in headers and origin == request.headers.get("host"):
            headers["origin"] = runtime.upstream
        poll = request.method == "GET" and full_path in POLL_PATHS
        try:
            if poll:
                upstream_resp = await runtime.http.request(request.method, target, headers=headers)
            else:
                content = request.stream() if request.headers.get("content-length", "0") != "0" or (
                    "transfer-encoding" in request.headers
                ) else b""
                upstream_req = runtime.bulk_http.build_request(request.method, target, headers=headers, content=content)
                if full_path in ("api/journal/trial", "api/clients/voice-input", "api/watch/tick"):
                    upstream_req.extensions["timeout"]["read"] = 600.0
                upstream_resp = await runtime.bulk_http.send(upstream_req, stream=True)
        except httpx.HTTPError:
            return offline(request, full_path)
        if request.method == "GET" and full_path in {"", "companion"} and upstream_resp.status_code >= 500:
            await upstream_resp.aclose()
            return offline(request, full_path)

        if poll and full_path == "api/status" and upstream_resp.status_code == 200:
            try:
                data = upstream_resp.json()
                data["tts"] = runtime.tts.status()
                data["cloudGateway"] = True
                runtime.outbox.last_ok = int(time.time())
                data["continuity"] = await asyncio.to_thread(runtime.outbox.status)
                data["localCapture"] = await asyncio.to_thread(runtime.capture.status)
                if hasattr(runtime, "ptt"):
                    local_only(request)
                    data["localPtt"] = runtime.ptt_status()
                return JSONResponse(data, headers={"Cache-Control": "no-store"})
            except ValueError:
                pass

        excluded = connection_headers(upstream_resp.headers)
        if poll:
            # httpx decodes buffered bodies. Streaming below forwards the encoded bytes as-is.
            excluded |= {"content-length", "content-encoding"}
        out_headers = {k: v for k, v in upstream_resp.headers.items() if k.lower() not in excluded}
        if poll:
            return Response(upstream_resp.content, status_code=upstream_resp.status_code, headers=out_headers)

        async def stream_response():
            try:
                async for chunk in upstream_resp.aiter_raw():
                    yield chunk
            finally:
                with anyio.CancelScope(shield=True):
                    await upstream_resp.aclose()

        return StreamingResponse(stream_response(), status_code=upstream_resp.status_code, headers=out_headers)

    return app


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    if not CLOUD_ADMIN_CONFIG.is_file():
        log.error("未找到云端配置 %s", CLOUD_ADMIN_CONFIG)
        return 1
    admin_cfg = json.loads(CLOUD_ADMIN_CONFIG.read_text("utf-8"))
    settings = load_runtime_settings(Settings(_env_file=ROOT / ".env"))
    port = int(os.getenv("MUTSUMI_GATEWAY_PORT", str(settings.admin_port or 8080)))
    runtime = GatewayRuntime(admin_cfg)
    app = create_gateway_app(runtime)
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", proxy_headers=False)
    server = uvicorn.Server(config)
    runtime._server = server
    with closing(runtime._tts_db):
        asyncio.run(server.serve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
