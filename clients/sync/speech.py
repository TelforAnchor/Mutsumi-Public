"""On-demand, single-flight PCM transcription via the paired Windows worker."""
import asyncio
import base64
import io
import json
import secrets
import tempfile
import threading
import time
import wave
from pathlib import Path

LIMIT = 60 * 16000 * 2


def wav_bytes(encoded):
    if not isinstance(encoded, str) or len(encoded) > LIMIT * 4 // 3:
        raise ValueError("语音最长 60 秒")
    raw = base64.b64decode(encoded, validate=True)
    if not 3200 <= len(raw) <= LIMIT or len(raw) % 2:
        raise ValueError("语音应为 0.1 至 60 秒的单声道 PCM")
    output = io.BytesIO()
    with wave.open(output, "wb") as audio:
        audio.setparams((1, 2, 16000, 0, "NONE", ""))
        audio.writeframes(raw)
    return output.getvalue()


class SpeechBridge:
    def __init__(self):
        self.cv = threading.Condition()
        self.workers = {}
        self.job = None
        self.closed = False
        self.busy = threading.Lock()

    def forget(self, device=None):
        with self.cv:
            if device is None:
                self.workers.clear()
            else:
                self.workers.pop(device, None)
            if self.job and device in (None, self.job["device"]):
                self.job["text"] = ""
            self.cv.notify_all()

    def close(self):
        with self.cv:
            self.closed = True
            self.forget()

    def route(self):
        with self.cv:
            online = [(seen, ready, key) for key, (seen, ready) in self.workers.items()
                      if time.monotonic() - seen < 25]
            return bool(online), next((key for _, ready, key in sorted(online, reverse=True) if ready), None)

    def poll(self, device, body):
        with self.cv:
            if self.closed:
                return {}
            entry = (time.monotonic(), body.get("available") is True)
            self.workers[device] = entry
            def due():
                return (self.workers.get(device) is not entry or
                        self.job and self.job["device"] == device and not self.job["taken"] and self.job["text"] is None)
            if self.cv.wait_for(due, timeout=10) and self.workers.get(device) is entry:
                self.job["taken"] = True
                return {"id": self.job["id"], "pcm": self.job["pcm"], "release": self.job["release"]}
            return {}

    def result(self, device, body):
        with self.cv:
            job = self.job
            if (not job or not job["taken"] or job["device"] != device or job["text"] is not None
                    or job["id"] != body.get("id")):
                return {"ok": False}
            text = body.get("text")
            job["text"] = text.strip() if isinstance(text, str) and len(text) <= 4096 else ""
            self.cv.notify_all()
            return {"ok": True}

    def cancel(self, cancelled):
        with self.cv:
            cancelled.set()
            if self.job and self.job["cancelled"] is cancelled:
                self.job["text"] = ""
            self.cv.notify_all()

    def recognize_owned(self, device, pcm, release, cancelled):
        """The executor owns busy until recognize has removed its job, even on cancellation."""
        try:
            return self.recognize(device, pcm, release=release, cancelled=cancelled)
        finally:
            self.busy.release()

    def recognize(self, device, pcm, timeout=90, *, release=False, cancelled=None):
        with self.cv:
            if self.closed or self.job or device not in self.workers or (cancelled and cancelled.is_set()):
                return ""
            self.job = {"id": secrets.token_hex(16), "device": device, "pcm": pcm, "taken": False, "text": None, "release": release,
                        "cancelled": cancelled}
            try:
                self.cv.notify_all()
                self.cv.wait_for(lambda: self.job["text"] is not None, timeout=timeout)
                return self.job["text"] or ""
            finally:
                self.job = None


async def local_text(asr, pcm):
    with tempfile.TemporaryDirectory(prefix="companion-speech-") as folder:
        audio = Path(folder) / "voice.wav"
        audio.write_bytes(wav_bytes(pcm))
        result = await asr.transcribe(audio)
        return result.text.strip() if result.ok else ""


async def serve_speech(client, settings, asr=None):
    from app.asr import ASRService
    asr = asr or ASRService(settings.model_copy(update={"resource_game_mode": False}))
    def poll():
        with client.request("POST", "/worker/asr/poll", {"available": asr.available()}) as response:
            return json.loads(response.read(LIMIT * 4 // 3 + 4096))
    try:
        while True:
            try:
                await asr.release_idle()
                job = await asyncio.to_thread(poll)
                if not job:
                    continue
                try:
                    text = await asyncio.wait_for(local_text(asr, job.pop("pcm")), timeout=75) if asr.available() else ""
                except Exception:
                    text = ""
                try:
                    await asyncio.to_thread(client.post, "/worker/asr/result", {"id": job["id"], "text": text})
                finally:
                    if job.get("release"):
                        await asr.release_idle(force=True)
            except Exception:
                await asyncio.sleep(4)
    finally:
        await asr.shutdown()
