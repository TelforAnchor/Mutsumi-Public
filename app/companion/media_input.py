"""One checked, bounded local-media upload per paired companion. Only finish queues a message."""
import asyncio
import hashlib
import json
import re
import shutil
import time
from pathlib import Path
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, Field

from app.memory.backup import snapshot_bytes
from app.omni_media import probe
from app.qq.shares import AUDIO, VIDEO

MIB = 1024**2
CHUNK = 2 * MIB
TTL = 15 * 60


def capacity(settings):
    """Cheap projection for status polling. Admission also counts the backup file bundle."""
    source = settings.db_path
    try:
        free = shutil.disk_usage(source.parent).free
        current = source.stat().st_size
        reserve = snapshot_bytes(source, bundle=False) * 2 - 512 * MIB
        growth = max(0, settings.memory_storage_budget_gb * 1024**3 - current)
        return {"free": free, "reserve": reserve, "shortfall": max(0, 3 * growth + reserve - free),
                "limitMiB": int(settings.companion_media_upload_mb), "budget": settings.memory_storage_budget_gb}
    except OSError:
        return {}


class Upload(BaseModel):
    id: UUID
    name: str = Field(min_length=1, max_length=180)
    size: int = Field(gt=0, le=384 * MIB, strict=True)
    scene: Literal["remote", "together"]
    at: int = Field(gt=0, lt=4102444800, strict=True)
    focus: str = Field(default="", max_length=1000)

    def description(self):
        return {"id": str(self.id), "name": self.name, "size": self.size, "scene": self.scene,
                "at": self.at, "focus": self.focus.strip()}


def require_space(settings, extra):
    try:
        required = snapshot_bytes(settings.db_path, bundle=True)
        if shutil.disk_usage(settings.db_path.parent).free < required + extra + 256 * MIB:
            raise HTTPException(507, "剩余空间不足，已为数据库快照和影音处理预留空间")
    except OSError:
        raise HTTPException(507, "暂时无法核实可用空间，请稍后再试") from None


def ready(ctx, link, size):
    settings = ctx.settings
    if not settings.client_channel_enabled or not settings.omni_shares_enabled:
        raise HTTPException(409, "请先开启伴侣收发和音乐视频理解")
    if not settings.companion_media_upload_mb or size > settings.companion_media_upload_mb * MIB:
        raise HTTPException(413, f"当前单个附件上限 {settings.companion_media_upload_mb} MiB，0 表示已关闭")
    control = link.control.status()
    if control["owner"] != "pc" or control["phase"] != "ready":
        raise HTTPException(409, "请在主控完成握手后重试")
    return control["epoch"]


def receipt(link, key):
    with link.control.transaction() as db:
        row = db.execute("SELECT body FROM events WHERE id=?", (key,)).fetchone()
    if row:
        data = json.loads(row["body"])
        if not data.get("media"):
            raise HTTPException(409, "编号已被占用")
        return {"accepted": True, "digest": data["media"], "upload": data["media_info"]}


