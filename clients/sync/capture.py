"""One live request at a time for the paired Windows capture interface."""
import base64
import io
import secrets
import threading
import time
import wave
from datetime import datetime

MAX_BYTES = 3 * 1024 * 1024
KINDS = {"screen", "game", "audio", "ambient", "watch_screen", "watch_audio"}


def capability(kind):
    return "screen" if kind in {"screen", "game", "watch_screen"} else "audio"


def validate_sample(kind, raw, seconds):
    if not 0 < len(raw) <= MAX_BYTES:
        raise ValueError("采样大小无效")
    if capability(kind) == "audio":
        try:
            with wave.open(io.BytesIO(raw)) as wav:
                frames = wav.getnframes()
                if (wav.getparams()[:3] != (1, 2, 16000) or not 0 < frames <= seconds * 16000
                        or len(wav.readframes(frames)) != frames * 2):
                    raise ValueError("声音采样格式无效")
        except (wave.Error, EOFError) as exc:
            raise ValueError("声音采样无效") from exc
    else:
        from PIL import Image
        with Image.open(io.BytesIO(raw)) as image:
            if image.format != "JPEG" or max(image.size) > 4096 or image.width * image.height > 4000000:
                raise ValueError("画面格式无效")
            image.load()


class CaptureBridge:
    def __init__(self):
        self.condition = threading.Condition()
        self.policy = lambda kind: None  # Returns current controlling epoch or None.
        self.devices = {}
        self.job = None
        self.generation = 0
        self.closed = False
        self.last = {}

    def status(self):
        with self.condition:
            online = [caps for stamp, caps in self.devices.values() if time.monotonic() - stamp < 22]
            if self.job and self.job["claimed"] and self.job["device"] in self.devices:
                online.append(self.devices[self.job["device"]][1])
            return {"online": bool(online), "screen": any(c["screen"] for c in online),
                    "audio": any(c["audio"] for c in online), "last": self.last.copy()}

    def forget(self, device):
        with self.condition:
            if device is None:
                self.devices.clear()
            else:
                self.devices.pop(device, None)
            if self.job and (device is None or self.job["device"] == device):
                self.job["result"] = (b"", "设备配对已解除")
            self.condition.notify_all()

    def invalidate(self):
        with self.condition:
            self.generation += 1
            if self.job:
                self.job["result"] = (b"", "采录设置已改变")
            self.condition.notify_all()

    def close(self):
        with self.condition:
            self.closed = True
            self.condition.notify_all()

    def request(self, kind, seconds=0):
        if kind not in KINDS:
            raise ValueError("未知采录类型")
        epoch = self.policy(kind)
        if epoch is None:
            raise ValueError("当前采录开关或总控状态不允许")
        seconds = max(3, min(60, int(seconds))) if capability(kind) == "audio" else 0
        with self.condition:
            if self.job is not None:
                raise ValueError("电脑正在处理另一次采录")
            devices = [(stamp, device) for device, (stamp, caps) in self.devices.items()
                       if time.monotonic() - stamp < 22 and caps[capability(kind)]]
            if not devices:
                raise ValueError("电脑采录接口离线或本机尚未授权")
            self.job = job = dict(id=secrets.token_hex(16), kind=kind, seconds=seconds,
                                  device=max(devices)[1], epoch=epoch, deadline=time.monotonic() + seconds + 18,
                                  claimed=False, result=None)
            self.condition.notify_all()
            note = "采录超时"
            try:
                self.condition.wait_for(lambda: self.closed or job["result"] is not None, seconds + 18)
                if self.closed or job["result"] is None:
                    raise ValueError(note)
                raw, note = job["result"]
                if self.policy(kind) != epoch:
                    note = "采录已取消"
                    raise ValueError(note)
                if not raw:
                    raise ValueError(note)
                return raw
            finally:
                self.last = {"kind": kind, "at": datetime.now().astimezone().isoformat(timespec="seconds"),
                             "detail": note}
                self.job = None
                self.condition.notify_all()

    def poll(self, device, caps, wait=8):
        with self.condition:
            self.devices[device] = (time.monotonic(), {k: caps.get(k) is True for k in ("screen", "audio")})
            def ready():
                j = self.job
                return self.closed or (j and j["device"] == device and not j["claimed"])
            if self.condition.wait_for(ready, wait) and not self.closed:
                j = self.job
                j["claimed"] = True
                peer = self.devices.get(device)
                if (not j["result"] and peer and self.policy(j["kind"]) == j["epoch"]
                        and peer[1][capability(j["kind"])]):
                    return {"job": {k: j[k] for k in ("id", "kind", "seconds")}}
                j["result"] = (b"", "采录授权已关闭")
                self.condition.notify_all()
            return {"job": None}

    def result(self, device, body):
        with self.condition:
            j = self.job
            if (not j or not j["claimed"] or j["device"] != device or j["id"] != body.get("id")
                    or j["result"] is not None or time.monotonic() >= j["deadline"]):
                return {"accepted": False}
            raw = b""
            note = str(body.get("error") or "未取得采样")[:100]
            if self.policy(j["kind"]) != j["epoch"]:
                note = "采录已取消"
            elif body.get("data"):
                try:
                    encoded = body["data"]
                    if not isinstance(encoded, str) or len(encoded) > MAX_BYTES * 4 // 3:
                        raise ValueError("采样超限")
                    data = base64.b64decode(encoded, validate=True)
                    validate_sample(j["kind"], data, j["seconds"])
                    raw, note = data, "已收到新采样"
                except (ValueError, OSError):
                    note = "采样格式无效"
            j["result"] = (raw, note)
            self.condition.notify_all()
            return {"accepted": bool(raw)}
