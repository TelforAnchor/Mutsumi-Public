"""FastAPI 入口。

启动：uvicorn app.main:app --host 127.0.0.1 --port 18080
"""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.admin.access_api import router as access_router
from app.admin.adaptation_api import router as adaptation_router
from app.admin.api import register_admin_routes
from app.admin.benchmark_api import router as benchmark_router
from app.admin.clients_api import router as clients_router
from app.admin.config_api import router as config_router
from app.admin.desktop_api import router as desktop_router
from app.admin.journal_api import router as journal_router
from app.admin.life_api import router as life_router
from app.admin.life_templates_api import router as life_templates_router
from app.admin.memory_api import router as memory_router
from app.admin.monitor_api import router as monitor_router
from app.admin.napcat_api import router as napcat_router
from app.admin.nouns_api import router as nouns_router
from app.admin.packets_api import router as packets_router
from app.admin.plans_api import router as plans_router
from app.admin.proactive_api import router as proactive_router
from app.admin.sticker_api import router as sticker_router
from app.admin.system_api import router as system_router
from app.admin.vision_api import router as vision_router
from app.bootstrap import load_runtime_settings
from app.config import get_settings
from app.core.logging import get_logger
from app.services import AppContext, build, set_active

log = get_logger("main")

STATIC_DIR = Path(__file__).parent / "admin" / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings=load_runtime_settings(get_settings())
    link=None
    pair_dir=settings.data_dir/"client-pair"
    resume_phone=False
    if (pair_dir/"control.db").is_file() and not settings.client_link_enabled:
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect((pair_dir/"control.db").resolve().as_uri()+"?mode=ro",uri=True)) as db:
            resume_phone=db.execute("SELECT owner FROM control WHERE slot=1").fetchone()==("phone",)
    if settings.client_link_enabled or resume_phone:
        from clients.sync.link import Link
        link = Link(
            pair_dir, settings.data_dir, port=settings.client_link_port,
            handshake_timeout=settings.handoff_timeout_seconds, cloud_brain_mode=settings.cloud_brain_mode,
        )
    app.state.startup_state = "starting"
    try:
        if link and settings.cloud_brain_mode:
            with link.lock:
                if link.control.status()["owner"] == "phone":
                    takeover = link.force_pc_takeover()
                    log.info("云端大脑启动时接管总控 · epoch=%s", takeover["epoch"])
                else:
                    link.cancel_handoff()
        if link and link.control.status()["owner"] == "phone":
            # Serve the waiting page without opening the PC writer.
            app.state.phone_handoff = (link, settings)
            app.state.startup_state = "waiting_for_phone"
            stop = asyncio.Event()
            task = asyncio.create_task(resume_from_phone(app, settings, link, stop))
            try:
                yield
            finally:
                stop.set()
                await task
                del app.state.phone_handoff
        else:
            async with running_context(app, settings, link):
                yield
    finally:
        if link:
            await asyncio.to_thread(link.close)


async def resume_from_phone(app, settings, link, stop):
    log.info("电脑等待手机交还总控，配对和等待页面已启动")
    loop = asyncio.get_running_loop()
    deadline = loop.time() + settings.handoff_timeout_seconds

    def ready_or_takeover():
        with link.lock:
            row = link.control.status()
            if row["owner"] == "pc" and row["phase"] == "ready":
                return True
            if stop.is_set() or loop.time() < deadline:
                return False
            takeover = link.force_pc_takeover()
            log.warning("等待手机交还总控超过 %s 秒，电脑已接管 · epoch=%s",
                        settings.handoff_timeout_seconds, takeover["epoch"])
            return True

    try:
        while not stop.is_set():
            if await asyncio.to_thread(ready_or_takeover):
                break
            try:
                await asyncio.wait_for(stop.wait(), timeout=min(.25, max(0, deadline - loop.time())))
            except TimeoutError:
                continue
        if stop.is_set():
            return
        async with running_context(app, settings, link):
            await stop.wait()
    except Exception:
        app.state.startup_state = "startup_failed"
        log.exception("等待交接期间或交接后，电脑后台启动失败")


def capture_epoch(context, link, kind):
    if kind == "watch_screen":
        allowed = context.watch.screen_permitted()
    elif kind == "watch_audio":
        allowed = context.watch.audio_permitted()
    elif kind in {"screen", "game"}:
        allowed = context.screen.permitted(game=kind == "game")
    else:
        allowed = context.media.permitted(invited=kind == "audio")
    if allowed:
        state = link.control.status()
        if state["owner"] == "pc" and state["phase"] == "ready":
            return state["epoch"]
    return None


