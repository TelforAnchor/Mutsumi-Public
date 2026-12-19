"""Keep one application-owned copy per recording. Notes outlive the underlying bytes."""
import hashlib
import os
import re
import tempfile
import threading
import time
from pathlib import Path

from app.memory.db import Database

KEEP_SECONDS=15*86400
_guard=threading.RLock()

class MediaOriginals:
    def __init__(self,db:Database):
        self.db=db
        self.root=Path(db.path).parent/"media"/"shared-originals"
        db.execute("CREATE TABLE IF NOT EXISTS media_originals(digest TEXT PRIMARY KEY,kind TEXT NOT NULL,expires REAL NOT NULL)")
    def store(self,path,kind,*,now=None):
        now=time.time() if now is None else now
        self.root.mkdir(parents=True,exist_ok=True)
        h=hashlib.sha256()
        with tempfile.NamedTemporaryFile(dir=self.root,suffix=".part",delete=False) as dest:
            stage=Path(dest.name)
            try:
                with Path(path).open("rb") as source:
                    while chunk:=source.read(1024*1024):
                        h.update(chunk)
                        dest.write(chunk)
                dest.flush()
                os.fsync(dest.fileno())
            except BaseException:
                dest.close()
                stage.unlink(missing_ok=True)
                raise
        key=h.hexdigest()
        try:
            with _guard,self.db.write():
                target=self.root/key
                if not target.exists():
                    stage.replace(target)
                self.db.execute("INSERT INTO media_originals VALUES(?,?,?) ON CONFLICT(digest) DO UPDATE SET "
                                "expires=max(expires,excluded.expires),kind=CASE WHEN excluded.kind='speech' THEN 'speech' ELSE kind END",
                                (key,kind,now+KEEP_SECONDS))
        finally:
            stage.unlink(missing_ok=True)
        return key
    def get(self,key,*,now=None,kind=None):
        if not isinstance(key,str) or not re.fullmatch("[0-9a-f]{64}",key):
            return None
        now=time.time() if now is None else now
        with _guard:
            row=self.db.query_one("SELECT expires,kind FROM media_originals WHERE digest=?",(key,))
            path=self.root/key
            return path if row and row["expires"]>now and (kind is None or row["kind"]==kind) and path.is_file() else None
    def renew(self,key):
        with _guard,self.db.write():
            if self.get(key):
                self.db.execute("UPDATE media_originals SET expires=max(expires,?) WHERE digest=?",(time.time()+KEEP_SECONDS,key))

    def prune(self,*,now=None):
        now=time.time() if now is None else now
        with _guard,self.db.write():
            rows=self.db.query("SELECT digest FROM media_originals WHERE expires<=?",(now,))
            for row in rows:
                key=row["digest"]
                if re.fullmatch("[0-9a-f]{64}",key):
                    (self.root/key).unlink(missing_ok=True)
                self.db.execute("DELETE FROM media_originals WHERE digest=?",(key,))
            return len(rows)