class MediaInput:
    def __init__(self, data):
        self.root = Path(data) / "media-incoming"
        self.lock = asyncio.Lock()
        self.session = None
        self.timer = None
        # Only incomplete, generated files belong here. Committed originals live separately.
        if self.root.is_dir():
            self.sweep()

    def sweep(self):
        try:
            pending = False
            for path in self.root.glob("*.part"):
                if not re.fullmatch(r"[0-9a-f]{32}\.part", path.name):
                    continue
                if self.session and path == self.session["path"]:
                    continue
                if path.stat().st_mtime < time.time() - TTL:
                    path.unlink(missing_ok=True)
                else:
                    pending = True
            if pending:
                asyncio.get_running_loop().call_later(TTL, self.sweep)
        except (OSError, RuntimeError):
            # A stale temp file must not prevent the host from accepting ordinary messages.
            return

    def clear(self):
        if self.timer:
            self.timer.cancel()
            self.timer = None
        if self.session:
            self.session["path"].unlink(missing_ok=True)
            self.session = None

    def touch(self):
        if self.timer:
            self.timer.cancel()
        self.timer = asyncio.get_running_loop().call_later(TTL, self.expire)

    def expire(self):
        if self.lock.locked():
            self.touch()
        else:
            self.clear()

    def current(self, key):
        if not self.session or self.session["info"]["id"] != key:
            raise HTTPException(409, "上传已过期，请重新选择文件")
        return self.session

    async def start(self, ctx, link, item):
        info = item.description()
        key = info["id"]
        if not item.name.strip() or re.search(r"[\\/:\x00-\x1f]", item.name) or Path(item.name).suffix.lower() not in AUDIO | VIDEO:
            raise HTTPException(422, "请选择支持的音乐或视频文件")
        async with self.lock:
            if seen := receipt(link, key):
                if seen["upload"] != info:
                    raise HTTPException(409, "此编号已经发送过其他内容")
                return seen
            epoch = ready(ctx, link, item.size)
            if self.session:
                if self.session["info"] != info:
                    raise HTTPException(409, "已有影音正在上传，请完成或取消后再试")
            else:
                await asyncio.to_thread(require_space, ctx.settings, item.size * 2)
                self.root.mkdir(parents=True, exist_ok=True)
                path = self.root / (item.id.hex + ".part")
                path.write_bytes(b"")
                self.session = {"info": info, "path": path, "epoch": epoch, "offset": 0,
                                "digest": hashlib.sha256()}
            self.touch()
            return {"accepted": False, "offset": self.session["offset"], "chunk": CHUNK,
                    "prefix": self.session["digest"].hexdigest()}

    async def chunk(self, ctx, link, key, offset, digest, raw):
        if not raw or len(raw) > CHUNK or hashlib.sha256(raw).hexdigest() != digest:
            raise HTTPException(422, "分块校验未通过")
        async with self.lock:
            session = self.current(key)
            size = session["info"]["size"]
            if ready(ctx, link, size) != session["epoch"]:
                raise HTTPException(409, "主控已切换，请重新上传")
            self.touch()
            if (offset, digest) == session.get("last"):
                return {"offset": session["offset"]}
            if offset != session["offset"] or offset + len(raw) > size:
                raise HTTPException(409, "文件分块顺序或长度不符")
            def write():
                with session["path"].open("r+b") as stream:
                    stream.seek(offset)
                    stream.write(raw)
                    stream.truncate()
            try:
                await asyncio.to_thread(write)
            except OSError:
                self.clear()
                raise HTTPException(507, "附件暂存失败，请检查剩余空间") from None
            session["digest"].update(raw)
            session["offset"] += len(raw)
            session["last"] = (offset, digest)
            return {"offset": session["offset"]}

    async def finish(self, ctx, link, key):
        async with self.lock:
            if seen := receipt(link, key):
                return seen
            session = self.current(key)
            info, path = session["info"], session["path"]
            if session["offset"] != info["size"]:
                raise HTTPException(409, "文件还未传完")
            if ready(ctx, link, info["size"]) != session["epoch"]:
                raise HTTPException(409, "主控已切换，请重新上传")
            self.touch()
            try:
                duration, streams = await probe(ctx.settings, path)
            except (ValueError, OSError, RuntimeError, KeyError, TypeError, TimeoutError):
                self.clear()
                raise HTTPException(422, "无法读取音视频轨道，请检查文件或转码工具") from None
            kind = "video" if "video" in streams else "audio"
            if kind == "audio" and duration > 4 * 3600:
                self.clear()
                raise HTTPException(413, "单条纯音频超过四小时，请先截取要听的部分")
            await asyncio.to_thread(require_space, ctx.settings, info["size"])
            originals = ctx.pipeline.shared_media.originals
            digest = await asyncio.to_thread(originals.store, path, kind)
            if digest != session["digest"].hexdigest():
                raise HTTPException(422, "文件校验失败，未提交会话")
            body = {"scene": info["scene"], "at": info["at"], "role": "user",
                    "text": ("[视频] " if kind == "video" else "[音乐] ") + info["name"]
                            + ("\n" + info["focus"] if info["focus"] else ""),
                    "media": digest, "media_info": info, "media_kind": kind}
            with link.lock:
                if ready(ctx, link, info["size"]) != session["epoch"]:
                    raise HTTPException(409, "主控已切换，请重新上传")
                link.submit_input(key, body)
            self.clear()
            return {"accepted": True, "digest": digest, "upload": info}


def uploads(link):
    if not hasattr(link, "media_input"):
        link.media_input = MediaInput(link.data)
    return link.media_input