@asynccontextmanager
async def running_context(app, settings, link):
    import time

    channels = None
    if link:
        link.admin_upstream = os.getenv("MUTSUMI_INTERNAL_ADMIN_URL") or f"http://127.0.0.1:{settings.admin_port}"
        link.admin_token = settings.admin_token
        with link.lock:
            link.busy=lambda:True
    context = build(settings) if link else build()
    started = False
    try:
        if link:
            context.tts.remote_bridge = link
            if settings.cloud_brain_mode:
                link.bili.enabled = lambda: (settings.omni_shares_enabled and settings.bili_pc_fallback
                                             and not context._stopping)
                context.pipeline.shared_media.bili_bridge = link.bili
                link.capture.policy = lambda kind: capture_epoch(context, link, kind)
                context.screen.remote_bridge = context.media.remote_bridge = context.watch.remote_bridge = link.capture
        await context.start()
        if link:
            from clients.sync.host import HostedChannels
            channels=HostedChannels(context,link)
            context.channels=channels
            channels.start()
        set_active(context)
        app.state.context = context
        app.state.startup_state = "ready"
        started = True
        yield
    finally:
        # 无论启动成功、启动失败还是正常关停，都要走一遍收尾：
        # 启动到一半抛错时（DB/目录/端口），已经开出去的连接和后台任务不能就这么留着。
        follower_online = bool(link and time.monotonic()-link.last_contact<20)
        try:
            if channels:
                await channels.stop()
            await context.stop()
            if link and not link.cloud_brain_mode and started and (follower_online or time.monotonic()-link.last_contact<20):
                # The role, scheduler, model calls and database have all stopped. Publish their final state.
                link.busy=lambda:False
                phone_handoff_started = False
                ack_deadline = None
                while True:
                    if await asyncio.to_thread(link.recover_disconnected_follower):
                        log.warning("停机前手机交接超时，电脑已保留总控")
                        break
                    row = await asyncio.to_thread(link.control.status)
                    if row["owner"] == "phone":
                        if row["phase"] == "ready" and row["epoch"] == link.ack_epoch:
                            log.info("手机已确认总控交接 · epoch=%s", row["epoch"])
                            break
                        now = time.monotonic()
                        if ack_deadline is None:
                            ack_deadline = now + 55
                        if now >= ack_deadline:
                            log.warning("停机前手机未确认交接 · owner=%s · phase=%s", row["owner"], row["phase"])
                            break
                    elif row["phase"] == "ready":
                        if phone_handoff_started:
                            break
                        job = await asyncio.to_thread(link.begin, "phone")
                        phone_handoff_started = job["target"] == "phone"
                    elif row["target"] == "phone":
                        phone_handoff_started = True
                    await asyncio.sleep(.25)
        except Exception:
            log.exception("停机收尾时出错（继续清理）")
        finally:
            set_active(None)
            app.state.context = None
            if not started:
                log.warning("启动失败，已回滚到未启动状态")


