"""TTS：让若叶睦用自己的声音说话。

用本地 GPT-SoVITS 的 api_v2（默认 127.0.0.1:9880），参考音频按情绪分目录。
会话语音选择由voice_policy负责；本模块管理服务、合成、音频校验和首尾留白。
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import socket
import time
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from app.companion.modes import autoplay, game_budget, video_voice
from app.core.logging import get_logger
from app.memory.db import Database

log = get_logger("tts")

META_VOICE_MODE = "voice_mode"
META_VOICE_REMAINING = "voice_mode_remaining"
META_LAST_VOICE = "last_voice_at"
VOICE_MODE_TURNS = 3
PERSISTENT_TURNS = 999

STRONG_EMOTIONS = {"happy", "sad", "worried", "surprised", "annoyed", "shy"}


def has_spoken_content(text: str) -> bool:
    """标点、空白和表情符号不能作为 GPT-SoVITS 的台词。"""
    return any(unicodedata.category(char)[0] in {"L", "N"} for char in text)


EMOTION_FOLDER = {
    # 若叶睦默认低沉、扁平；只有明显情绪才换更亮的参考
    "calm": "cold",
    "tired": "cold",
    "annoyed": "cold",
    "happy": "normal",
    "surprised": "normal",
    "sad": "doubt",
    "worried": "doubt",
    "shy": "doubt",
}

ON_PHRASES = (
    "发语音",
    "用语音",
    "语音说",
    "发条语音",
    "发句语音",
    "发几句语音",
    "语音回",
    "说话给我听",
    "听你的声音",
    "听小睦的声音",
)
OFF_PHRASES = (
    "别发语音", "不要语音", "不用语音", "别语音", "不要发语音",
    "发文字", "文字就行", "文字吧", "用文字", "打字就行", "打字吧", "打字",
)


def wants_voice(text: str) -> bool | None:
    """True=开语音；False=关语音；None=本轮没提。"""
    body = str(text or "")
    if any(phrase in body for phrase in OFF_PHRASES):
        return False
    if any(phrase in body for phrase in ON_PHRASES):
        return True
    if re.search(r"(发|来|用).{0,4}(语音|声音)", body):
        return True
    if re.search(r"听.{0,6}(声音|语音)", body):
        return True
    # 常见省略式：「语音」「语音，语音午安，可以嘛」「想听语音」。
    # 只在出现请求/亲近语气时判定，避免把「语音识别坏了」当成点歌。
    if "语音" in body:
        request_marks = ("发", "来", "听", "想", "要", "可以", "能不能", "嘛", "吗", "一下", "一句", "一条")
        if any(mark in body for mark in request_marks):
            return True
        stripped = body.strip("，。！？、 ~")
        if stripped in {"语音", "声音", "语音语音"} or any(
            word in stripped for word in ("语音晚安", "语音午安", "语音早安", "晚安语音", "午安语音", "早安语音")
        ):
            return True
    if "声音" in body and any(mark in body for mark in ("听", "想听", "发", "来")):
        return True
    return None

def voice_mode(db: Database) -> bool:
    """语音模式：按剩余条数计，避免一句「发语音」之后永远只发语音。"""
    raw = db.get_meta(META_VOICE_REMAINING)
    if raw not in (None, ""):
        try:
            return int(raw) > 0
        except ValueError:
            return False
    # 兼容旧版本：voice_mode=1 没有剩余次数时，补 3 条，而不是永久
    if db.get_meta(META_VOICE_MODE) == "1":
        db.set_meta(META_VOICE_REMAINING, str(VOICE_MODE_TURNS))
        db.set_meta(META_VOICE_MODE, "0")
        return True
    return False


def set_voice_mode(db: Database, enabled: bool, *, persistent: bool = False) -> None:
    db.set_meta(META_VOICE_MODE, "0")
    db.set_meta(
        META_VOICE_REMAINING,
        str(PERSISTENT_TURNS if persistent else VOICE_MODE_TURNS) if enabled else "0",
    )


def consume_voice_turn(db: Database) -> None:
    raw = db.get_meta(META_VOICE_REMAINING)
    if raw in (None, ""):
        return
    try:
        remaining = int(raw)
    except ValueError:
        return
    if 0 < remaining < PERSISTENT_TURNS:
        db.set_meta(META_VOICE_REMAINING, str(remaining - 1))


def persistent_request(text: str) -> bool:
    body = str(text or "")
    return any(word in body for word in ("以后", "一直", "每次", "都发", "保持"))


def should_speak(
    db: Database,
    reply: Any,
    *,
    min_signal: int = 3,
    cooldown_minutes: int = 10,
    now: datetime | None = None,
) -> bool:
    if voice_mode(db):
        return True
    emotion = str(getattr(reply, "emotion", "calm") or "calm")
    if emotion not in STRONG_EMOTIONS:
        return False
    if int(getattr(reply, "affection_signal", 0) or 0) < min_signal:
        return False
    moment = now or datetime.now()
    last = db.get_meta(META_LAST_VOICE) or ""
    if last:
        try:
            previous = datetime.fromisoformat(last)
            if moment - previous < timedelta(minutes=cooldown_minutes):
                return False
        except ValueError:
            pass
    db.set_meta(META_LAST_VOICE, moment.isoformat(timespec="seconds"))
    return True


def trim_trailing_silence(data: bytes, *, pad_ms: int = 300, preserve_body: bool = True) -> bytes:
    """兼容旧调用签名；始终保留正文，不再按时长和内部停顿截断。"""
    from app.tts_audio import trim_silent_tail

    return trim_silent_tail(data, pad_ms=pad_ms)


@dataclass
class TTSResult:
    ok: bool
    audio: bytes = b""
    error: str = ""
    playback: tuple[str, str] | None = None


class TTSService:
    def __init__(
        self, db: Database, settings: Any, *, transport: Any | None = None, remote_bridge: Any | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.transport = transport
        self.remote_bridge = remote_bridge
        self.stats = {"ok": 0, "failed": 0}
        self._last_error = ""
        self._server: asyncio.subprocess.Process | None = None
        self._server_lock = asyncio.Lock()
        self._synthesis_lock = asyncio.Lock()
        self._last_used = 0.0
        self._synth_since = 0.0
        self._last_metrics = {}
        self._retry_after = 0.0
        self._resident = None
        self._ready = False
        self._video_player = None
        self._watch_generation = 0
        self._watch_turns = {}
        self._ptt_onset_ms = None
        self._watch_samples = []
        self._timings = []
        self._closed = False
        self._warm_task: asyncio.Task | None = None
        self._log_handle = None

    @property
    def _local_enabled(self) -> bool:
        return bool(getattr(self.settings, "tts_enabled", False)) and not bool(
            game_budget(self.settings)
        )

    @property
    def remote_enabled(self) -> bool:
        return (
            bool(getattr(self.settings, "remote_tts_enabled", False))
            and not bool(game_budget(self.settings))
            and self.remote_bridge is not None
            and self.remote_bridge.worker_online()
        )

    @property
    def enabled(self) -> bool:
        return self.remote_enabled or self._local_enabled

    @property
    def api_url(self) -> str:
        return str(getattr(self.settings, "tts_api_url", "http://127.0.0.1:9880") or "")

    @property
    def server_python(self) -> str:
        return str(getattr(self.settings, "tts_python", "") or "")

    @property
    def server_workdir(self) -> Path:
        return Path(str(getattr(self.settings, "tts_workdir", "") or ""))

    @property
    def server_config(self) -> str:
        return str(getattr(self.settings, "tts_server_config", "") or "GPT_SoVITS/configs/tts_infer.yaml")

    @property
    def server_port(self) -> int:
        return int(getattr(self.settings, "tts_port", 9880) or 9880)

    def port_open(self, timeout: float = 0.4) -> bool:
        return self.remote_enabled or self._local_port_open(timeout)

    def _local_port_open(self, timeout: float = 0.4) -> bool:
        try:
            with socket.create_connection(("127.0.0.1", self.server_port), timeout=timeout):
                return True
        except OSError:
            return False

    async def _wait_port(self, timeout: float = 60.0) -> bool:
        deadline = asyncio.get_event_loop().time() + timeout
        while asyncio.get_event_loop().time() < deadline:
            if self._server is not None and self._server.returncode is not None:
                return False
            try:
                reader, writer = await asyncio.wait_for(
                    asyncio.open_connection("127.0.0.1", self.server_port), timeout=1.0
                )
                writer.close()
                with contextlib.suppress(Exception):
                    await writer.wait_closed()
                return True
            except Exception:  # noqa: BLE001
                await asyncio.sleep(0.5)
        return False

    def _log_tail(self, limit: int = 600) -> str:
        path = Path(str(getattr(self.settings, "data_dir", "data"))) / "logs" / "tts-server.log"
        try:
            return path.read_text(encoding="utf-8", errors="replace")[-limit:]
        except OSError:
            return ""

    async def start_server(self) -> dict[str, Any]:
        if self._closed or bool(game_budget(self.settings)):
            return {"ok": False, "error": "服务正在停止或处于游戏模式"}
        async with self._server_lock:
            self._last_used = time.monotonic()
            try:
                return await self._start_server()
            except asyncio.CancelledError:
                await self._stop_server()
                raise

    async def _start_server(self) -> dict[str, Any]:
        """启动本程序拥有的服务；已存在的外部服务不会被接管。"""
        if self._local_port_open():
            return {"ok": True, "started": False, "message": "服务已在运行", **self.status()}
        if self._server is not None:
            # A failed health probe must never spawn a second model on top of a live one.
            if self._server.returncode is None:
                return {"ok": False, "error": "语音进程仍在运行，等待端口恢复"}
            await self._stop_server()
        python = Path(self.server_python)
        workdir = self.server_workdir
        script = workdir / "api_v2.py"
        if not python.exists():
            return {"ok": False, "error": f"找不到 python：{python}", **self.status()}
        if not script.exists():
            return {"ok": False, "error": f"找不到 api_v2.py：{script}", **self.status()}
        log_path = Path(str(getattr(self.settings, "data_dir", "data"))) / "logs" / "tts-server.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        self._log_handle = log_path.open("ab")
        env = os.environ.copy()
        # api_v2 会 print emoji；输出重定向到文件时 Windows 默认 GBK 会直接崩
        if os.name == "nt":
            env.pop("PYTHONUTF8", None)
        env["PYTHONIOENCODING"] = "utf-8"
        try:
            self._server = await asyncio.create_subprocess_exec(
                str(python),
                "api_v2.py",
                "-a",
                "127.0.0.1",
                "-p",
                str(self.server_port),
                "-c",
                self.server_config,
                cwd=str(workdir),
                env=env,
                stdout=self._log_handle,
                stderr=asyncio.subprocess.STDOUT,
            )
        except Exception as exc:  # noqa: BLE001
            self._last_error = f"{type(exc).__name__}: {exc}"
            with contextlib.suppress(Exception):
                self._log_handle.close()
            self._log_handle = None
            return {"ok": False, "error": self._last_error, **self.status()}
        if await self._wait_port(timeout=90.0):
            return {"ok": True, "started": True, "message": "语音服务已启动", **self.status()}
        tail = self._log_tail()
        failed = self._server is not None and self._server.returncode is not None
        await self._stop_server()
        return {"ok": False, "error": "语音进程已退出" if failed else "服务启动超时", "detail": tail, **self.status()}

    async def stop_server(self) -> dict[str, Any]:
        async with self._synthesis_lock, self._server_lock:
            return await self._stop_server()

    async def _stop_server(self) -> dict[str, Any]:
        proc = self._server
        self._ready = False
        self._server = None
        if proc is not None and proc.returncode is None:
            with contextlib.suppress(Exception):
                proc.terminate()
                await asyncio.wait_for(proc.wait(), timeout=8)
            if proc.returncode is None:
                with contextlib.suppress(Exception):
                    proc.kill()
                    await proc.wait()
        if self._log_handle is not None:
            with contextlib.suppress(Exception):
                self._log_handle.close()
            self._log_handle = None
        return {"ok": True, "message": "语音服务已停止", **self.status()}

    async def release_idle(self, *, force: bool = False) -> bool:
        if self._server is None or self._synthesis_lock.locked() or self._server_lock.locked():
            return False
        minutes = max(0, int(getattr(self.settings, "tts_idle_minutes", 5)))
        expired = minutes > 0 and time.monotonic() - self._last_used >= minutes * 60
        if not force and self.enabled and (not expired or self.resident):
            return False
        await self.stop_server()
        return True

    async def shutdown(self) -> None:
        self._closed = True
        self.interrupt_video()
        await self.cancel_warmup()
        await self.stop_server()

    async def cancel_warmup(self) -> None:
        if self._warm_task is not None and not self._warm_task.done():
            self._warm_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._warm_task

    def warm_in_background(self) -> None:
        if self._closed or not self._local_enabled or (
            not self.resident and not getattr(self.settings, "tts_on_demand", False)
        ):
            return
        if self._warm_task is None or self._warm_task.done():
            self._warm_task = asyncio.create_task(self._warm_safely(), name='tts-warmup')

    async def _warm_safely(self) -> None:
        try:
            result = await self.start_server()
            self._ready = bool(result.get("ok"))
            if self._ready:
                self._retry_after = 0.0
            else:
                self._retry_after = time.monotonic() + 30
                self._last_error = str(result.get('error', '语音预热失败'))[:600]
        except Exception as exc:
            self._last_error = f'{type(exc).__name__}: {exc}'[:600]

    @property
    def ref_dir(self) -> Path:
        value = getattr(self.settings, "tts_ref_dir", "")
        return Path(value).expanduser().resolve() if value else Path(getattr(self.settings, "data_dir", "data")).resolve() / "voice"

    def ref_audio(self, emotion: str) -> Path | None:
        import json

        try:
            profile = json.loads((self.ref_dir / "voice_profile.json").read_text(encoding="utf-8"))
            relative = profile.get("emotions", {}).get(str(emotion)) or profile.get("default")
            if relative:
                candidate = (self.ref_dir / relative).resolve()
                if candidate.is_relative_to(self.ref_dir.resolve()) and candidate.is_file() and self.ref_prompt_text(candidate):
                    return candidate
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        folder = EMOTION_FOLDER.get(str(emotion), "normal")
        root = self.ref_dir / folder
        candidates = sorted(root.glob("*.wav")) if root.exists() else []
        if not candidates:
            fallback = self.ref_dir / "normal"
            candidates = sorted(fallback.glob("*.wav")) or sorted(self.ref_dir.glob("*.wav"))
        # 优先选有参考台词的；prompt-free 容易带口音
        for candidate in candidates:
            if self.ref_prompt_text(candidate):
                return candidate
        return candidates[0] if candidates else None

    def inference_options(self) -> dict[str, Any]:
        import json

        try:
            profile = json.loads((self.ref_dir / "voice_profile.json").read_text(encoding="utf-8"))
            options = profile.get("inference", {})
            if not isinstance(options, dict):
                return {}
            allowed = ("text_lang", "text_split_method", "parallel_infer", "use_cuda_graph",
                       "sample_steps", "cfg_rate", "repetition_penalty")
            return {key: options[key] for key in allowed if key in options}
        except (OSError, ValueError, TypeError, AttributeError):
            return {}

    def ref_metadata(self, ref: Path) -> dict[str, Any]:
        import json

        try:
            value = json.loads(ref.with_suffix(".json").read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError):
            return {}

    def ref_prompt_language(self, ref: Path) -> str:
        language = str(self.ref_metadata(ref).get("language") or "zh")
        return language if language in {"zh", "ja", "en", "ko", "yue"} else "zh"

    def ref_prompt_text(self, ref: Path) -> str:
        """参考音频对应的台词；有它音色/口音会稳很多，没有就退回 prompt-free。"""
        import json

        metadata = self.ref_metadata(ref)
        if isinstance(metadata.get("text"), str) and metadata["text"].strip():
            return metadata["text"].strip()

        candidates = [
            Path(str(getattr(self.settings, "data_dir", "data"))) / "tts_ref_prompts.json",
            Path(__file__).with_name("tts_ref_prompts.json"),
        ]
        for path in candidates:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(data, dict):
                text = data.get(ref.name) or data.get(ref.stem) or ""
                if text:
                    return str(text)
        return ""

    @property
    def resident(self):
        return video_voice(self.settings) and self._resident is not False

    async def maintain_video(self, active):
        """Retry failed starts with backoff. Never take ownership of an external service."""
        leaving = self._resident and not active
        self._resident = active
        if leaving:
            self.interrupt_video()
            await self.cancel_warmup()
            await self.release_idle(force=True)
        if self._closed or not self.resident or not self._local_enabled or self.transport is not None:
            return
        if self._server_lock.locked() or self._synthesis_lock.locked():
            return
        if self._warm_task and not self._warm_task.done():
            return
        self._ready = await asyncio.to_thread(self._local_port_open, 0.25)
        if self._ready:
            self._retry_after = 0.0
        elif time.monotonic() >= self._retry_after and self.resident:
            self._retry_after = time.monotonic() + 30
            self.warm_in_background()

    def watch_status(self):
        elapsed = round((time.monotonic() - self._synth_since) * 1000) if self._synth_since else 0
        return {"ready": self._ready, "warming": bool(self._warm_task and not self._warm_task.done()),
                "playing": bool(self._video_player and self._video_player.active),
                "pttOnsetMs": self._ptt_onset_ms,
                "onsetSamples": list(self._watch_samples),
                "timings": list(self._timings),
                "playback": self._video_player.status() if self._video_player else {},
                "retrying": bool(not self._ready and self._retry_after and self.resident),
                "elapsedMs": elapsed, "last": dict(self._last_metrics),
                "playError": self._video_player.error if self._video_player else ""}

    @property
    def watch_generation(self):
        return self._watch_generation

    def interrupt_video(self):
        self._watch_generation += 1
        if self._video_player:
            self._video_player.stop()

    def remember_watch_input(self, key, released_at=None):
        # Monotonic clocks stay on the capturing PC. No transcript or audio goes into diagnostics.
        if len(self._watch_turns) >= 32:
            self._watch_turns.pop(next(iter(self._watch_turns)))
        self._watch_turns[key] = (self.watch_generation, released_at, time.monotonic())

    def watch_turn(self, key, continuation):
        if key not in self._watch_turns:
            if continuation:
                return -1, None
            self.remember_watch_input(key)
        generation, released, at = self._watch_turns[key]
        if continuation:
            self._watch_turns.pop(key, None)
        if time.monotonic() - at > 180:
            return -1, None
        return generation, None if continuation else released

    def play_video(self, audio, released_at=None):
        if self._closed or not self.resident or not autoplay(self.settings):
            return
        from app.companion.watch_audio import VideoPlayer
        if not self._video_player:
            self._video_player = VideoPlayer()
        def onset(first):
            if released_at is not None and first >= released_at:
                self._ptt_onset_ms = round((first - released_at) * 1000)
                self._watch_samples = [*self._watch_samples[-19:], self._ptt_onset_ms]

        self._video_player.enqueue(audio, onset if released_at is not None else None)

    def confirm_watch(self, result):
        if result.playback:
            self.remote_bridge.confirm_watch_voice(*result.playback)
        elif not self.remote_bridge:
            self.play_video(result.audio)

    async def synthesize(self, text: str, *, emotion: str = "calm", watch_key="", continuation=False, warm_only=False) -> TTSResult:
        queued = time.monotonic()
        async with self._synthesis_lock:
            self._last_used = self._synth_since = time.monotonic()
            self._last_metrics = {"lockMs": round((self._synth_since - queued) * 1000)}
            try:
                result = await self._synthesize(text, emotion=emotion, watch_key=watch_key, continuation=continuation,
                                                warm_only=warm_only)
                self._last_metrics["coldText"] = result.error == "cold_text"
                self._last_metrics["ok"] = result.ok
                return result
            finally:
                self._last_used = time.monotonic()
                self._last_metrics["elapsedMs"] = round((self._last_used - self._synth_since) * 1000)
                self._timings = [*self._timings[-19:], {**self._last_metrics, "at": int(time.time()),
                                 "video": bool(watch_key or self.resident)}]
                self._synth_since = 0.0

    async def _synthesize(self, text: str, *, emotion: str, watch_key: str, continuation: bool, warm_only=False) -> TTSResult:
        remote_enabled = self.remote_enabled
        if self._closed or not (remote_enabled or self._local_enabled):
            return TTSResult(ok=False, error="TTS 未启用")
        from app.tts_audio import prepare_audio, quality_error, read_wav, spoken_text

        cleaned = spoken_text(text)
        if len(cleaned) > 200:
            return TTSResult(ok=False, error="台词过长，保留完整文字，不截断语音正文")
        if not has_spoken_content(cleaned):
            return TTSResult(ok=False, error="没有要说的内容")
        if remote_enabled:
            try:
                metrics = {}
                extra = {}
                if hasattr(self.remote_bridge, "confirm_watch_voice"):
                    extra = {"metrics": metrics, "play": bool(watch_key and autoplay(self.settings)),
                             "watch_key": watch_key, "continuation": continuation}
                if warm_only:
                    extra["warm_only"] = True
                ok, audio, error = await asyncio.to_thread(
                    self.remote_bridge.request_remote_tts, cleaned, emotion,
                    float(getattr(self.settings, "remote_tts_timeout_seconds", 90)), **extra,
                )
                playback = metrics.pop("playback", None)
                self._last_metrics.update(metrics)
                if error == "cold_text":
                    return TTSResult(ok=False, error=error)
                if ok:
                    read_wav(audio)
                    self._last_error = ""
                    self.stats["ok"] += 1
                    return TTSResult(ok=True, audio=audio, playback=playback)
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
            self._last_error = error or "remote_tts_failed"
            self.stats["failed"] += 1
            return TTSResult(ok=False, error=self._last_error)
        if warm_only and self.transport is None and not await asyncio.to_thread(self._local_port_open, 0.15):
            return TTSResult(ok=False, error="cold_text")
        ref = self.ref_audio(emotion)
        if ref is None:
            self.stats["failed"] += 1
            self._last_error = f"参考音频不存在: {self.ref_dir}"
            return TTSResult(ok=False, error=self._last_error)
        if (self.resident or getattr(self.settings, "tts_on_demand", False)) and self.transport is None and not self._local_port_open():
            if warm_only:
                return TTSResult(ok=False, error="cold_text")
            warming = time.monotonic()
            started = await self.start_server()
            self._last_metrics["startupMs"] = round((time.monotonic() - warming) * 1000)
            self._ready = bool(started.get("ok"))
            if not self._ready:
                return TTSResult(ok=False, error=str(started.get("error") or "语音服务启动失败"))
        payload = {
            "text": cleaned,
            "text_lang": "zh",
            "ref_audio_path": str(ref),
            "prompt_lang": self.ref_prompt_language(ref),
            "prompt_text": self.ref_prompt_text(ref),
            "text_split_method": "cut5",
            "batch_size": 1,
            "media_type": "wav",
            "streaming_mode": False,
            "top_k": int(getattr(self.settings, "tts_top_k", 15) or 15),
            "top_p": float(getattr(self.settings, "tts_top_p", 0.6) or 0.6),
            "temperature": float(getattr(self.settings, "tts_temperature", 0.6) or 0.6),
            "speed_factor": float(getattr(self.settings, "tts_speed", 1.05) or 1.05),
            "seed": 42,
            "repetition_penalty": 1.35,
        }
        payload.update(self.inference_options())
        timeout = float(getattr(self.settings, "tts_timeout_seconds", 60) or 60)
        try:
            inference = time.monotonic()
            async with httpx.AsyncClient(trust_env=False, timeout=timeout, transport=self.transport) as client:
                for attempt in range(2):
                    request_payload = dict(payload)
                    if attempt:
                        request_payload.update(seed=43, temperature=min(float(payload['temperature']), .5))
                    response = await client.post(f"{self.api_url.rstrip('/')}/tts", json=request_payload)
                    response.raise_for_status()
                    audio = response.content
                    try:
                        parsed = read_wav(audio)
                        issue = quality_error(parsed, cleaned)
                        if issue:
                            raise ValueError(issue)
                        self._last_metrics["inferenceMs"] = round((time.monotonic() - inference) * 1000)
                        self._last_metrics["attempts"] = attempt + 1
                        audio = prepare_audio(audio, padding_seconds=float(getattr(self.settings, 'tts_padding_seconds', .75)))
                        break
                    except ValueError as exc:
                        log.warning('TTS音频校验异常 attempt=%s chars=%s: %s', attempt+1, len(cleaned), exc)
                        if attempt:
                            raise
        except Exception as exc:  # noqa: BLE001 - 音频不完整/异常时保留文字，不硬剪正文
            self.stats["failed"] += 1
            self._last_error = f"{type(exc).__name__}: {exc}"
            if isinstance(exc, httpx.HTTPStatusError):
                detail = " ".join(exc.response.text.split())[:600]
                self._last_error = f"HTTP {exc.response.status_code}: {detail}"
            log.info("TTS 合成失败，退回文字: %s", self._last_error)
            return TTSResult(ok=False, error=self._last_error)
        self._last_error = ""
        self.stats["ok"] += 1
        return TTSResult(ok=True, audio=audio)

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "remoteBridgeEnabled": bool(getattr(self.settings, "remote_tts_enabled", False)),
            "remoteWorkerOnline": bool(self.remote_bridge and self.remote_bridge.worker_online()),
            "voiceMode": voice_mode(self.db),
            "apiUrl": self.api_url,
            "refDir": str(self.ref_dir),
            "serverRunning": self._server is not None and self._server.returncode is None,
            "serviceOwner": "bot" if self._server is not None else "external_or_stopped",
            "pid": getattr(self._server, "pid", None),
            "busy": self._synthesis_lock.locked() or self._server_lock.locked(),
            "idleSeconds": round(time.monotonic() - self._last_used, 1) if self._last_used else None,
            "portOpen": self.port_open(),
            "onDemand": bool(getattr(self.settings, "tts_on_demand", False)),
            "port": self.server_port,
            "serverPython": self.server_python,
            "stats": dict(self.stats),
            "lastError": self._last_error,
        }
