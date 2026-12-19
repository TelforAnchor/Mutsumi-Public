"""NapCat（QQ 协议端）的探测与控制。

**必须说清楚的一件事：机器人无法用 QQ 账号密码登录。**
登录是 NapCat 这个独立程序完成的——它扫码、保存会话、处理风控。
所以这一页做的是「引导」而不是「代填账号密码」：

  1. 自动探测机器上装没装 NapCat（常见路径 + 进程 + 端口）
  2. 找到了就一键启动
  3. 一键打开它的登录界面（扫码）
  4. 实时显示「NapCat 有没有连到我」以及该填什么地址

把密码交给机器人既无必要也极危险（明文落盘 + 腾讯风控对程序化登号极敏感），
所以这里**不提供**账号密码输入框。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import socket
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app.admin.api import Ctx
from app.core.logging import get_logger

log = get_logger("admin.napcat")

router = APIRouter(prefix="/api/napcat", tags=["napcat"])

IS_WINDOWS = os.name == "nt"

# NapCat 常见安装形态：目录名 + 里面的启动文件。
#
# ⚠️ **顺序有意义**：`.bat` 启动器排在 `NapCatWinBootMain.exe` 前面。
# `NapCatWinBootMain.exe` 是底层引导程序，必须带「QQ 路径 + 注入 DLL 路径」两个参数、
# 并且要设好 NAPCAT_* 环境变量才能工作；裸跑它只会得到一个什么都不干的僵尸进程。
# （v1 把它排在最前面，于是「启动 NapCat」这个按钮永远点不出二维码。）
_LAUNCH_CANDIDATES = (
    "launcher.bat",
    "launcher-user.bat",
    "launcher-win10.bat",
    "launcher-win10-user.bat",
    "start.bat",
    "napcat.bat",
    "NapCat.Shell.exe",
    "napcat.sh",
)
# 只有这些说明是「纯 Shell 版」——可以自己拼参数启动
_SHELL_BOOT = "NapCatWinBootMain.exe"
_SHELL_HOOK = "NapCatWinBootHook.dll"
_SHELL_MAIN = "napcat.mjs"

# 这些文件永远不能当「启动入口」用（名字里带 napcat，但裸跑没有意义）
_NEVER_LAUNCH = frozenset(
    {
        _SHELL_BOOT.lower(),
        _SHELL_HOOK.lower(),
        "killqq.bat",
        "quickloginexample.bat",
    }
)

_DIR_HINTS = ("napcat", "NapCatQQ", "NapCat", "napcat-shell", "NapCat.Shell")

# NapCat 的 WebUI 默认端口（扫码登录、改配置都在那）
WEBUI_PORT = 6099
# 端口被占时 NapCat 会自己往后挪（6099 → 6100 → …），所以不能写死一个：
# 优先读它打进控制台的地址，读不到就在这个小范围里探。
WEBUI_PORT_SCAN = tuple(range(WEBUI_PORT, WEBUI_PORT + 12))

# 控制台输出里的 ANSI 颜色码，显示给用户前要洗掉
_ANSI = re.compile(r"\x1b\[[0-9;]*m")
# 从 NapCat 输出里抠出「二维码存哪了」和「WebUI 地址（含 token）」
_QR_PATH_RE = re.compile(r"二维码已保存到\s*[：:]?\s*(.+?qrcode\.png)", re.IGNORECASE)
_WEBUI_URL_RE = re.compile(r"http://127\.0\.0\.1:(\d+)/webui\?token=([0-9a-fA-F]+)")
_QUICK_LOGIN_RE = re.compile(r"^\s*\d+\.\s*(\d{5,12})\s+(\S+)\s*$", re.MULTILINE)

# 控制台日志留在 data/logs 下，用户能在界面上直接看到它说了什么。
# 把输出丢掉是 v1 最坑的地方：NapCat 明明会告诉你哪里错了，结果全被 DEVNULL 吃了。
CONSOLE_LOG_NAME = "napcat-console.log"
_CONSOLE_TAIL_LINES = 60


@dataclass
class NapCatInstall:
    path: str
    launch: str
    kind: str  # windows / shell / unknown

    def to_dict(self) -> dict[str, Any]:
        return {"path": self.path, "launch": self.launch, "kind": self.kind}


@dataclass
class ShellEntry:
    """纯 Shell 版的三个必备文件。"""

    boot: Path
    hook: Path
    main: Path


# ------------------------------------------------------------------ QQ 路径
#
# NapCat 需要知道「往哪个 QQ 里注入」。官方 launcher.bat 是从注册表找的：
#   HKLM\SOFTWARE\WOW6432Node\...\Uninstall\QQ → UninstallString → 那个目录 + QQ.exe
# QQ 装在非默认盘（D:\QQ、E:\...\qq）时，只有这条路靠谱，所以必须照做。
_QQ_REGISTRY_KEYS = (
    r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\QQ",
    r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\QQ",
)


def _qq_from_registry() -> str:
    if not IS_WINDOWS:
        return ""
    try:
        import winreg
    except ImportError:  # pragma: no cover - 只在非 Windows 上发生
        return ""

    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for key in _QQ_REGISTRY_KEYS:
            try:
                with winreg.OpenKey(hive, key) as handle:
                    raw, _ = winreg.QueryValueEx(handle, "UninstallString")
            except OSError:
                continue
            exe = Path(str(raw).strip().strip('"')).parent / "QQ.exe"
            if exe.exists():
                return str(exe)
    return ""


def resolve_qq_path(directory: Path) -> str:
    """找到要注入的 QQ.exe。注册表优先，其次挨着 NapCat 找。"""
    if not IS_WINDOWS:
        return ""
    found = _qq_from_registry()
    if found:
        return found
    for candidate in (
        directory / "QQ" / "QQ.exe",
        directory / "QQ.exe",
        directory.parent / "QQ" / "QQ.exe",
        directory.parent / "qq" / "QQ.exe",
    ):
        if candidate.exists():
            return str(candidate)
    return ""


def _shell_entry(directory: Path) -> ShellEntry | None:
    if not IS_WINDOWS:
        return None
    boot = directory / _SHELL_BOOT
    hook = directory / _SHELL_HOOK
    main = directory / _SHELL_MAIN
    if boot.exists() and hook.exists() and main.exists():
        return ShellEntry(boot=boot, hook=hook, main=main)
    return None


def _boot_env(directory: Path, entry: ShellEntry) -> dict[str, str]:
    """`launcher.bat` 会设的那五个变量。少一个，napcat.mjs 就找不到了。"""
    env = dict(os.environ)
    env.update(
        {
            "NAPCAT_PATCH_PACKAGE": str(directory / "qqnt.json"),
            "NAPCAT_LOAD_PATH": str(directory / "loadNapCat.js"),
            "NAPCAT_INJECT_PATH": str(entry.hook),
            "NAPCAT_LAUNCHER_PATH": str(entry.boot),
            "NAPCAT_MAIN_PATH": str(entry.main),
        }
    )
    return env


# ------------------------------------------------------------- 控制台输出


def _console_log_path(context: Ctx) -> Path:
    return Path(context.settings.logs_dir) / CONSOLE_LOG_NAME


def _clean_console(text: str) -> str:
    return _ANSI.sub("", text).replace("\r\n", "\n")


def read_console(context: Ctx, *, lines: int = _CONSOLE_TAIL_LINES) -> str:
    path = _console_log_path(context)
    if not path.exists():
        return ""
    try:
        raw = path.read_bytes()
    except OSError:
        return ""
    text = _clean_console(raw.decode("utf-8", errors="replace"))
    tail = text.splitlines()[-lines:]
    return "\n".join(tail)


# --------------------------------------------------------------------- 探测


def _iter_candidate_dirs() -> list[Path]:
    roots: list[Path] = []
    for env in ("USERPROFILE", "LOCALAPPDATA", "APPDATA", "ProgramFiles", "ProgramFiles(x86)"):
        value = os.environ.get(env)
        if value:
            roots.append(Path(value))
    roots.extend(Path(drive + ":\\") for drive in ("C", "D", "E") if Path(f"{drive}:\\").exists())

    seen: set[Path] = set()
    for root in roots:
        if not root.exists():
            continue
        try:
            for child in root.iterdir():
                if not child.is_dir():
                    continue
                if child.name.lower() in {hint.lower() for hint in _DIR_HINTS} and child not in seen:
                    seen.add(child)
                    yield child
            # 再浅一层（很多人放在 D:\Tools\NapCat 这种位置）
            for child in root.iterdir():
                if not child.is_dir():
                    continue
                try:
                    for grand in child.iterdir():
                        if (
                            grand.is_dir()
                            and grand.name.lower() in {h.lower() for h in _DIR_HINTS}
                            and grand not in seen
                        ):
                            seen.add(grand)
                            yield grand
                except (PermissionError, OSError):
                    continue
        except (PermissionError, OSError):
            continue


def _find_launcher(directory: Path) -> str:
    """找一个**能直接双击运行**的启动入口。

    `NapCatWinBootMain.exe` 明确排除在外：它是底层引导程序（要参数 + 环境变量），
    名字里虽然带 napcat，但裸跑它只会得到僵尸进程。
    """
    candidates = _LAUNCH_CANDIDATES if IS_WINDOWS else ("napcat.sh",)
    for name in candidates:
        candidate = directory / name
        if candidate.exists():
            return str(candidate)
    # 退一步：找名字里带 napcat 的可执行/脚本
    patterns = ("*.exe", "*.bat", "*.cmd", "*.sh") if IS_WINDOWS else ("*.sh",)
    for pattern in patterns:
        for candidate in directory.glob(pattern):
            if candidate.name.lower() in _NEVER_LAUNCH:
                continue
            if "napcat" in candidate.name.lower():
                return str(candidate)
    return ""


def detect_installs() -> list[NapCatInstall]:
    found: list[NapCatInstall] = []
    for directory in _iter_candidate_dirs():
        launch = _find_launcher(directory)
        if not launch:
            continue
        suffix = Path(launch).suffix.lower()
        kind = "shell" if suffix == ".sh" else "windows" if suffix in (".exe", ".bat", ".cmd") else "unknown"
        found.append(NapCatInstall(path=str(directory), launch=launch, kind=kind))
    return found


def _port_open(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.35)
        return sock.connect_ex((host, port)) == 0


def _run_quiet(args: list[str], *, timeout: float = 8.0) -> subprocess.CompletedProcess[bytes] | None:
    """跑一个外部命令，**不做文本解码**。

    Windows 上 `text=True` 会用控制台的 GBK 去解码，而 tasklist 的输出里可能
    带中文进程名——会抛 UnicodeDecodeError。更阴的是它发生在子线程里，
    表面只留一条警告，很容易被忽略。所以这里拿 bytes 自己解。
    """
    try:
        return subprocess.run(args, capture_output=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return None


def _decode_output(raw: bytes | None) -> str:
    if not raw:
        return ""
    for encoding in ("utf-8", "gbk"):
        text = raw.decode(encoding, errors="replace")
        if "\ufffd" not in text:
            return text
    return raw.decode("utf-8", errors="replace")


def _process_running() -> list[str]:
    """找找有没有 NapCat 相关的进程在跑。取不到就返回空，不影响主流程。"""
    if not IS_WINDOWS:
        return []
    completed = _run_quiet(["tasklist", "/FO", "CSV", "/NH"])
    if completed is None:
        return []

    hits: list[str] = []
    for line in _decode_output(completed.stdout).splitlines():
        name = line.split(",")[0].strip().strip('"')
        if name and ("napcat" in name.lower() or Path(name).stem.lower() == "qq"):
            hits.append(name)
    return sorted(set(hits))


def _is_our_own_process(name: str) -> bool:
    return name.lower().startswith(("python", "pythonw"))


# ------------------------------------------------------------- 进程树与清理
#
# 为什么需要「进程树」：NapCat.Shell 的 NapCatWinBootMain.exe 只负责把 DLL 注入
# 它拉起来的那个 QQ，NetCat 的 JS 运行时其实活在 **QQ 进程里**。
# 所以只杀 NapCatWinBootMain 是没用的——QQ 还活着、WebUI 端口还被占着，
# 用户看到的现象就是「点了结束进程，再启动还是失败」。
#
# 只有窗口能区分「NapCat 的 QQ」和「用户自己的 QQ」（两者路径完全一样），
# 所以只能靠父子关系：QQ 的父链上出现过 NapCat 进程，就是它的。

_CIM_SCRIPT = (
    "Get-CimInstance Win32_Process -Filter \"Name='QQ.exe' or Name like '%NapCat%'\" | "
    "Select-Object ProcessId,ParentProcessId,Name | ConvertTo-Json -Compress"
)


def _process_snapshot() -> list[dict[str, int | str]]:
    """拿到 (pid, 父 pid, 名字) 列表。取不到就返回空，不影响主流程。"""
    if not IS_WINDOWS:
        return []
    completed = _run_quiet(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", _CIM_SCRIPT], timeout=20.0
    )
    if completed is None:
        return []
    text = _decode_output(completed.stdout).strip()
    if not text:
        return []
    try:
        payload = json.loads(text)
    except ValueError:
        return []
    if isinstance(payload, dict):
        payload = [payload]

    out: list[dict[str, int | str]] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        try:
            out.append(
                {
                    "pid": int(item.get("ProcessId") or 0),
                    "parent": int(item.get("ParentProcessId") or 0),
                    "name": str(item.get("Name") or ""),
                }
            )
        except (TypeError, ValueError):
            continue
    return out


def _is_napcat_name(name: str) -> bool:
    return "napcat" in name.lower() and not _is_our_own_process(name)


def running_napcat_pids() -> list[int]:
    """真正属于 NapCat 的进程（不含用户自己的 QQ）。"""
    return sorted(item["pid"] for item in _process_snapshot() if _is_napcat_name(str(item["name"])))


def napcat_is_alive(context: Ctx) -> tuple[bool, str]:
    """NapCat 现在到底活着吗，以及是怎么判断出来的。

    **不能只看进程名。** `NapCatWinBootMain.exe` 是个一次性引导程序：它把 DLL 注入
    QQ 之后就退出了，真正干活的是 QQ 进程里的 NapCat 运行时。所以「按名字查不到」
    并不等于「没在跑」——照着进程名判断，就会在旧实例还活着的时候又启动一个，
    新实例把旧的挤掉、自己又登不上，最后两头空（用户就是这么撞上的）。

    WebUI 端口是更硬的信号：它由 NapCat 运行时自己监听，只要它开着，
    就说明有一个 NapCat 活着并且占着这个账号的登录会话。
    """
    pids = running_napcat_pids()
    if pids:
        return True, f"进程 {', '.join(str(p) for p in pids)}"

    webui = _webui_target(context)
    if webui["port"] and _port_open(int(webui["port"])):
        return True, f"登录界面还在 {webui['url']}"

    return False, ""


def _napcat_qq_pids(snapshot: list[dict[str, int | str]], napcat_pids: set[int]) -> list[int]:
    """沿父链往上找：链上碰到 NapCat 进程的 QQ，就是 NapCat 拉起来的那个。"""
    parents = {int(item["pid"]): int(item["parent"]) for item in snapshot}
    found: list[int] = []
    for item in snapshot:
        if Path(str(item["name"])).stem.lower() != "qq":
            continue
        cursor = int(item["pid"])
        for _ in range(12):  # 父链总有尽头，防环
            parent = parents.get(cursor, 0)
            if not parent:
                break
            if parent in napcat_pids:
                found.append(int(item["pid"]))
                break
            cursor = parent
    return sorted(found)


def terminate_napcat() -> dict[str, list[int]]:
    """结束 NapCat：先杀它拉起来的 QQ，再杀 NapCat 自己。

    顺序不能反——先杀父进程的话，父子关系就断了，那些 QQ 会变成认不出来的孤儿，
    继续占着 WebUI 端口和 QQ 登录会话。
    """
    snapshot = _process_snapshot()
    napcat_pids = {int(item["pid"]) for item in snapshot if _is_napcat_name(str(item["name"]))}
    qq_pids = _napcat_qq_pids(snapshot, napcat_pids)

    killed: list[int] = []
    for pid in [*qq_pids, *sorted(napcat_pids)]:
        completed = _run_quiet(["taskkill", "/F", "/T", "/PID", str(pid)], timeout=10.0)
        if completed is not None and completed.returncode == 0:
            killed.append(pid)
    return {"napcat": sorted(napcat_pids), "qq": qq_pids, "killed": killed}


# --------------------------------------------------------------------- 接口


def _webui_target(context: Ctx) -> dict[str, Any]:
    """NapCat 的 WebUI 到底在哪、token 是什么。

    NapCat 的 WebUI **必须带 token** 才能进，裸地址会停在「请输入 token」那一屏。
    而端口也不一定是 6099：被占的时候它会自己往后挪（6099 → 6100 …）。
    所以优先读它启动时打进控制台的完整地址，其次才在这个小范围里探端口。
    """
    console = read_console(context)
    match = _WEBUI_URL_RE.search(console)
    if match:
        port = int(match.group(1))
        token = match.group(2)
        return {
            "port": port,
            "token": token,
            "url": f"http://127.0.0.1:{port}/webui?token={token}",
            "source": "console",
        }

    for port in WEBUI_PORT_SCAN:
        if _port_open(port):
            return {
                "port": port,
                "token": "",
                "url": f"http://127.0.0.1:{port}/webui",
                "source": "probe",
            }
    return {
        "port": WEBUI_PORT,
        "token": "",
        "url": context.settings.napcat_webui_url,
        "source": "default",
    }


@router.get("/status")
def status(context: Ctx) -> dict[str, Any]:
    """NapCat 状态。

    **刻意是同步函数**：这里要调 PowerShell 查进程、跑 tasklist、扫盘找安装目录、
    探端口，一次几秒。写成 `async def` 会把它们全压在唯一的事件循环上——
    只要后台停在「QQ 连接」页（前端每 5 秒轮询一次），机器人的回复就会一顿一顿。
    FastAPI 对同步处理函数会放进线程池执行，正好合适。
    """
    settings = context.settings
    webui = _webui_target(context)
    port_open = _port_open(webui["port"]) if webui["port"] else False
    snapshot = _process_snapshot()
    napcat_pids = sorted(
        int(item["pid"]) for item in snapshot if _is_napcat_name(str(item["name"]))
    )
    processes = [name for name in _process_running() if not _is_our_own_process(name)]

    configured = settings.napcat_path
    configured_exists = bool(configured) and Path(configured).exists()
    directory = Path(configured) if configured_exists else None

    entry = _shell_entry(directory) if directory else None
    qq_path = resolve_qq_path(directory) if directory else ""

    # 从 NapCat 自己的输出里读二维码位置和带 token 的 WebUI 地址——
    # 这两个东西用户最需要，却又最难自己找到。
    console = read_console(context)
    qr_match = _QR_PATH_RE.search(console)
    qr_file = Path(qr_match.group(1).strip().strip('"')) if qr_match else None
    if qr_file is None and qr_match is None and directory is not None:
        fallback = directory / "cache" / "qrcode.png"
        qr_file = fallback if fallback.exists() else None

    qr_exists = bool(qr_file and qr_file.exists())

    quick_login = [
        {"qq": match.group(1), "nick": match.group(2)}
        for match in _QUICK_LOGIN_RE.finditer(console)
    ]

    return {
        # 登录相关的能力边界，直接告诉前端该怎么提示用户
        "canLogin": False,
        "loginNote": (
            "机器人不能替你登录 QQ——登录由 NapCat 扫码完成。"
            "把账号密码交给程序既不必要也很危险（明文落盘 + 腾讯风控对程序化登号极敏感）。"
        ),
        "configuredPath": configured,
        "configuredPathExists": configured_exists,
        "detected": [item.to_dict() for item in detect_installs()][:6],
        # 「进程在跑」不等于「登录成功」——三个信号分开报，界面才能说实话。
        # 注意 napcatRunning 只算 NapCat 自己的进程：QQ.exe 里大部分是用户自己开的 QQ，
        # 把它算进来就会出现「明明没开 NapCat 却显示运行中」的假绿。
        "running": bool(napcat_pids),
        "napcatPids": napcat_pids,
        "processes": processes,
        "webuiPort": webui["port"],
        "webuiOpen": port_open,
        "webuiUrl": webui["url"],
        "webuiUrlWithToken": webui["url"] if webui["token"] else "",
        "webuiToken": webui["token"],
        "consoleTail": console,
        "consoleLogPath": str(_console_log_path(context)),
        "qrcodeAvailable": qr_exists,
        "qrcodeAt": str(qr_file) if qr_file else "",
        "qrcodeMtime": (
            int(qr_file.stat().st_mtime) if qr_exists and qr_file is not None else 0
        ),
        "quickLogin": quick_login,
        # 这个目录到底能不能直接启动（纯 Shell 版才自带引导程序）
        "shellReady": entry is not None,
        "qqPath": qq_path,
        "qqFound": bool(qq_path),
        "onebot": {
            "mode": settings.onebot_mode,
            "listenPath": settings.onebot_reverse_path,
            "listenPort": settings.admin_port,
            "forwardUrl": settings.onebot_ws_url,
            "reverseUrl": f"ws://127.0.0.1:{settings.admin_port}{settings.onebot_reverse_path}",
            "connected": context.client.connected,
            "tokenSet": bool(settings.onebot_reverse_token or settings.onebot_access_token),
        },
        "platform": sys.platform,
    }


@router.get("/qrcode")
async def qrcode(context: Ctx) -> FileResponse:
    """把 NapCat 刚生成的二维码直接给界面显示。

    NapCat 会把二维码存成 `cache/qrcode.png`，但没人知道要去找它——
    界面直接画出来，用户扫一下就完事。
    """
    directory = Path(context.settings.napcat_path) if context.settings.napcat_path else None
    console = read_console(context)
    match = _QR_PATH_RE.search(console)
    candidates = []
    if match:
        candidates.append(Path(match.group(1).strip().strip('"')))
    if directory:
        candidates.append(directory / "cache" / "qrcode.png")

    for candidate in candidates:
        if candidate.exists():
            return FileResponse(
                candidate,
                media_type="image/png",
                headers={"Cache-Control": "no-store"},
            )
    raise HTTPException(status_code=404, detail="还没有二维码。先点「启动 NapCat」，它会生成一张。")


class PathIn(BaseModel):
    path: str


@router.post("/path")
async def set_path(context: Ctx, payload: PathIn) -> dict[str, Any]:
    """记录 NapCat 的安装目录（用户在界面里选的）。"""
    raw = payload.path.strip().strip('"')
    if not raw:
        raise HTTPException(status_code=400, detail="路径不能为空")

    target = Path(raw)
    if target.is_file():
        target = target.parent
    if not target.exists():
        raise HTTPException(status_code=400, detail=f"路径不存在：{target}")

    context.settings.apply_config({"napcat_path": str(target)})
    context.config_store.save({"napcat_path": str(target)})
    return {"ok": True, "path": str(target), "launch": _find_launcher(target)}


class LaunchIn(BaseModel):
    # 有值就走快速登录（不用扫码），留空就是二维码登录
    qq: str = ""
    # 纯 Shell 版拿不到 QQ 路径时的兜底：用户手动指定
    qqPath: str = ""
    # 已经在跑的时候要不要先把它结束掉再启动（界面上的「重启 NapCat」）
    force: bool = False


def _pick_directory(context: Ctx) -> Path:
    settings = context.settings
    directory = Path(settings.napcat_path) if settings.napcat_path else None
    if directory is not None and directory.exists():
        return directory

    installs = detect_installs()
    if not installs:
        raise HTTPException(
            status_code=404,
            detail=(
                "没找到 NapCat。请先从 GitHub 下载 NapCatQQ 解压到任意目录，"
                "然后在上面填它的安装路径。"
            ),
        )
    directory = Path(installs[0].path)
    settings.apply_config({"napcat_path": str(directory)})
    context.config_store.save({"napcat_path": str(directory)})
    return directory


async def _wait_ports_free(ports: tuple[int, ...], timeout: float = 8.0) -> bool:
    """等 WebUI 端口真的释放。QQ 退出要花一两秒，不等就会起来一个连不上的。"""
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if not any(_port_open(port) for port in ports):
            return True
        await asyncio.sleep(0.4)
    return False


async def _do_launch(
    context: Ctx, *, qq: str, qq_path_override: str, directory: Path, entry: ShellEntry | None
) -> dict[str, Any]:
    console_path = _console_log_path(context)
    console_path.parent.mkdir(parents=True, exist_ok=True)

    if entry is not None:
        qq_path = qq_path_override.strip().strip('"') or resolve_qq_path(directory)
        if not qq_path:
            raise HTTPException(
                status_code=400,
                detail=(
                    "找不到 QQ.exe，没法注入。NapCat 靠注册表定位 QQ，"
                    "如果你把 QQ 装在了非默认位置或用了绿色版，就手动填一下 QQ.exe 的完整路径。"
                ),
            )
        if not Path(qq_path).exists():
            raise HTTPException(status_code=400, detail=f"QQ.exe 不存在：{qq_path}")

        command = [str(entry.boot), qq_path, str(entry.hook)]
        if qq.strip():
            command += ["-q", qq.strip()]
        env = _boot_env(directory, entry)
    else:
        launcher = _find_launcher(directory)
        if not launcher:
            raise HTTPException(status_code=404, detail=f"这个目录里没有启动文件：{directory}")
        if Path(launcher).suffix.lower() == ".sh":
            command = ["bash", launcher]
        elif IS_WINDOWS and Path(launcher).suffix.lower() in (".bat", ".cmd"):
            # .bat 必须经 cmd.exe 才能真正执行
            command = ["cmd.exe", "/c", launcher]
        else:
            command = [launcher]
        env = None
        qq_path = ""

    # 每次启动都重写日志：看到的永远是「这一次」发生了什么
    try:
        console = open(console_path, "wb")  # noqa: SIM115 - 句柄交给子进程持有
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"写不了日志文件：{exc}") from exc

    try:
        process = await asyncio.create_subprocess_exec(
            *command,
            cwd=str(directory),
            env=env,
            stdout=console,
            stderr=asyncio.subprocess.STDOUT,
        )
    except OSError as exc:
        console.close()
        raise HTTPException(status_code=500, detail=f"启动失败：{exc}") from exc

    log.info("已启动 NapCat: %s (pid=%s)", " ".join(command), process.pid)

    # 等它把二维码吐出来。等不到也不是错误——有些形态就是慢，界面会自己轮询。
    qr_ready = False
    for _ in range(20):
        await asyncio.sleep(0.5)
        text = read_console(context)
        if _QR_PATH_RE.search(text) or "二维码" in text or "WebUi Token" in text:
            qr_ready = True
            break

    console.close()

    # NapCat 快速登录失败时会说「当前账号(x)已登录,无法重复登录」，但真正的原因
    # 往往是**本机没存下这个号的凭据**（config/passkey.json 是空的）——它的文案
    # 是误导性的。这里把真实原因翻出来，别让用户对着那句话猜。
    text = read_console(context)
    hint = ""
    if qq.strip() and "无法重复登录" in text:
        hint = (
            "快速登录没成功。NapCat 报的是「已登录,无法重复登录」，"
            "但真正的原因通常是本机没存下这个号的登录凭据——"
            "先在下面扫码登录一次，之后快速登录就能用了。"
        )
    elif qq.strip() and "正在快速登录" in text and "成功" not in text:
        hint = "快速登录可能没成，看下面的 NapCat 输出了解详情。"

    return {
        "ok": True,
        "mode": "shell" if entry is not None else "launcher",
        "command": command,
        "pid": process.pid,
        "qqPath": qq_path,
        "qrcodeAvailable": qr_ready,
        "consoleLog": str(console_path),
        "hint": hint,
        "note": hint
        or (
            "已启动。二维码就在下面，用手机 QQ 扫它。"
            if qr_ready
            else "已启动，但还没看到二维码。等几秒后点「刷新状态」；如果一直没有，看下面的 NapCat 输出。"
        ),
    }


@router.post("/launch")
async def launch(context: Ctx, payload: LaunchIn | None = None) -> dict[str, Any]:
    """启动 NapCat。

    纯 Shell 版（自带 `NapCatWinBootMain.exe` + `NapCatWinBootHook.dll`）由我们**自己拼参数**
    启动，而不是去跑 `launcher.bat`。原因有两个：

      · `launcher.bat` 走 UAC 提权，会弹一个用户可能没注意到的对话框，而且它把输出
        丢进自己的窗口，程序侧什么都看不到；
      · 我们需要读它的输出——二维码存哪了、WebUI 的 token 是多少、失败原因是什么。

    **已经在跑的时候不会重复启动。** QQ 同一时间只允许一个客户端登同一个号，
    重复启动只会得到「当前账号已登录,无法重复登录」，而且多出来的实例会把 WebUI
    端口顶到 6100——用户看到的就是「启动失败 + 登录界面要 token」，两头都不知所措。
    """
    payload = payload or LaunchIn()
    directory = _pick_directory(context)
    entry = _shell_entry(directory)

    alive, why = napcat_is_alive(context)
    if alive and not payload.force:
        webui = _webui_target(context)
        raise HTTPException(
            status_code=409,
            detail=(
                f"NapCat 已经在跑了（{why}），不用重复启动。"
                "同一个 QQ 只能登一次，再起一个会把现有的挤掉，结果两个都登不上。"
                "想看登录界面就点「打开登录界面」；"
                "想从头来一遍就点「重启 NapCat」。"
                + (f"（WebUI 在 {webui['url']}）" if webui["port"] else "")
            ),
        )

    if alive and payload.force:
        await _stop_napcat()

    result = await _do_launch(
        context,
        qq=payload.qq,
        qq_path_override=payload.qqPath,
        directory=directory,
        entry=entry,
    )

    # 快速登录失败就**自动改走扫码**，不要留一个登不进去的实例让用户自己收拾。
    #
    # 快速登录需要本机存着这个号的凭据（config/passkey.json）。凭据没了（比如上一次
    # 快速登录失败时被 NapCat 清掉），它就必然报「已登录,无法重复登录」——而这句话
    # 是误导性的：真正的原因是没凭据。与其让用户对着它猜，不如直接把二维码给他。
    if payload.qq.strip() and result.get("hint"):
        log.info("快速登录未成功，自动改走二维码登录")
        await _stop_napcat()
        result = await _do_launch(
            context,
            qq="",
            qq_path_override=payload.qqPath,
            directory=directory,
            entry=entry,
        )
        result["fallbackFrom"] = payload.qq.strip()
        result["note"] = (
            "快速登录没成——本机没存下这个号的凭据（NapCat 报的"
            "「已登录,无法重复登录」是误导，真实原因是没凭据）。"
            "已经自动改成二维码登录，扫下面这张就行。"
        )
        result["hint"] = result["note"]

    return result


async def _stop_napcat() -> dict[str, Any]:
    """结束 NapCat（连同它拉起来的 QQ），并等端口释放。"""
    if not IS_WINDOWS:
        return {"ok": False, "killed": [], "note": "非 Windows 平台请手动结束进程。"}
    result = terminate_napcat()
    freed = await _wait_ports_free(WEBUI_PORT_SCAN)
    return {**result, "portsFree": freed}


@router.post("/stop")
async def stop(context: Ctx) -> dict[str, Any]:
    """结束 NapCat。

    注意要连它拉起来的 **QQ 进程**一起结束：NapCat 的运行时活在 QQ 进程里，
    只杀 NapCatWinBootMain 的话 QQ 还活着、WebUI 端口还被占着，
    用户看到的现象就是「点了结束进程，再启动还是失败」。
    用户自己开的 QQ 不受影响（靠父子关系区分，见 terminate_napcat）。
    """
    del context
    result = await _stop_napcat()
    return {
        "ok": bool(result.get("killed")),
        "killed": result.get("killed", []),
        "qq": result.get("qq", []),
        "portsFree": result.get("portsFree", False),
        "note": result.get("note", ""),
    }


@router.post("/restart")
async def restart(context: Ctx, payload: LaunchIn | None = None) -> dict[str, Any]:
    """结束现有的 NapCat（连它的 QQ），等端口释放，再干净地启动一个。

    这是「启动失败」时最有用的一键：多出来的实例、被占住的端口、卡住的登录会话，
    一次性清干净。
    """
    payload = payload or LaunchIn()
    directory = _pick_directory(context)
    entry = _shell_entry(directory)

    stopped = await _stop_napcat()
    if not stopped.get("portsFree", True):
        raise HTTPException(
            status_code=500,
            detail=(
                "结束后 WebUI 端口还是被占着，可能有残留进程。"
                "去任务管理器结束所有 NapCat 和 QQ 进程后再试。"
            ),
        )

    result = await _do_launch(
        context,
        qq=payload.qq,
        qq_path_override=payload.qqPath,
        directory=directory,
        entry=entry,
    )
    return {**result, "stopped": stopped.get("killed", [])}



@router.get("/guide")
async def guide(context: Ctx) -> dict[str, Any]:
    """把「从零到能聊天」的步骤写清楚，前端直接照着渲染。"""
    settings = context.settings
    reverse_url = f"ws://127.0.0.1:{settings.admin_port}{settings.onebot_reverse_path}"
    return {
        "steps": [
            {
                "title": "装 NapCat",
                "body": "从 NapCatQQ 的 GitHub Releases 下载 Windows 版，解压到任意目录"
                        "（比如 D:\\NapCat）。装好后回到本页点「重新检测」。",
            },
            {
                "title": "启动并扫码登录",
                "body": "点下面的「启动 NapCat」。二维码会直接**在本页显示出来**，用你要挂机器人的"
                        "QQ 小号扫它。二维码大约两分钟过期，过期就再点一次「启动 NapCat」。"
                        "建议用小号——第三方协议端有风控风险。",
            },
            {
                "title": "把反向地址填进 NapCat",
                "body": f"打开 NapCat 的 WebUI（默认 http://127.0.0.1:{WEBUI_PORT}/webui），"
                        f"在「网络配置」里新增一个 **WebSocket 客户端**，URL 填：{reverse_url}，"
                        "然后**确认它是启用状态**再保存。"
                        "如果填了 Token，本页的「反向 WS Token」要填一模一样的值。"
                        "这一步没做完，扫码登录成功了机器人也收不到任何消息。",
            },
            {
                "title": "回来确认连接",
                "body": "NapCat 那边保存后，本页顶部的状态会变成「已连接」。"
                        "然后去「模型与 API」填好角色模型的 Key，就可以在 QQ 上和她说话了。",
            },
        ],
        "reverseUrl": reverse_url,
        "webuiUrl": settings.napcat_webui_url,
        "downloadHint": "搜「NapCatQQ Releases」即可找到官方下载。",
    }


@router.post("/open-webui")
async def open_webui(context: Ctx) -> dict[str, Any]:
    """在本机默认浏览器里打开 NapCat 的 WebUI。

    **一定要带 token。** NapCat 的 WebUI 是带鉴权的，裸开
    `http://127.0.0.1:6099/webui` 只会停在「请输入 token」那一屏，而 token 是
    随机生成的、只在它启动时打进控制台一次——用户根本没地方找。
    我们既然能从日志里读出来，就别让他去手抄。
    """
    target = _webui_target(context)
    url = target["url"]
    if not _port_open(int(target["port"] or WEBUI_PORT)):
        raise HTTPException(status_code=400, detail="NapCat 的 WebUI 还没起来，先启动 NapCat。")
    try:
        if IS_WINDOWS:
            os.startfile(url)  # type: ignore[attr-defined]  # noqa: S606
        elif sys.platform == "darwin":
            subprocess.Popen(["open", url])  # noqa: S603,S607
        else:
            subprocess.Popen(["xdg-open", url])  # noqa: S603,S607
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"打不开浏览器：{exc}") from exc
    return {"ok": True, "url": url, "token": target["token"], "port": target["port"]}


@router.post("/open-folder")
async def open_folder(context: Ctx, payload: PathIn) -> dict[str, Any]:
    """在文件管理器里打开一个目录，方便用户找安装位置。"""
    raw = payload.path.strip().strip('"')
    target = Path(raw) if raw else Path(context.settings.napcat_path or context.settings.data_dir)
    if not target.exists():
        raise HTTPException(status_code=404, detail="目录不存在")

    try:
        if IS_WINDOWS:
            os.startfile(str(target))  # type: ignore[attr-defined]  # noqa: S606
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(target)])  # noqa: S603,S607
        else:
            subprocess.Popen(["xdg-open", str(target)])  # noqa: S603,S607
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"打不开目录：{exc}") from exc
    return {"ok": True, "path": str(target)}


@router.get("/where")
async def where(context: Ctx) -> dict[str, Any]:
    """给前端做目录选择时的默认建议。"""
    del context
    return {
        "home": str(Path.home()),
        "dataDir": str(Path.cwd()),
        "which": shutil.which("napcat") or "",
    }
