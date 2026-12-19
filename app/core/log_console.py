"""用户主动打开的只读日志窗口，独立于聊天服务生命周期。"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

_process: subprocess.Popen | None = None


def open_console(data_dir: Path) -> dict:
    global _process
    if os.name != "nt":
        raise OSError("PowerShell 日志窗口只支持 Windows")
    if _process is not None and _process.poll() is None:
        return {"ok": True, "reused": True}
    root = Path(__file__).resolve().parents[2]
    log = data_dir / "logs/mutsumi.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    executable = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    _process = subprocess.Popen(
        [str(executable), "-NoLogo", "-NoProfile", "-NoExit", "-ExecutionPolicy", "Bypass", "-File",
         str(root / "scripts/view-logs.ps1"), "-LogPath", str(log.resolve()),
         "-PythonExe", str(Path(sys.executable).with_name("python.exe"))],
        cwd=root, creationflags=subprocess.CREATE_NEW_CONSOLE,
    )
    return {"ok": True, "reused": False}
