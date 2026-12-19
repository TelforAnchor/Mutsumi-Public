"""无控制台的双击入口；服务仍使用独立进程，避免重复启动。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import webbrowser
from contextlib import suppress
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def launch() -> None:
    import httpx

    from app.bootstrap import load_runtime_settings

    settings = load_runtime_settings()
    host = "127.0.0.1" if settings.admin_host in {"0.0.0.0", "::"} else settings.admin_host
    url = f"http://{host}:{settings.admin_port}/"
    with httpx.Client(trust_env=False, timeout=3) as client:
        def ready() -> bool:
            try:
                result = client.get(url + "health")
                data = result.json()
                return (result.status_code in {200, 503} and isinstance(data, dict)
                        and isinstance(data.get("onebotConnected"), bool))
            except (httpx.HTTPError, ValueError):
                return False

        process = None
        if not ready():
            from scripts.start import _port_in_use

            if _port_in_use(host, settings.admin_port):
                raise RuntimeError(f"端口 {settings.admin_port} 已被占用，但控制台暂未响应。请查看 data/logs/launcher.log；已有实例不会重复启动。")
            environment = dict(os.environ)
            environment.pop("PYTHONUTF8", None)
            environment["PYTHONIOENCODING"] = "utf-8"
            log_path = ROOT / "data/logs/launcher.log"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with log_path.open("ab", buffering=0) as log:
                process = subprocess.Popen(
                    [str(ROOT / ".venv/Scripts/python.exe"), "-u", str(ROOT / "scripts/start.py"), "--no-browser"],
                    cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                    env=environment, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                )
            deadline = time.monotonic() + 60
            while not ready():
                if process.poll() is not None:
                    raise RuntimeError("后台未能启动，请查看 data/logs/launcher.log。")
                if time.monotonic() >= deadline:
                    raise RuntimeError("后台尚未就绪，请查看 data/logs/launcher.log；稍后可再次双击启动入口查看。")
                time.sleep(0.4)
        else:
            headers = {"X-Admin-Token": settings.admin_token} if settings.admin_token else {}
            with suppress(httpx.HTTPError):
                client.post(url + "api/desktop/command", headers=headers, json={"action": "start"})
        webbrowser.open(url, new=0)


def main() -> None:
    # 同时双击时只让一个启动器检查和创建服务，锁随启动器退出释放。
    lock_path = ROOT / "var/launcher.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    error = None
    with lock_path.open("a+b") as lock:
        if os.name == "nt":
            import msvcrt

            lock.seek(0, 2)
            if lock.tell() == 0:
                lock.write(b"0")
                lock.flush()
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                return
        try:
            launch()
        except Exception as exc:
            error = exc
    # 错误提示等待用户关闭时，也应允许下一次正常启动。
    if error is not None:
        log = ROOT / "var/launcher-error.json"
        log.write_text(json.dumps({"error": str(error)}, ensure_ascii=False), encoding="utf-8")
        if os.name == "nt":
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, str(error), "小睦启动", 0x10)
        raise error


if __name__ == "__main__":
    main()
