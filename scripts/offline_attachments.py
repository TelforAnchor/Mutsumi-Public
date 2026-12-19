"""Durable attachment staging in the per-destination Windows outbox."""
import base64
import hashlib
import json
import re
import shutil
import time
from contextlib import closing
from pathlib import Path

from fastapi import HTTPException

from app.companion.media_input import CHUNK
from app.qq.shares import AUDIO, VIDEO

MAX_BYTES = 1024**3


class Attachments:
    def __init__(self, queue):
        self.queue = queue

    @staticmethod
    def schema(db):
        db.execute("CREATE TABLE IF NOT EXISTS parts (id TEXT, pos INTEGER, data BLOB NOT NULL,"
                   " digest TEXT NOT NULL, touched INTEGER, PRIMARY KEY(id,pos))")
        db.execute("CREATE TABLE IF NOT EXISTS uploads (id TEXT PRIMARY KEY, info TEXT, touched INTEGER)")
        db.execute("CREATE TABLE IF NOT EXISTS sent_files (id TEXT PRIMARY KEY, fingerprint TEXT, at INTEGER)")

    @staticmethod
    def fingerprint(body):
        return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()

    @staticmethod
    def sweep(db):
        cutoff = int(time.time()) - 3600
        db.execute("DELETE FROM sent_files WHERE at<?", (cutoff - 86400,))
        db.execute("DELETE FROM uploads WHERE touched<? AND id NOT IN (SELECT id FROM pending)", (cutoff,))
        db.execute("DELETE FROM parts WHERE touched<? AND id NOT IN (SELECT id FROM uploads)"
                   " AND id NOT IN (SELECT id FROM pending)"
                   " AND NOT EXISTS (SELECT 1 FROM pending WHERE json_extract(body,'$.picture')=parts.id"
                   " OR json_extract(body,'$.original')=parts.id)", (cutoff,))

    def add(self, db, key, pos, raw):
        amount = db.execute("SELECT coalesce(sum(length(data)),0) FROM parts").fetchone()[0]
        if amount + len(raw) > MAX_BYTES or shutil.disk_usage(self.queue.path.parent).free < len(raw)*3 + 256*1024**2:
            raise HTTPException(507, "本机附件暂存空间不足，请检查待发队列")
        db.execute("INSERT INTO parts VALUES(?,?,?,?,?)",
                   (key, pos, raw, hashlib.sha256(raw).hexdigest(), int(time.time())))

    @staticmethod
    def read(db, key, pos=0):
        row = db.execute("SELECT data,digest FROM parts WHERE id=? AND pos=?", (key, pos)).fetchone()
        if not row or hashlib.sha256(row[0]).hexdigest() != row[1]:
            raise HTTPException(409, "本机附件不完整，请检查后重新选择")
        return row[0]

    def picture(self, data):
        import tempfile

        from clients.sync.pictures import store_picture
        try:
            with tempfile.TemporaryDirectory() as tmp:
                key = store_picture(Path(tmp), data)
        except ValueError as e:
            raise HTTPException(422, "图片无法识别") from e
        with closing(self.queue._db()) as db, db:
            self.sweep(db)
            if not db.execute("UPDATE parts SET touched=? WHERE id=?", (int(time.time()), key)).rowcount:
                self.add(db, key, 0, base64.b64decode(data, validate=True))
        return {"picture": key}

    def document(self, item):
        from app.companion.document_study import filename
        try:
            raw = base64.b64decode(item["data"], validate=True)
        except ValueError as e:
            raise HTTPException(422, "文档编码错误") from e
        if not filename(item) or not 0 < len(raw) <= 16*1024**2 or not 0 < item["at"] < 4102444800:
            raise HTTPException(422, "文档格式、长度或时间无效")
        body = {k:v for k,v in item.items() if k != "data"}
        body.update(kind="document", digest=hashlib.sha256(raw).hexdigest())
        with closing(self.queue._db()) as db, db:
            self.sweep(db)
            if not db.execute("SELECT 1 FROM parts WHERE id=?", (body["id"],)).fetchone():
                self.add(db, body["id"], 0, raw)
            elif self.read(db, body["id"]) != raw:
                raise HTTPException(409, "文档编号冲突")
            self.queue._insert(db, body)
        return self.queued()

    def queued(self):
        return {"queuedLocal": True, "pending": len(self.queue._pending()), "ok": False}

    def start(self, info):
        key = info["id"]
        if re.search(r"[\\/:\x00-\x1f]", info["name"]) or Path(info["name"]).suffix.lower() not in AUDIO | VIDEO:
            raise HTTPException(422, "文件类型不支持")
        with closing(self.queue._db()) as db, db:
            self.sweep(db)
            seen = db.execute("SELECT fingerprint FROM sent_files WHERE id=?", (key,)).fetchone()
            if seen:
                if seen[0] != self.fingerprint(info):
                    raise HTTPException(409, "附件编号冲突")
                return {"accepted": True}
            old = db.execute("SELECT info FROM uploads WHERE id=?", (key,)).fetchone()
            if old and json.loads(old[0]) != info:
                raise HTTPException(409, "附件编号冲突")
            if db.execute("SELECT 1 FROM pending WHERE id=?", (key,)).fetchone():
                if not old:
                    raise HTTPException(409, "消息编号冲突")
                return {"accepted": True, "queuedLocal": True, "pending": len(self.queue._pending())}
            db.execute("INSERT OR REPLACE INTO uploads VALUES(?,?,?)", (key,json.dumps(info),int(time.time())))
            size = db.execute("SELECT coalesce(sum(length(data)),0) FROM parts WHERE id=?", (key,)).fetchone()[0]
            return {"accepted": False, "offset": size, "chunk": CHUNK}

    def update(self, key, operation, pos=0, digest="", raw=b""):
        with closing(self.queue._db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM pending WHERE id=?", (key,)).fetchone():
                if operation == "finish":
                    return self.queued()
                raise HTTPException(409, "已进入待发队列")
            if operation == "cancel":
                if db.execute("DELETE FROM uploads WHERE id=?", (key,)).rowcount:
                    db.execute("DELETE FROM parts WHERE id=?", (key,))
                return {"ok":True}
            row = db.execute("SELECT info FROM uploads WHERE id=?", (key,)).fetchone()
            if not row:
                if operation == "finish" and db.execute("SELECT 1 FROM sent_files WHERE id=?", (key,)).fetchone():
                    return {"accepted":True}
                raise HTTPException(409, "请重新选择附件")
            info = json.loads(row[0])
            size = db.execute("SELECT coalesce(sum(length(data)),0) FROM parts WHERE id=?", (key,)).fetchone()[0]
            if operation == "chunk":
                if not raw or len(raw) != min(info["size"]-pos, CHUNK) or hashlib.sha256(raw).hexdigest()!=digest:
                    raise HTTPException(422, "分块校验失败")
                if pos == size:
                    self.add(db,key,pos,raw)
                elif pos > size or self.read(db,key,pos) != raw:
                    raise HTTPException(409,"请重新核对上传进度")
                db.execute("UPDATE uploads SET touched=? WHERE id=?", (int(time.time()),key))
                return {"offset":pos+len(raw)}
            if size != info["size"]:
                raise HTTPException(409,"附件未完成")
            self.queue._insert(db, {**info,"kind":"media"})
        return self.queued()

    def remove(self, db, body, confirmed):
        key = body["id"]
        if body.get("kind") == "media" and confirmed:
            info = {k:v for k,v in body.items() if k!="kind"}
            db.execute("INSERT OR REPLACE INTO sent_files VALUES(?,?,?)",
                       (key, self.fingerprint(info), int(time.time())))
        db.execute("DELETE FROM uploads WHERE id=?", (key,))
        db.execute("DELETE FROM parts WHERE id=?", (key,))
        for digest in (body.get("picture"),body.get("original")):
            if digest and not db.execute("SELECT 1 FROM pending WHERE json_extract(body,'$.picture')=?"
                                         " OR json_extract(body,'$.original')=?", (digest,digest)).fetchone():
                db.execute("DELETE FROM parts WHERE id=?", (digest,))

    async def forward(self, runtime, body):
        key = body["id"]
        async def send(path, data):
            options = {"content":data} if isinstance(data,bytes) else {"json":data}
            response = await runtime.bulk_http.post(runtime.upstream+"/api/clients/"+path,
                headers={"X-Admin-Token":runtime.admin_token}, timeout=90, **options)
            if response.status_code != 200:
                raise HTTPException(response.status_code, "云端暂未接收附件")
            return response.json()

        with closing(self.queue._db()) as db:
            if body.get("kind")=="document":
                info = {k:v for k,v in body.items() if k not in ("kind","digest")}
                raw = self.read(db,key)
                if hashlib.sha256(raw).hexdigest()!=body["digest"]:
                    raise HTTPException(409, "文档摘要不符")
                info["data"] = base64.b64encode(raw).decode()
                return (await send("documents",info)).get("ok") is True
            if body.get("kind")=="media":
                info = {k:v for k,v in body.items() if k!="kind"}
                result = await send("media-input",info)
                base = "media-input/"+key
                digest = hashlib.sha256()
                pos = 0
                offset = info["size"] if result.get("accepted") else result["offset"]
                if not 0 <= offset <= info["size"] or (offset != info["size"] and offset % CHUNK):
                    raise HTTPException(409, "续传偏移无效")
                while pos < info["size"]:
                    block = self.read(db,key,pos)
                    if pos == offset and result.get("prefix") != digest.hexdigest():
                        raise HTTPException(409, "云端续传前缀不同")
                    if pos >= offset:
                        ack = await send(f"{base}/chunk?offset={pos}&digest="+hashlib.sha256(block).hexdigest(),block)
                        if ack.get("offset")!=pos+len(block):
                            raise HTTPException(409,"分块回执不一致")
                    digest.update(block)
                    pos += len(block)
                if not result.get("accepted"):
                    if offset == pos and result.get("prefix")!=digest.hexdigest():
                        raise HTTPException(409, "云端附件校验失败")
                    result = await send(base+"/finish",{})
                return result.get("accepted") is True and result.get("digest")==digest.hexdigest()
            for field in ("picture","original"):
                if picture := body.get(field):
                    raw = self.read(db,picture)
                    if hashlib.sha256(raw).hexdigest()!=picture:
                        raise HTTPException(409,"图片校验失败")
                    ack = await send("pictures", {"data":base64.b64encode(raw).decode()})
                    if ack.get("picture")!=picture:
                        raise HTTPException(409,"云端图片编号不符")
        return await self.queue._post(runtime, body)
