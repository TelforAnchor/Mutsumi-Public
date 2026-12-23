"""Capture only on this computer, after local consent and a scoped paired request."""
import asyncio
import base64
import ctypes
import io
import json
import logging
import os
import tempfile
import time
import wave
from pathlib import Path

from clients.sync.capture import KINDS, MAX_BYTES, capability
from scripts.desktop_displays import capture_selected, pin_window, selection

log = logging.getLogger("mutsumi.edge.capture")


def desktop_unlocked():
    if os.name != "nt":
        return False
    from ctypes import wintypes

    user = ctypes.WinDLL("user32", use_last_error=True)
    user.OpenInputDesktop.restype = wintypes.HANDLE
    desktop = user.OpenInputDesktop(0, False, 1)  # DESKTOP_READOBJECTS
    if not desktop:
        return False
    handle = wintypes.HANDLE(desktop)
    try:
        name = ctypes.create_unicode_buffer(256)
        needed = wintypes.DWORD()
        return bool(user.GetUserObjectInformationW(handle, 2, name, ctypes.sizeof(name),
                                                   ctypes.byref(needed))) and name.value.lower() == "default"
    finally:
        user.CloseDesktop(handle)


def encode_output(path):
    import numpy as np

    with wave.open(str(path)) as wav:
        rate = wav.getframerate()
        data = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2").reshape(-1, wav.getnchannels())
    mono = data.mean(axis=1)
    if not len(mono) or np.sqrt(np.mean(mono * mono)) < 0.003 * 32768:
        raise ValueError("本次采样为静音")
    samples = np.interp(np.arange(0, len(mono), rate / 16000), np.arange(len(mono)), mono).astype("<i2")
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", ""))
        wav.writeframes(samples.tobytes())
    return buffer.getvalue()


class LocalCapture:
    def __init__(self, config):
        self.path = Path(config)
        try:
            saved = json.loads(self.path.read_text("utf-8"))
        except (ValueError, OSError):
            saved = {}
        self.grants = {k: saved.get(k) is True for k in ("screen", "audio")}
        self.target = saved.get("target", "primary")
        if not isinstance(self.target, str):
            self.target = "disconnected"
        self.revision = 0
        self.retry_audio_at = 0.0
        self.running = True
        self.activity = ""

    def configure(self, key, enabled):
        values = {**self.grants, "target": self.target}
        if key == "target":
            if enabled == "pin":
                if not desktop_unlocked():
                    raise ValueError("请先解锁本机")
                enabled = pin_window()
            elif not isinstance(enabled, str) or (enabled not in ("primary", "foreground")
                    and enabled not in {item["value"] for item in selection(self.target)["displays"]}):
                raise ValueError("请重新选择当前显示器")
        elif key not in self.grants or type(enabled) is not bool:
            raise ValueError("未知采录授权")
        values[key] = enabled
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(values), encoding="utf-8")
        temp.replace(self.path)
        self.revision += 1
        if key == "audio":
            self.retry_audio_at = 0.0
        self.target = values.pop("target")
        self.grants = values

    def status(self):
        return {**self.grants, "activity": self.activity, **selection(self.target),
                "audioRetrySeconds": max(0, round(self.retry_audio_at - time.monotonic())), "preview": True}

    def preview(self, target):
        revision = self.revision
        if not self.running or not self.grants["screen"] or not desktop_unlocked():
            raise ValueError("请先解锁电脑并授权屏幕采集")
        if target != self.target:
            raise ValueError("屏幕选择已变化，请刷新后再试")
        raw = capture_selected(target)
        if not raw or self.revision != revision or not self.running or not desktop_unlocked():
            raise ValueError("画面不可用或授权已变更，请重试")
        return raw

    def collect(self, job):
        kind = job.get("kind")
        if kind not in KINDS:
            raise ValueError("不支持的采录类型")
        key = capability(kind)
        revision = self.revision
        def allowed():
            if key != "screen":
                from app.companion.watch_audio import playing
                if playing():
                    return False
            return self.running and self.revision == revision and self.grants[key] and desktop_unlocked()
        if not allowed():
            raise ValueError("本机未授权、屏幕已锁定或桌面不可用")
        self.activity = "正在截取一帧" if key == "screen" else "正在采集播放设备声音"
        log.info("%s", self.activity)
        try:
            if key == "screen":
                raw = capture_selected(self.target)
            else:
                from app.media_listen import capture_loopback
                seconds = int(job["seconds"])
                if not 3 <= seconds <= 60:
                    raise ValueError("采样时长无效")
                if time.monotonic() < self.retry_audio_at:
                    raise ValueError("播放设备暂不可用，稍后自动恢复内录")
                with tempfile.TemporaryDirectory(prefix="mutsumi-output-") as directory:
                    start = time.monotonic()
                    path = capture_loopback(seconds, data_dir=Path(directory), allowed=allowed)
                    if not path:
                        if allowed() and time.monotonic() - start >= seconds + 4:
                            self.retry_audio_at = time.monotonic() + 60
                        raise ValueError("未取得播放设备声音或录音已取消")
                    raw = encode_output(path)
            if not allowed():
                raise ValueError("本机采录已取消")
            if not 0 < len(raw) <= MAX_BYTES:
                raise ValueError("采样为空或过大")
            return base64.b64encode(raw).decode("ascii")
        finally:
            self.activity = ""

    async def serve(self, client):
        while self.running:
            try:
                job = (await asyncio.to_thread(client.post, "/worker/capture/poll", self.grants))["job"]
                if job is None:
                    continue
                try:
                    version = self.revision
                    body = {"data": await asyncio.to_thread(self.collect, job)}
                    if version != self.revision or not self.running:
                        raise ValueError("本机采录设置已变更")
                except Exception as exc:
                    body = {"error": str(exc)[:100]}
                await asyncio.to_thread(client.post, "/worker/capture/result", {"id": job["id"], **body})
            except Exception as exc:
                log.debug("电脑采录接口暂不可用 · %s", type(exc).__name__)
                await asyncio.sleep(5)
