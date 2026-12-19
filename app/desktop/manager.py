"""拥有单个桌宠子进程。stdio 仅传桌宠命令，不传聊天、密钥或屏幕内容。"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import threading
from pathlib import Path
from typing import Any

from app.desktop.catalog import PROJECT_ROOT, catalog, load, model_root, normalize, save


class DesktopPet:
    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir)
        self.config = load(self.data_dir)
        self.process: subprocess.Popen | None = None
        self.error = ""
        self.runtime: dict[str, Any] = {}
        self._lock = threading.RLock()
        self._reader: threading.Thread | None = None
        self._log = None
        self.game_mode = False

    @property
    def python(self) -> Path:
        return PROJECT_ROOT / ".venv-desktop" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")

    def models(self):
        return catalog(model_root(self.config, self.data_dir))

    def status(self) -> dict[str, Any]:
        with self._lock:
            running = self.process is not None and self.process.poll() is None
            return {"config": dict(self.config), "running": running, "available": self.python.is_file(),
                    "error": self.error, "runtime": dict(self.runtime), "gameMode": self.game_mode,
                    "models": self.models()}

    def start(self) -> None:
        with self._lock:
            if self.process is not None and self.process.poll() is None:
                self.command("show")
                return
            if not self.python.is_file():
                self.error = "桌宠依赖尚未安装，请运行 scripts/setup-desktop.ps1"
                return
            ready = [item for item in self.models() if not item["missing"]]
            if not ready:
                self.error = "请先在后台配置含有完整 .model3.json 素材的目录"
                return
            if self.config["model"] not in {item["id"] for item in ready}:
                self.config["model"] = ready[0]["id"]
            self.config["visible"] = True
            save(self.data_dir, self.config)
            logs = self.data_dir / "logs"
            logs.mkdir(parents=True, exist_ok=True)
            if self._log is not None:
                self._log.close()
            self._log = (logs / "desktop-pet.log").open("a", encoding="utf-8")
            try:
                self.process = subprocess.Popen(
                    [str(self.python), "-m", "app.desktop.window", "--data-dir", str(self.data_dir.resolve())],
                    cwd=PROJECT_ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self._log,
                    text=True, encoding="utf-8", errors="replace", bufsize=1,
                    env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"},
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                )
                self.error = ""
                self.runtime = {"ready": False}
                self._reader = threading.Thread(target=self._read, args=(self.process,), daemon=True, name="desktop-status")
                self._reader.start()
                if self.game_mode:
                    self.command("budget", game=True)
            except OSError as exc:
                self.error = str(exc)

    def _read(self, process: subprocess.Popen) -> None:
        assert process.stdout is not None
        try:
            for line in process.stdout:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue  # SDK 版本消息不是控制消息。
                with self._lock:
                    if event.get("event") == "settings":
                        self.config = normalize(event.get("values", {}), self.config)
                        save(self.data_dir, self.config)
                    elif event.get("event") == "error":
                        self.error = str(event.get("message", ""))
                    elif event.get("event") == "status":
                        self.runtime.update(event.get("values", {}))
        except (OSError, ValueError) as exc:
            self.error = str(exc)
        finally:
            process.stdout.close()
            code = process.wait()
            with self._lock:
                if self.process is process:
                    self.runtime["ready"] = False
                    if code and not self.error:
                        self.error = f"桌宠进程退出（{code}），详见 logs/desktop-pet.log"

    def command(self, action: str, **values: Any) -> bool:
        with self._lock:
            process = self.process
            if process is None or process.poll() is not None or process.stdin is None:
                return False
            try:
                process.stdin.write(json.dumps({"action": action, **values}, ensure_ascii=False) + "\n")
                process.stdin.flush()
                return True
            except (OSError, ValueError):
                return False

    def update(self, patch: dict[str, Any]) -> None:
        with self._lock:
            self.config = normalize(patch, self.config)
            save(self.data_dir, self.config)
            self.command("configure", values=self.config)

    def set_game_mode(self, enabled: bool) -> None:
        if self.game_mode != enabled:
            self.game_mode = enabled
            self.command("budget", game=enabled)

    async def stop(self) -> None:
        process = self.process
        if process is None:
            return
        self.command("quit")
        if process.stdin is not None:
            process.stdin.close()
        try:
            await asyncio.to_thread(process.wait, timeout=8)
        except subprocess.TimeoutExpired:
            process.terminate()  # 只处理本管理器创建的进程。
            await asyncio.to_thread(process.wait, timeout=5)
        if self._reader is not None:
            await asyncio.to_thread(self._reader.join, 2)
        if self._log is not None:
            self._log.close()
            self._log = None


def manager(context: Any) -> DesktopPet:
    if context.desktop is None:
        context.desktop = DesktopPet(context.settings.data_dir)
    return context.desktop
