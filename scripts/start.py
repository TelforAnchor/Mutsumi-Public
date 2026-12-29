"""双击启动入口。

`scripts\\start.bat` 会调用这个脚本。它做四件事：

  1. 检查依赖装没装（没装就给出人话提示，而不是抛一堆 ModuleNotFoundError）
  2. 读一次配置，知道该监听哪个端口
  3. 等服务器起来之后自动打开浏览器
  4. 启动 uvicorn

之所以用 Python 而不是纯批处理：端口、时区这些都要从配置里读，
批处理里解析太容易出错；而且这样报错信息也是人话。
"""

from __future__ import annotations

import os
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


BANNER = """
  若叶睦 QQ 机器人
  ────────────────────────────────────────"""


def _fail(message: str, hint: str = "") -> None:
    print("\n" + "=" * 60)
    print(f"  启动失败：{message}")
    if hint:
        print()
        for line in hint.strip().splitlines():
            print(f"  {line}")
    print("=" * 60)
    if os.name == "nt" and "--no-browser" not in sys.argv and sys.stdin is not None and sys.stdin.isatty():
        input("\n按回车键关闭…")
    sys.exit(1)


def _check_dependencies() -> None:
    missing: list[str] = []
    for module, package in (
        ("fastapi", "fastapi"),
        ("uvicorn", "uvicorn[standard]"),
        ("httpx", "httpx"),
        ("pydantic_settings", "pydantic-settings"),
        ("websockets", "websockets"),
    ):
        try:
            __import__(module)
        except ImportError:
            missing.append(package)

    if missing:
        _fail(
            "依赖还没装好",
            f"缺这些包：{', '.join(missing)}\n\n"
            "请先双击运行：scripts\\setup.bat\n"
            "（它会自动创建虚拟环境并装好所有依赖，只需跑一次）",
        )


def _wait_and_open(url: str, port: int, timeout: float = 40.0, *, companion=False) -> None:
    """等端口真的能连上再开浏览器，免得打开一个「无法访问」。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.4)
            if sock.connect_ex(("127.0.0.1", port)) == 0:
                time.sleep(0.6)  # 让首屏资源就绪
                webbrowser.open(url)
                if companion:
                    from clients.windows.window import open_window
                    open_window(url+"companion")
                return
        time.sleep(0.4)
    print(f"\n  （浏览器没能自动打开，请手动访问 {url}）")


def _port_in_use(host: str, port: int) -> bool:
    """端口上有人在监听吗。连得上就算有人——比 bind 试探更准，
    也不会因为 SO_REUSEADDR 这种平台差异误判。"""
    probe = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex((probe, port)) == 0


def main() -> None:
    print(BANNER)

    _check_dependencies()

    try:
        from app.bootstrap import load_runtime_settings
    except Exception as exc:  # pragma: no cover - 只在配置坏掉时触发
        _fail(f"配置读不出来：{exc}", "检查 .env 是否有格式错误。")

    try:
        # 必须走这个入口：端口也可能被后台界面覆盖过，直接 get_settings() 只会读 .env。
        settings = load_runtime_settings()
    except Exception as exc:
        _fail(f"配置读不出来：{exc}", "检查 .env 是否有格式错误。")
        return

    host = settings.admin_host
    port = settings.admin_port
    url = f"http://{'127.0.0.1' if host in ('0.0.0.0', '::') else host}:{port}/"

    print(f"  数据目录  {settings.data_dir.resolve()}")
    print(f"  后台地址  {url}")
    print("  请在 Web 控制台安全关闭机器人。" if "--no-browser" in sys.argv else "  关闭这个窗口即可停止机器人。")
    print("  ────────────────────────────────────────\n")

    # 先自己看一眼端口，别等 uvicorn 抛一坨 OSError 出来。
    #
    # 这个预检是有必要的：uvicorn 是先跑 lifespan（于是日志里会出现「若叶睦已启动」
    # 「Application startup complete」）**再**绑端口，绑定失败时那串报错读起来像
    # 「程序坏了」，而真实情况只是「已经有一个在跑了」。而且此时浏览器多半已经被
    # 打开到了那个旧实例上——两边一叠加，用户彻底不知道发生了什么。
    if _port_in_use(host, port):
        print(f"  端口 {port} 上已经有一个实例在跑了 —— 不需要再启动一个。")
        print(f"  正在给你打开它：{url}")
        print()
        print("  如果那个页面打不开，说明它卡住了：")
        print("    请先正常关闭本 bot 的启动窗口，勿结束其他应用的 Python 进程。")
        print("  ────────────────────────────────────────")
        # 已有后台时只唤回桌宠，不再创建另一份聊天服务。
        try:
            import httpx

            headers = {"X-Admin-Token": settings.admin_token} if settings.admin_token else {}
            with httpx.Client(timeout=4, trust_env=False) as client:
                client.post(url + "api/desktop/command", headers=headers, json={"action": "start"})
        except Exception:
            pass  # 老版本后台没有桌宠接口时，原有打开网页行为仍然有效。
        if "--no-browser" not in sys.argv:
            webbrowser.open(url)
            if settings.client_link_enabled and settings.client_channel_enabled:
                from clients.windows.window import open_window
                open_window(url+"companion")
        if os.name == "nt" and "--no-browser" not in sys.argv and sys.stdin is not None and sys.stdin.isatty():
            input("\n  按回车键关闭这个窗口…")
        return

    if "--no-browser" not in sys.argv:
        threading.Thread(target=_wait_and_open, args=(url, port),kwargs={"companion":settings.client_link_enabled and settings.client_channel_enabled}, daemon=True).start()

    from scripts.cloud_gateway import cloud_mode_configured
    from scripts.cloud_gateway import main as run_cloud_gateway

    if cloud_mode_configured():
        print("  运行模式  云端伴侣本地网关（Web 连云端唯一大脑 + 本地桌宠 / GPU 语音桥 / 全量备份）")
        print("            （如需退回纯本地引擎，设环境变量 MUTSUMI_FORCE_LOCAL=1）")
        print("  ────────────────────────────────────────\n")
        os.environ["MUTSUMI_GATEWAY_PORT"] = str(port)
        run_cloud_gateway()
        return

    import uvicorn

    try:
        from app.main import app

        while True:
            restore_requests: list[tuple[Path, str]] = []
            server = uvicorn.Server(uvicorn.Config(app, host=settings.admin_host, port=settings.admin_port, log_level="info"))
            app.state.request_exit = lambda current_server=server: setattr(current_server, "should_exit", True)

            def request_restore(path: Path, scope: str, requests=restore_requests, current_server=server) -> None:
                if not requests:
                    requests.append((path, scope))
                    current_server.should_exit = True

            app.state.request_restore = request_restore
            server.run()  # lifespan 已排空任务并关闭所有旧组件，之后才允许替换数据库。
            if not restore_requests:
                break
            from app.config import get_settings
            from app.main import create_app
            from app.restore import restore_stopped

            path, scope = restore_requests[0]
            result = restore_stopped(settings, path, expected_bundle=scope)
            if result.get("requiresManualRecovery"):
                _fail(str(result["message"]))
            print(result["message"])
            get_settings.cache_clear()
            settings = load_runtime_settings(get_settings())
            app = create_app()
    except KeyboardInterrupt:
        pass
    except OSError as exc:
        _fail(
            f"端口 {port} 起不来：{exc}",
            f"可能已经有另一个实例在跑了。\n"
            f"先打开 {url} 看看；如果打不开，换个端口：改 .env 里的 MUTSUMI_ADMIN_PORT。",
        )


if __name__ == "__main__":
    main()
