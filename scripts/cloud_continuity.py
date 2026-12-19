"""Windows cloud outage handling. There is no local manager or memory writer."""
import asyncio
import hashlib
import json
import sqlite3
import time
from contextlib import closing

import httpx
from fastapi import HTTPException

from scripts.offline_attachments import Attachments


class CloudOutbox:
    def __init__(self, directory, host, credential):
        scope = hashlib.sha256(f"{host}\0{credential}".encode()).hexdigest()[:24]
        self.path = directory / f"pending-{scope}.sqlite"
        self.lock = asyncio.Lock()
        self.reason = ""
        self.last_ok = None
        self.worker_config = None
        self.attachments = Attachments(self)
        self.drill = {}
        self.running = False
        self.flush_lock = asyncio.Lock()

    def _db(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=1)
        db.execute("PRAGMA secure_delete=ON")
        self.attachments.schema(db)
        db.execute("CREATE TABLE IF NOT EXISTS pending (id TEXT PRIMARY KEY, body TEXT NOT NULL)")
        return db

    def _pending(self):
        if not self.path.exists():
            return []
        with closing(self._db()) as db:
            return [json.loads(row[0]) for row in db.execute("SELECT body FROM pending ORDER BY rowid")]

    def _save(self, body):
        with closing(self._db()) as db, db:
            self._insert(db,body)

    def _insert(self, db, body):
        encoded = json.dumps(body, sort_keys=True, ensure_ascii=False)
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        if body.get("picture") or body.get("original"):
            for kind in ("picture","original"):
                if body.get(kind) and not db.execute("SELECT 1 FROM parts WHERE id=?", (body[kind],)).fetchone():
                    raise HTTPException(503, "请重新选择图片或合照")

        old = db.execute("SELECT body FROM pending WHERE id=?", (body["id"],)).fetchone()
        if old and old[0] != encoded:
            raise HTTPException(409, "本机待发编号已被占用")
        if not old and db.execute("SELECT count(*) FROM pending").fetchone()[0] >= 100:
            raise HTTPException(409, "已有 100 条消息等待云端确认，请保留草稿")
        db.execute("INSERT OR IGNORE INTO pending VALUES(?, ?)", (body["id"], encoded))

    def _confirm(self, ident, confirmed=True):
        with closing(self._db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT body FROM pending WHERE id=?", (ident,)).fetchone()
            if row:
                db.execute("DELETE FROM pending WHERE id=?", (ident,))
                self.attachments.remove(db, json.loads(row[0]), confirmed)

    def status(self):
        pending = self._pending()
        result = {"pending": len(pending), "oldest": pending[0]["at"] if pending else None,
                  "reason": self.reason if pending else "", "lastOnline": self.last_ok}
        result["attachments"] = sum(bool(item.get("kind") or item.get("picture")) for item in pending)
        result["head"] = pending[0]["id"] if pending else ""
        result["drill"] = self.drill
        result["checking"] = self.running
        if self.worker_config:
            directory, interval = self.worker_config
            try:
                newest = max((p.stat().st_mtime for p in directory.glob("mutsumi-cloud-*.db")), default=None)
                mirror = directory / "latest-mirror" / "mutsumi.db"
                updated = mirror.stat().st_mtime if mirror.is_file() else None
                result.update(backupAt=newest, mirrorAt=updated,
                              stale=not newest or not updated or time.time() - min(newest, updated) > 2 * interval + 300)
            except OSError:
                result.update(stale=True)
        return result

    async def _post(self, runtime, body):
        try:
            response = await runtime.http.post(runtime.upstream + "/api/clients/input",
                headers={"X-Admin-Token": runtime.admin_token}, json=body, timeout=6)
            if response.status_code >= 500 or response.status_code in (408, 429):
                return False
            if response.status_code != 200:
                raise HTTPException(response.status_code if 400 <= response.status_code < 500 else 502,
                                    "云端未接受消息，请检查伴侣开关和连接配置")
            return response.json().get("ok") is True
        except (httpx.HTTPError, ValueError, AttributeError):
            return False

    async def submit(self, runtime, body):
        if not 0 < body["at"] < 4102444800 or not (body["text"].strip() or body.get("picture")):
            raise HTTPException(422, "消息内容或时间无效")
        async with self.lock:
            pending = self._pending()
            if body.get("picture") or body.get("original"):
                with closing(self._db()) as db:
                    staged = db.execute("SELECT 1 FROM parts WHERE id=?", (body.get("picture"),)).fetchone()
                if staged:
                    self._save(body)
                    return self.attachments.queued()
            if not pending and await self._post(runtime, body):
                self.last_ok = int(time.time())
                return {"ok": True}
            if body.get("picture") or body.get("original"):
                raise HTTPException(503, "请保留图片，待云端恢复并发完前面的文字后重试")
            self._save(body)
            return {"ok": False, "queuedLocal": True, "pending": len(self._pending())}

    async def flush(self, runtime):
        async with self.flush_lock:
            if not (items := self._pending()):
                return
            self.reason = "等待云端确认"
            response = await runtime.http.get(runtime.upstream + "/api/clients/status",
                headers={"X-Admin-Token": runtime.admin_token}, timeout=4)
            response.raise_for_status()
            info = response.json()
            if not (info.get("mode") == "cloud_brain" and info.get("running") and info.get("app")
                    and info.get("owner") == "pc" and info.get("phase") == "ready"):
                self.reason = "等待云端主控就绪及伴侣收发开启"
                return
            self.last_ok = int(time.time())
            for body in items[:5]:
                if not await self.attachments.forward(runtime, body):
                    self.reason = "回执待确认，将按原编号重试"
                    return
                await asyncio.to_thread(self._confirm,body["id"])
            self.reason = ""

    def _expire_staging(self):
        if self.path.exists():
            with closing(self._db()) as db, db:
                self.attachments.sweep(db)

    async def run(self, runtime):
        next_sweep = 0
        while True:
            try:
                if time.monotonic() >= next_sweep:
                    await asyncio.to_thread(self._expire_staging)
                    next_sweep = time.monotonic()+600
                await self.flush(runtime)
            except HTTPException as exc:
                self.reason = f"首条待发未获确认（{exc.status_code}），请检查开关、格式或空间"
            except (KeyError, TypeError, ValueError, AttributeError, httpx.HTTPError, sqlite3.Error, OSError):
                self.reason = "待发内容仍保留，等待云端恢复或检查连接配置"
            await asyncio.sleep(5)
