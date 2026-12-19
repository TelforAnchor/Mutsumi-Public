"""Start one local bot service or attach the Windows window to the one already running."""
import argparse
import json
import msvcrt
import os
import secrets
import socket
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, simpledialog

import httpx
import uvicorn

from clients.windows.window import open_window


def run(args):
    root=args.profile.resolve()
    root.mkdir(exist_ok=True,parents=True)
    # Resolve relative paths against the private install profile, including third-party programs.
    os.chdir(root)
    host="127.0.0.1"
    port=args.admin_port
    if not args.smoke_result:
        with httpx.Client(timeout=1,trust_env=False) as http:
            try:
                url=f"http://{host}:{port}"
                page=http.get(url+"/companion")
                if page.is_success and "若叶睦 · 伴侣" in page.text:
                    open_window(url+"/companion")
                    return
            except httpx.RequestError:
                pass
    lock=(root/"instance.lock").open("a+b")
    lock.seek(0)
    try:
        msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
    except OSError as exc:
        raise ValueError("这个安装档案已经启动，正在等待手机交回或服务就绪") from exc
    data=root/"data"
    pin=data/"owner-binding.json"
    if not pin.exists():
        user=""
        if not args.smoke_result:
            gui=tk.Tk()
            gui.withdraw()
            user=simpledialog.askstring("首次设置","如需同时使用 QQ，请填自己的 QQ 号。仅使用伴侣可以留空。",parent=gui)
            gui.destroy()
            if user is None:
                return
            if user and (not user.strip().isdigit() or int(user)<=0):
                raise ValueError("QQ 号应为正整数")
        os.environ["MUTSUMI_ALLOWED_USERS"]=str(int(user) if user else secrets.randbelow(2**30)+1)
    os.environ.update(MUTSUMI_DATA_DIR=str(data),MUTSUMI_ADMIN_HOST=host,MUTSUMI_ADMIN_PORT=str(port),
                      MUTSUMI_CLIENT_LINK_ENABLED="true",MUTSUMI_CLIENT_LINK_PORT=str(args.port),
                      MUTSUMI_NAPCAT_AUTOSTART="false")
    if args.smoke_result:
        os.environ.update(MUTSUMI_WEATHER_ENABLED="false",MUTSUMI_RESOURCE_GAME_MODE="true")
    from app.bootstrap import load_runtime_settings
    from app.config import get_settings
    settings=load_runtime_settings(get_settings())
    from app.main import app
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
        listener.bind((host,settings.admin_port))
        port=listener.getsockname()[1]
        url=f"http://{host}:{port}"
        server=uvicorn.Server(uvicorn.Config(app,host=host,port=port,log_config=None,access_log=False,loop="asyncio",http="h11",ws="websockets",lifespan="on"))
        app.state.request_exit=lambda:setattr(server,"should_exit",True)
        def ready():
            while not server.started and not server.should_exit:
                time.sleep(.12)
            if not server.started:
                return
            if not args.smoke_result:
                open_window(url+"/companion")
                return
            try:
                with httpx.Client(base_url=url,timeout=8,trust_env=False) as http:
                    info=http.get("/api/clients/status").json()
                    assert info["running"] and http.get("/companion").is_success and http.get("/").is_success
                    ctx=app.state.context
                    facts={"bound":ctx.access.owner() is not None,"owner":info["owner"],
                           "memory_rows":ctx.memory.db.scalar("SELECT count(*) FROM messages"),
                           "api_configured":ctx.models.is_available("chat"),
                           "snapshot":bool(ctx.memory.role_snapshot(ctx.clock.now()).public())}
            except Exception as exc:
                facts={"error":repr(exc)}
            args.smoke_result.write_text(json.dumps(facts),encoding="utf8")
            server.should_exit=True
        threading.Thread(target=ready,daemon=True).start()
        server.run(sockets=[listener])

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--profile",type=Path,default=Path(os.environ["LOCALAPPDATA"])/"MutsumiCompanionPublic")
    p.add_argument("--port",type=int,default=19471)
    p.add_argument("--admin-port",type=int,default=8080)
    p.add_argument("--smoke-result",type=Path)
    args=p.parse_args()
    try:
        run(args)
    except BaseException as exc:
        if args.smoke_result:
            args.smoke_result.write_text(json.dumps({"error":repr(exc)}),encoding="utf8")
        elif not isinstance(exc,KeyboardInterrupt):
            messagebox.showerror("伴侣启动失败",str(exc))
        raise

if __name__=="__main__":
    main()
