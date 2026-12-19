"""One authenticated Windows helper can return a public Bilibili video per request."""
from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import math
import re
import secrets
import shutil
import threading
import time
from urllib.parse import parse_qs, urlsplit

CHUNK = 2 * 1024**2
LIMIT = 384 * 1024**2


def public_page(url):
    """Only pass a stable public identifier and part number across the link."""
    try:
        u = urlsplit(url)
        if u.scheme not in ("https", "http") or u.username or u.password or u.port is not None:
            return ""
        if u.hostname in ("b23.tv", "bili2233.cn") and re.fullmatch(r"/[0-9a-zA-Z_-]{3,48}/?", u.path):
            return "https://" + u.hostname + u.path
        if u.hostname not in ("bilibili.com", "www.bilibili.com", "m.bilibili.com"):
            return ""
        m = re.fullmatch(r"/video/(BV[a-zA-Z0-9]{10}|av[0-9]{1,18})/?", u.path)
        if m:
            part = parse_qs(u.query).get("p", [""])[0]
            return "https://www.bilibili.com/video/" + m[1] + ("?p=" + part if re.fullmatch("[1-9][0-9]{0,4}", part) else "")
    except (ValueError, TypeError):
        pass
    return ""


class VideoBridge:
    def __init__(self):
        self.cv = threading.Condition()
        self.enabled = lambda: False
        self.device = None
        self.last_poll = 0
        self.closed = False
        self.job = None
        self.result = "等待电脑连接"

    def status(self):
        with self.cv:
            online = bool(self.device and time.monotonic() - self.last_poll < 35)
            return {"online": online or bool(self.job), "busy": bool(self.job), "last": self.result}

    def _finish(self, result, data=None):
        job = self.job
        if job is None:
            return
        self.job = None
        self.result = result
        def resolve():
            if not job["future"].done():
                job["future"].set_result((result, data))
        job["loop"].call_soon_threadsafe(resolve)
        self.cv.notify_all()

    def cancel(self, device=None, *, close=False):
        with self.cv:
            if close:
                self.closed = True
            if device and device != self.device:
                return
            if device or close:
                self.device = None
            self._finish("电脑取源已取消")
            self.cv.notify_all()

    async def request(self, page, work, audio_only, timeout=240):
        page = public_page(page)
        loop = asyncio.get_running_loop()
        with self.cv:
            if self.closed or not self.enabled() or not page:
                raise ValueError("电脑取源未启用")
            if self.job:
                raise ValueError("电脑正在读取另一条视频")
            if not self.status()["online"]:
                raise ValueError("电脑取源接口离线")
            future = loop.create_future()
            path = work / "pc-video"
            self.job = {"id": secrets.token_hex(16), "page": page, "audio_only": audio_only,
                        "future": future, "loop": loop, "path": path, "digest": hashlib.sha256(),
                        "offset": 0, "size": 0, "taken": False}
            self.result = "等待电脑读取"
            self.cv.notify_all()
        try:
            result, data = await asyncio.wait_for(future, timeout)
            if not data:
                raise ValueError(result)
            return path, "video", "平台媒体", data["duration"], data["title"]
        finally:
            with self.cv:
                if self.job and self.job["future"] is future:
                    self._finish("电脑取源超时或已取消")

    def poll(self, device, body):
        with self.cv:
            if self.closed or self.job and self.device != device:
                return {}
            self.device, self.last_poll = device, time.monotonic()
            self.cv.wait_for(lambda: self.closed or self.device != device or self.job and not self.job["taken"],
                             timeout=min(12, max(0, int(body.get("wait", 10)))))
            if self.closed or self.device != device or not self.job or self.job["taken"] or not self.enabled():
                return {}
            self.job["taken"] = True
            self.result = "电脑正在读取"
            return {k: self.job[k] for k in ("id", "page", "audio_only")}

    def upload(self, device, body):
        with self.cv:
            j = self.job
            if not j or not j["taken"] or self.device != device or j["id"] != body.get("id"):
                raise PermissionError("无对应的电脑取源请求")
            self.last_poll = time.monotonic()
            if not self.enabled():
                self._finish("电脑取源已关闭")
                return {"ok": False}
            if body.get("failed"):
                self._finish("电脑也未取得可播放的视频")
                return {"ok": True}
            try:
                size = body["size"]
                if (type(size) is not int or not 0 < size <= LIMIT or j["size"] not in (0, size)
                        or j["offset"] != body["offset"]):
                    raise ValueError
                if not j["offset"]:
                    if shutil.disk_usage(j["path"].parent).free < size * 2 + 512 * 1024**2:
                        self._finish("服务器临时空间不足")
                        return {"ok": False}
                    j["size"] = size
                block = base64.b64decode(body["data"], validate=True)
                if not 0 < len(block) <= min(CHUNK, size - j["offset"]):
                    raise ValueError
                with j["path"].open("ab" if j["offset"] else "xb") as f:
                    f.write(block)
                j["digest"].update(block)
                j["offset"] += len(block)
                self.result = f"电脑上传中 {100 * j['offset'] // size}%"
                if j["offset"] == size:
                    duration = float(body["duration"])
                    if (body["sha256"] != j["digest"].hexdigest() or not math.isfinite(duration)
                            or duration < 0 or not isinstance(body["title"], str)):
                        raise ValueError
                    self._finish("电脑回传校验通过", {"duration": duration, "title": body["title"][:180]})
                return {"ok": True}
            except (KeyError, ValueError, OSError, TypeError, OverflowError):
                self._finish("电脑回传不完整或校验失败")
                return {"ok": False}


async def serve_video(client, settings):
    from pathlib import Path
    from tempfile import TemporaryDirectory

    from app.omni_media import probe
    from app.qq.shares import Share, acquire

    while True:
        ident = None
        try:
            task = await asyncio.to_thread(client.post, "/worker/bili/poll", {"wait": 10})
            if not task:
                await asyncio.sleep(.25)
                continue
            ident = task["id"]
            page = public_page(task["page"])
            if not page or page != task["page"]:
                raise ValueError
            with TemporaryDirectory(prefix="mutsumi-public-video-") as tmp:
                root = Path(tmp)
                if shutil.disk_usage(root).free < LIMIT * 2 + 256 * 1024**2:
                    raise OSError
                path, kind, _, total, title = await acquire(
                    Share("page", page=page), root, None, settings, audio_only=bool(task["audio_only"]))
                if kind != "video" or not path.resolve().is_relative_to(root.resolve()):
                    raise ValueError
                size = path.stat().st_size
                if not 0 < size <= LIMIT:
                    raise ValueError
                _, streams = await probe(settings, path)
                if ("audio" if task["audio_only"] else "video") not in streams:
                    raise ValueError
                digest = hashlib.sha256()
                with path.open("rb") as f:
                    while block := f.read(CHUNK):
                        digest.update(block)
                        payload = {"id": ident, "offset": f.tell() - len(block), "size": size,
                                   "data": base64.b64encode(block).decode("ascii")}
                        if f.tell() == size:
                            payload.update(sha256=digest.hexdigest(), duration=total, title=title[:180])
                        response = await asyncio.to_thread(client.post, "/worker/bili/upload", payload)
                        if not response.get("ok"):
                            break
        except Exception:
            if ident:
                with contextlib.suppress(Exception):
                    await asyncio.to_thread(client.post, "/worker/bili/upload", {"id": ident, "failed": True})
            await asyncio.sleep(3)
