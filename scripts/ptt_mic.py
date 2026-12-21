"""Local push-to-talk. Only an explicit key edge or local button may start input."""
from __future__ import annotations

import asyncio
import base64
import ctypes
import os
import re
import threading
import time
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict

from scripts.desktop_capture import desktop_unlocked

KEYS = {"F8": 0x77, "F9": 0x78, "RightAlt": 0xA5, "ScrollLock": 0x91}
LIMIT = 60


class PttConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool = False
    hotkey: Literal["F8", "F9", "RightAlt", "ScrollLock"] = "F8"
    mode: Literal["hold", "toggle"] = "hold"
    auto_send: bool = True


def key_down(key):
    return os.name == "nt" and bool(ctypes.windll.user32.GetAsyncKeyState(KEYS[key]) & 0x8000)


def default_mic(pa):
    device = pa.get_default_input_device_info()
    if (device.get("isLoopbackDevice") is not False or device.get("maxInputChannels", 0) < 1
            or re.search(r"loopback|stereo mix|what u hear|立体声混音|回环", device.get("name", ""), re.I)):
        raise ValueError("请把麦克风设为默认输入设备")
    return device


def pcm16(raw, rate, channels):
    import numpy as np

    samples = np.frombuffer(raw, dtype="<i2").reshape(-1, channels).mean(axis=1)
    if len(samples) < rate / 4:
        return b""
    samples = samples[:rate * LIMIT]
    if rate != 16000:
        # Low-pass before decimation to avoid folding high frequencies into speech.
        if rate > 16000:
            t = np.arange(-32, 33)
            kernel = np.sinc(t * 15000 / rate) * np.hamming(len(t))
            samples = np.convolve(samples, kernel / kernel.sum(), mode="same")
        samples = np.interp(np.arange(len(samples) * 16000 // rate) * rate / 16000,
                            np.arange(len(samples)), samples)
    if np.sqrt(np.mean(samples ** 2)) < 100:
        return b""
    return samples.round().clip(-32768, 32767).astype("<i2").tobytes()


class Microphone:
    def available(self):
        if os.name != "nt":
            return False
        try:
            import pyaudiowpatch as audio
            with audio.PyAudio() as pa:
                return bool(default_mic(pa))
        except Exception:
            return False

    def start(self, allowed):
        self.stop_event = threading.Event()
        self.future = asyncio.get_running_loop().run_in_executor(
            None, self._record, self.stop_event, allowed, time.monotonic() + LIMIT
        )

    def _record(self, stop, allowed, deadline):
        import pyaudiowpatch as audio

        if stop.is_set() or not allowed():
            return b"", 16000, 1
        with audio.PyAudio() as pa:
            device = default_mic(pa)
            rate, channels = int(device["defaultSampleRate"]), min(2, int(device["maxInputChannels"]))
            block = rate // 50
            if stop.is_set() or time.monotonic() >= deadline or not allowed():
                return b"", rate, channels
            stream = pa.open(format=audio.paInt16, channels=channels, rate=rate, input=True,
                             input_device_index=int(device["index"]), frames_per_buffer=block)
            chunks = []
            try:
                while not stop.is_set() and time.monotonic() < deadline and len(chunks) * block < rate * LIMIT:
                    if not allowed():
                        return b"", rate, channels
                    chunks.append(stream.read(block, exception_on_overflow=False))
            finally:
                stream.close()
            return b"".join(chunks), rate, channels

    def stop(self):
        self.stop_event.set()
        return self.future


class PttController:
    """All state transitions run on the gateway loop. Only blocking device I/O runs off-loop."""

    def __init__(self, path, *, transcriber, submitter, key_poller=key_down, recorder=None,
                 unlocked=desktop_unlocked, clock=time.monotonic, before_record=None, on_input=None):
        self.path = Path(path)
        try:
            self.config = PttConfig.model_validate_json(self.path.read_text("utf-8"))
        except (ValueError, OSError):
            self.config = PttConfig()
        self.transcriber, self.submitter = transcriber, submitter
        self.key_poller, self.recorder = key_poller, recorder or Microphone()
        self.unlocked, self.clock = unlocked, clock
        self.before_record = before_record
        self.on_input = on_input
        self.state = "idle"
        self.last_error = self.transcript = self.source = ""
        self.last_at = None
        self.last_ms = 0
        self.mic_available = False
        self._down = None  # Require a fresh edge after startup, unlock or a key change.
        self._manual = self._closed = False
        self._started = self._revision = 0
        self._task = None
        self._closing_stream = False

    def status(self):
        return {**self.config.model_dump(), "state": self.state, "lastError": self.last_error,
                "micAvailable": self.config.enabled and self.mic_available, "lastTranscript": self.transcript,
                "lastAt": self.last_at, "lastMs": self.last_ms, "lastSource": self.source}

    def configure(self, values):
        config = PttConfig.model_validate({**self.config.model_dump(), **values})
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(config.model_dump_json(), "utf-8")
        temp.replace(self.path)
        if self.config != config:
            self._revision += 1
            self.config = config
            self._discard()
            self._down = self.key_poller(config.hotkey) if self._allowed() else None
            if not config.enabled:
                self.mic_available = False
                self.transcript = self.source = self.last_error = ""
                self.last_at = None
        return self.status()

    def _allowed(self):
        return not self._closed and self.config.enabled and self.unlocked()

    def _begin(self, manual=False):
        if self.state == "transcribing" or not self._allowed():
            return
        self.last_error = ""
        self._started, self._manual = self.clock(), manual
        try:
            revision = self._revision
            if self.before_record:
                self.before_record()
            self.recorder.start(lambda: revision == self._revision and self._allowed())
            self.state = "recording"
        except Exception:
            self.state, self.last_error = "error", "默认麦克风不可用"

    def _discard(self):
        if self.state == "recording":
            self._end(discard=True)
        elif self.state == "error":
            self.state = "idle"

    def _end(self, discard=False):
        released_at = self.clock()
        elapsed = released_at - self._started
        self.state = "transcribing"
        try:
            pending = self.recorder.stop()
            self._closing_stream = True
            self._task = asyncio.create_task(self._finish(pending, self._revision, discard or elapsed < 0.25, released_at))
        except Exception:
            self.state, self.last_error = "error", "麦克风关闭失败"

    async def _finish(self, pending, revision, discard, released_at=None):
        def current():
            return revision == self._revision and self._allowed()

        import httpx
        stage = "录音"
        started = self.clock()
        try:
            raw, rate, channels = await pending
            self._closing_stream = False
            if discard or not current():
                return
            self.mic_available = True
            pcm = await asyncio.to_thread(pcm16, raw, rate, channels)
            if not current():
                return
            if not pcm:
                self.last_error = "声音太轻或录音太短，未送去转写"
                return
            stage = "转写"
            result = await self.transcriber({"pcm": base64.b64encode(pcm).decode("ascii")})
            text = result.get("text", "").strip()
            if not current():
                return
            if not text:
                self.last_error = "没有识别出清晰的人声"
                return
            self.last_at = int(time.time())
            self.transcript, self.source = text, result.get("source", "")
            if self.config.auto_send:
                stage = "发送"
                key = str(uuid4())
                if self.on_input:
                    self.on_input(key, released_at)
                await self.submitter(dict(id=key, scene="auto", source="companion_ptt",
                                          text=text, at=self.last_at))
        except Exception as exc:
            if current():
                detail = {"local_unavailable": "电脑识别未就绪，请检查本机模型",
                          "local_empty": "本机未识别出人声，请检查输入设备与识别服务",
                          "mode_changed": "陪伴模式已切换，本次未发送"}.get(str(exc), "")
                if isinstance(exc, TimeoutError | httpx.TimeoutException):
                    detail = "等待超时，请先核对会话再重试"
                elif isinstance(exc, httpx.HTTPStatusError):
                    detail = f"HTTP {exc.response.status_code}"
                    try:
                        msg = exc.response.json().get("detail")
                        if isinstance(msg, str) and stage == "转写":
                            detail += " · " + msg[:96]
                    except (AttributeError, ValueError):
                        pass
                elif isinstance(exc, httpx.RequestError):
                    detail = "电脑与云端的连接中断"
                elif stage == "录音":
                    detail = "请检查默认麦克风"
                self.state, self.last_error = "error", stage + "失败 · " + (detail or "请检查连接与服务")
        finally:
            if current():
                self.last_ms = round((self.clock() - started) * 1000)
            self._closing_stream = False
            if self.state == "transcribing":
                self.state = "idle"

    def toggle(self):
        if not self._allowed():
            self._discard()
            raise ValueError("请先解锁桌面并启用本机按键开麦")
        if self.state == "transcribing":
            raise ValueError("正在转写")
        if self.state == "recording":
            self._end()
        else:
            self._begin(manual=True)
        return self.status()

    def poll(self):
        # Checking the Windows input desktop is expensive. Keep checking while
        # recording or a key is held, but avoid opening it 28 times/s while idle.
        down = self.config.enabled and self.key_poller(self.config.hotkey)
        if (self.state == "recording" or down or self._down is None or not self.config.enabled) and not self._allowed():
            self._discard()
            self._down = None
            return
        pressed, released = down and self._down is False, self._down and not down
        self._down = down
        if self.state == "recording":
            stop = released if self.config.mode == "hold" else pressed
            if self.clock() - self._started >= LIMIT or (not self._manual and stop):
                self._end()
        elif pressed:
            self._begin()

    async def run(self):
        probed_revision = -1
        try:
            while not self._closed:
                try:
                    if self.config.enabled and probed_revision != self._revision and self.state in ("idle", "error") and self.unlocked():
                        probed_revision = self._revision
                        self.mic_available = await asyncio.to_thread(self.recorder.available)
                    self.poll()
                except Exception:
                    self._discard()
                    self.last_error = "本机按键或输入设备暂不可用"
                await asyncio.sleep(0.035 if self.config.enabled else 0.3)
        finally:
            await self.stop()

    async def stop(self):
        self._closed = True
        self._discard()
        if self._task and not self._task.done():
            # A recording has already received its stop signal. Let the worker close its stream.
            if not self._closing_stream:
                self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        self.state = "idle"