def create_app() -> FastAPI:
    # 先把数据库里的覆盖应用上去：下面要按 `onebot_mode` / `onebot_reverse_path`
    # 决定挂什么路由。等 lifespan 里的 build() 才应用就太晚了。
    settings = load_runtime_settings(get_settings())

    app = FastAPI(
        title="若叶睦 QQ 机器人",
        version=__version__,
        lifespan=lifespan,
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )
    register_admin_routes(app)
    app.include_router(adaptation_router)
    app.include_router(access_router)
    app.include_router(config_router)
    app.include_router(clients_router)
    app.include_router(desktop_router)
    app.include_router(memory_router)
    app.include_router(packets_router)
    app.include_router(nouns_router)
    app.include_router(benchmark_router)
    app.include_router(life_router)
    app.include_router(life_templates_router)
    app.include_router(plans_router)
    app.include_router(monitor_router)
    app.include_router(journal_router)
    app.include_router(napcat_router)
    app.include_router(proactive_router)
    app.include_router(sticker_router)
    app.include_router(system_router)
    app.include_router(vision_router)

    @app.middleware("http")
    async def sync_barrier(request,call_next):
        context=getattr(request.app.state,"context",None)
        channels=getattr(context,"channels",None)
        path=request.url.path
        if channels and path.startswith("/api/") and not path.startswith("/api/clients/") and path!="/api/system/shutdown":
            if not channels.acquire():
                return JSONResponse({"detail":"正在交接，管理操作稍后可用"},status_code=409)
            try:
                return await call_next(request)
            finally:
                channels.release()
        return await call_next(request)

    # ------------------------------------------------------------ 反向 WS 接入
    if settings.onebot_mode == "reverse":
        # 同时挂两个路径：用户配置的那个，以及最常见写法的 /ws/onebot。
        # 少一个"我到底该填哪个"的坑。
        reverse_paths = sorted({settings.onebot_reverse_path, "/ws/onebot"})

        def _make_handler() -> Any:
            async def onebot_reverse(websocket: WebSocket) -> None:
                context: AppContext | None = getattr(websocket.app.state, "context", None)
                if context is None:
                    await websocket.close(code=1013)
                    return
                transport = context.reverse_transport
                if transport is None:
                    await websocket.close(code=1008)
                    return

                token = websocket.query_params.get("access_token") or websocket.headers.get("authorization")
                if not transport.authorize(token, origin=websocket.headers.get("origin")):
                    log.warning("反向连接鉴权失败")
                    await websocket.close(code=1008)
                    return

                await websocket.accept()
                await transport.attach(websocket)
                log.info("OneBot 实现端已接入反向 WS：%s", websocket.url.path)
                try:
                    # ⚠️ 这里**不能**自己去 receive_text()：读 socket 的只有
                    # transport 里的 pump 协程。两个协程并发读同一个 WebSocket
                    # 违反 ASGI 规范，uvicorn 会直接断连——reverse 模式「刚连上就掉」
                    # 就是这么来的。这里只负责等连接结束。
                    await transport.wait_detached()
                except WebSocketDisconnect:
                    pass
                except Exception:
                    log.debug("反向 WS 读取异常", exc_info=True)
                finally:
                    # 只断自己这一条：旧连接晚一步收尾时，新连接可能已经接上了。
                    await transport.detach(websocket)
                    log.info("OneBot 实现端反向 WS 已断开")

            return onebot_reverse

        for reverse_path in reverse_paths:
            app.add_api_websocket_route(reverse_path, _make_handler())

    # -------------------------------------------------------------- 健康检查
    @app.get("/health")
    async def health() -> JSONResponse:
        context: AppContext | None = getattr(app.state, "context", None)
        if context is None:
            startup = getattr(app.state, "startup_state", "starting")
            if startup in {"waiting_for_phone", "startup_failed"}:
                return JSONResponse({"status": startup, "version": __version__, "onebotConnected": False}, status_code=503)
            return JSONResponse({"status": "starting", "version": __version__}, status_code=503)
        connected = context.client.connected
        channels = getattr(context, "channels", None)
        worker = getattr(channels, "worker", None)
        companion_running = worker is not None and not worker.done()
        companion_expected = channels is not None and context.settings.client_channel_enabled
        ready = ((context.settings.qq_channel_enabled and connected) or
                 (companion_expected and companion_running)) and (not companion_expected or companion_running)
        return JSONResponse(
            {
                "status": "ok" if ready else "degraded",
                "version": __version__,
                "onebotConnected": connected,
                "companionWorkerRunning": companion_running,
                "mode": context.settings.onebot_mode,
            },
            status_code=200 if ready else 503,
        )

    # ------------------------------------------------------------ 静态后台 GUI
    if STATIC_DIR.exists():
        app.mount("/assets", StaticFiles(directory=STATIC_DIR / "assets"), name="assets")

        @app.get("/moments", include_in_schema=False)
        @app.get("/image-gen", include_in_schema=False)
        @app.get("/", include_in_schema=False)
        async def index():
            startup = getattr(app.state, "startup_state", "")
            if startup in {"waiting_for_phone", "startup_failed"}:
                failed = startup == "startup_failed"
                title = "后台启动失败" if failed else "等待手机交还总控"
                detail = (
                    "请查看 data/logs/launcher.log 中的启动记录。"
                    if failed else
                    "请打开手机上的正式「若叶睦伴侣」并连接电脑。同步完成后，这里会自动进入控制台。"
                )
                refresh = "" if failed else '<meta http-equiv="refresh" content="3">'
                return HTMLResponse(
                    '<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
                    '<meta name="viewport" content="width=device-width,initial-scale=1">'
                    f'{refresh}<title>{title} · 若叶睦</title>'
                    '<style>body{background:#f4f6ef;color:#263e30;margin:12vh auto;'
                    'padding:0 24px;max-width:620px;font:16px/1.7 system-ui,sans-serif}</style>'
                    f'<main><h1>{title}</h1><p>{detail}</p></main></html>',
                    headers={"Cache-Control": "no-store"},
                )
            return FileResponse(STATIC_DIR / "index.html")
    else:

        @app.get("/moments", include_in_schema=False)
        @app.get("/image-gen", include_in_schema=False)
        @app.get("/", include_in_schema=False)
        async def index_placeholder() -> JSONResponse:
            return JSONResponse(
                {
                    "message": "后台界面尚未构建。开发期请运行 web/ 下的 vite dev server。",
                    "api": "/api/docs",
                }
            )

    return app


app = create_app()
