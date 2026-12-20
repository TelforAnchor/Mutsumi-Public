"""QQ 语音：取 wav → 调便携 runtime 的 faster-whisper 转写。

bot 自己的 venv 不装 torch（太大），所以 ASR 用桌宠语音包的 runtime 子进程。
常驻 worker 只加载一次模型；失败/超时会杀掉重开。
转写结果只当文字用；音频本身不长期保存。
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import time
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.companion.modes import activity, cloud_only, game_budget
from app.core.logging import get_logger
from app.core.processes import reap_process

log = get_logger("asr")

WORKER = Path(__file__).resolve().parent.parent / "scripts" / "asr_worker.py"


@dataclass
class ASRResult:
    text: str = ""
    language: str = ""
    duration: float = 0.0
    error: str = ""
    audio_path: str = ""

    @property
    def ok(self) -> bool:
        return bool(self.text) and not self.error


class ASRService:
    def __init__(self, settings: Any, data_dir: Path | None = None, *, usage=None) -> None:
        self.settings = settings
        self.usage = usage
        self.data_dir = Path(data_dir or getattr(settings, "data_dir", Path("data")))
        self._last_error = ""
        self._proc: asyncio.subprocess.Process | None = None
        self._lock = asyncio.Lock()
        self._last_used = 0.0
        self._closed = False

    # ------------------------------------------------------------------ 配置
    @property
    def enabled(self) -> bool:
        return bool(getattr(self.settings, "asr_enabled", False)) and not (
            game_budget(self.settings) or cloud_only(self.settings)
        )

    @property
    def python(self) -> str:
        return str(getattr(self.settings, "asr_python", "") or "")

    @property
    def model_dir(self) -> Path:
        value = getattr(self.settings, "asr_model_dir", "")
        return Path(value) if value else Path(getattr(self.settings, "data_dir", "data")) / "Models" / "faster-whisper-large-v3"

    @property
    def timeout(self) -> float:
        return float(getattr(self.settings, "asr_timeout_seconds", 180) or 180)

    def available(self) -> bool:
        return (
            self.enabled
            and Path(self.python).exists()
            and self.model_dir.exists()
            and WORKER.exists()
        )

    def _payload(self, audio: Path) -> dict[str, Any]:
        return {
            "model": str(self.model_dir),
            "audio": str(audio),
            "language": str(getattr(self.settings, "asr_language", "zh") or "zh"),
            "device": str(getattr(self.settings, "asr_device", "cuda") or "cuda"),
            "compute_type": str(getattr(self.settings, "asr_compute_type", "float16") or "float16"),
        }

    # ------------------------------------------------------------------ worker
    async def _start(self) -> None:
        # The bundled Windows interpreter loads legacy-encoded .pth files.
        env = os.environ.copy()
        if os.name == "nt":
            env.pop("PYTHONUTF8", None)
        env["PYTHONIOENCODING"] = "utf-8"
        self._proc = await asyncio.create_subprocess_exec(
            self.python,
            str(WORKER),
            "--serve",
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=8 * 1024 * 1024,
        )
        payload = self._payload(Path(""))
        payload["warmup"] = True
        ready = await self._exchange(payload, timeout=max(180.0, self.timeout))
        if not ready.get("ready"):
            raise RuntimeError(ready.get("error") or "ASR worker 预热失败")

    async def _stop(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        await reap_process(proc)

    async def _exchange(self, payload: dict[str, Any], *, timeout: float) -> dict[str, Any]:
        proc = self._proc
        if proc is None or proc.returncode is not None or proc.stdin is None or proc.stdout is None:
            raise RuntimeError("ASR worker 未运行")
        proc.stdin.write((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
        await proc.stdin.drain()
        line = await asyncio.wait_for(proc.stdout.readline(), timeout=timeout)
        if not line:
            raise RuntimeError("ASR worker 无响应")
        return json.loads(line.decode("utf-8", errors="replace").strip())

    async def preload(self) -> bool:
        """启动时预热模型，避免第一条语音等一分钟。"""
        if self._closed or not self.available():
            return False
        async with self._lock:
            try:
                if self._proc is None or self._proc.returncode is not None:
                    await self._start()
                self._last_used = time.monotonic()
                return True
            except asyncio.CancelledError:
                await self._stop()
                raise
            except Exception as exc:  # noqa: BLE001
                self._last_error = f"{type(exc).__name__}: {exc}"
                await self._stop()
                log.info("ASR 预热失败: %s", self._last_error)
                return False

    async def transcribe(self, audio: Path) -> ASRResult:
        if self._closed or not self.available():
            self._last_error = "ASR 未就绪（检查 asr_enabled / asr_python / asr_model_dir）"
            return ASRResult(error=self._last_error)
        payload = self._payload(audio)
        async with self._lock:
            self._last_used = time.monotonic()
            for attempt in range(2):
                try:
                    if self._proc is None or self._proc.returncode is not None:
                        await self._start()
                    data = await self._exchange(payload, timeout=self.timeout)
                    result = ASRResult(
                        text=str(data.get("text") or "").strip(),
                        language=str(data.get("language") or ""),
                        duration=float(data.get("duration") or 0),
                        error=str(data.get("error") or ""),
                        audio_path=str(audio),
                    )
                    if result.error:
                        self._last_error = result.error
                    self._last_used = time.monotonic()
                    return result
                except asyncio.CancelledError:
                    await self._stop()
                    raise
                except TimeoutError:
                    self._last_error = "ASR 超时"
                    await self._stop()
                except Exception as exc:  # noqa: BLE001
                    self._last_error = f"{type(exc).__name__}: {exc}"
                    await self._stop()
                    log.info("ASR 第 %d 次失败: %s", attempt + 1, self._last_error)
        return ASRResult(error=self._last_error)

    @staticmethod
    def _record_wav(payload: dict) -> bytes:
        # Only use the OneBot adapter's decoded record. Never send the message's
        # own path/URL, or fall back to uploading arbitrary get_file content.
        limit = 16 * 1024 * 1024
        encoded = payload.get("base64")
        if encoded:
            if not isinstance(encoded, str) or len(encoded) > 4 * ((limit + 2) // 3):
                raise ValueError("录音过大")
            raw = base64.b64decode(encoded, validate=True)
        else:
            path = Path(payload.get("file") or "")
            if not path.is_file() or path.stat().st_size > limit:
                raise ValueError("未取得录音")
            with path.open("rb") as src:
                raw = src.read(limit + 1)
        if len(raw) > limit:
            raise ValueError("录音过大")
        # Strip any unrelated chunks and trailing data before sending.
        with wave.open(io.BytesIO(raw)) as src:
            frames = src.getnframes()
            if not 0 < frames <= 300 * src.getframerate() or src.getnchannels() > 2:
                raise ValueError("录音时长或声道无效")
            out = io.BytesIO()
            with wave.open(out, "wb") as dst:
                dst.setparams(src.getparams())
                dst.writeframes(src.readframes(frames))
            return out.getvalue()

    async def _cloud_record(self, client, data):
        from app.companion.voice_input import cloud_text
        file_id = str(data.get("file") or data.get("file_id") or "").strip()
        if not file_id or not self.settings.companion_voice_enabled:
            return ASRResult(error="语音输入已关闭或缺少录音编号")
        try:
            payload = await client.call(
                "get_record", {"file": file_id, "file_id": file_id, "out_format": "wav"},
                timeout=20.0, retries=0,
            )
            audio = await asyncio.to_thread(self._record_wav, payload or {})
            if not cloud_only(self.settings) or not self.settings.companion_voice_enabled:
                return ASRResult(error="语音设置已变更")
            text = await asyncio.wait_for(cloud_text(self.settings, self.usage, audio), timeout=85)
            self._last_error = "" if text else "未识别出可靠的语音内容"
            return ASRResult(text=text, error=self._last_error)
        except Exception as exc:
            self._last_error = f"QQ 语音获取或云端转写失败 · {type(exc).__name__}"
            log.warning("%s", self._last_error)
            return ASRResult(error=self._last_error)

    async def transcribe_voice(self, client: Any, data: dict[str, Any]) -> ASRResult:
        """data 是 OneBot voice segment 的 data。"""
        if cloud_only(self.settings):
            return await self._cloud_record(client, data)
        if not self.available():
            return ASRResult(error="ASR 未就绪")
        file_id = str(data.get("file") or data.get("file_id") or data.get("url") or "").strip()
        if not file_id:
            return ASRResult(error="语音段没有文件标识")
        try:
            payload = await client.call(
                "get_record",
                {"file": file_id, "file_id": file_id, "out_format": "wav"},
                timeout=20.0,
                retries=0,
            )
        except Exception as exc:  # noqa: BLE001
            self._last_error = f"get_record 失败: {exc}"
            log.info("get_record 失败，尝试 get_file: %s", exc)
            try:
                fallback = await client.call(
                    "get_file", {"file_id": file_id, "file": file_id}, timeout=20.0, retries=0
                )
                local = Path(str((fallback or {}).get("file") or ""))
                if local.exists():
                    return await self.transcribe(local)
                remote = str((fallback or {}).get("url") or "")
                if remote:
                    import httpx

                    target = self.data_dir / "asr" / "voice.wav"
                    target.parent.mkdir(parents=True, exist_ok=True)
                    async with httpx.AsyncClient(trust_env=False, timeout=30.0, follow_redirects=True) as http:
                        target.write_bytes((await http.get(remote)).content)
                    return await self.transcribe(target)
            except Exception:  # noqa: BLE001
                log.debug("get_file 兜底也失败", exc_info=True)
            return ASRResult(error=self._last_error)
        remote = str((payload or {}).get("file") or "")
        if remote and Path(remote).exists():
            return await self.transcribe(Path(remote))
        encoded = str((payload or {}).get("base64") or "")
        if encoded:
            self.data_dir.joinpath("asr").mkdir(parents=True, exist_ok=True)
            path = self.data_dir / "asr" / "voice.wav"
            path.write_bytes(base64.b64decode(encoded))
            return await self.transcribe(path)
        return ASRResult(error="get_record 没有返回可用文件")

    async def release_idle(self, *, force: bool = False) -> bool:
        if self._lock.locked() or self._proc is None:
            return False
        minutes = max(0, int(getattr(self.settings, "asr_idle_minutes", 5)))
        expired = minutes > 0 and time.monotonic() - self._last_used >= minutes * 60
        if not force and self.enabled and (not expired or activity(self.settings) == "video"):
            return False
        async with self._lock:
            await self._stop()
        return True

    async def shutdown(self) -> None:
        self._closed = True
        async with self._lock:
            await self._stop()

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "available": self.available(),
            "worker": self._proc is not None and self._proc.returncode is None,
            "pid": getattr(self._proc, "pid", None),
            "busy": self._lock.locked(),
            "idleSeconds": round(time.monotonic() - self._last_used, 1) if self._last_used else None,
            "python": self.python,
            "modelDir": str(self.model_dir),
            "lastError": self._last_error,
        }
