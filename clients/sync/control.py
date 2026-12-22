"""Durable single-writer handoff and immutable input identities for a paired installation."""
import json
import secrets
import sqlite3
import threading
import time
from contextlib import closing, contextmanager


class Conflict(ValueError):
    pass

class Control:
    def __init__(self, file):
        self.file = file
        self.lock = threading.RLock()
        with self.transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS control(slot INTEGER PRIMARY KEY CHECK(slot=1), owner TEXT, epoch INTEGER, phase TEXT, target TEXT, proof TEXT, snapshot TEXT)")
            db.execute("INSERT OR IGNORE INTO control(slot,owner,epoch,phase,target,proof,snapshot) VALUES(1,'pc',0,'ready','','','')")
            if "reconcile_from_epoch" not in {col["name"] for col in db.execute("PRAGMA table_info(control)")}:
                db.execute("ALTER TABLE control ADD COLUMN reconcile_from_epoch INTEGER")
            db.execute("CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY, id TEXT UNIQUE, body TEXT NOT NULL, state TEXT NOT NULL, received_at REAL NOT NULL DEFAULT 0)")
            if "received_at" not in {col["name"] for col in db.execute("PRAGMA table_info(events)")}:
                db.execute("ALTER TABLE events ADD COLUMN received_at REAL NOT NULL DEFAULT 0")
            db.execute("CREATE TABLE IF NOT EXISTS peers(token TEXT PRIMARY KEY, name TEXT NOT NULL)")
            peer_columns = {col["name"] for col in db.execute("PRAGMA table_info(peers)")}
            for name, definition in (
                ("device_id", "TEXT NOT NULL DEFAULT ''"),
                ("role", "TEXT NOT NULL DEFAULT 'client'"),
                ("created_at", "INTEGER NOT NULL DEFAULT 0"),
                ("last_seen", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if name not in peer_columns:
                    db.execute(f"ALTER TABLE peers ADD COLUMN {name} {definition}")
            db.execute("UPDATE peers SET device_id=substr(token,1,12) WHERE device_id=''")
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS peers_device_id ON peers(device_id)")
            db.execute("CREATE TABLE IF NOT EXISTS event_changes(cursor INTEGER PRIMARY KEY,id TEXT NOT NULL)")
            if not db.execute("SELECT 1 FROM event_changes LIMIT 1").fetchone():
                db.execute("INSERT INTO event_changes(cursor,id) SELECT seq,id FROM events")
            db.execute("CREATE TRIGGER IF NOT EXISTS event_added AFTER INSERT ON events BEGIN INSERT INTO event_changes(id) VALUES(new.id); END")
            db.execute("CREATE TRIGGER IF NOT EXISTS event_changed AFTER UPDATE OF state ON events WHEN new.state!=old.state BEGIN INSERT INTO event_changes(id) VALUES(new.id); END")
    @contextmanager
    def transaction(self):
        with self.lock, closing(sqlite3.connect(self.file, timeout=15)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            with db:
                yield db
    def status(self):
        with self.transaction() as db:
            return dict(db.execute("SELECT * FROM control").fetchone())
    def force_pc_takeover(self) -> dict:
        with self.transaction() as db:
            db.execute(
                "UPDATE control SET owner='pc',epoch=epoch+1,phase='ready',target='',proof='',snapshot='',"
                "reconcile_from_epoch=epoch WHERE slot=1"
            )
            return dict(db.execute("SELECT * FROM control WHERE slot=1").fetchone())
    def cancel_pc_handoff(self) -> bool:
        with self.transaction() as db:
            owner = db.execute("SELECT owner FROM control WHERE slot=1").fetchone()[0]
            if owner != "pc":
                raise Conflict("手机当前持有总控")
            return bool(db.execute(
                "UPDATE control SET phase='ready',target='',proof='',snapshot='' WHERE slot=1 AND phase!='ready'"
            ).rowcount)
    def freeze(self,target):
        with self.transaction() as db:
            row=db.execute("SELECT phase,target FROM control").fetchone()
            if row["phase"]=="ready":
                db.execute("UPDATE control SET phase='draining',target=?",(target,))
            else:
                target=row["target"]
            running=db.execute("SELECT 1 FROM events WHERE state='running' LIMIT 1").fetchone()
        if running:
            raise Conflict("已暂停接收新任务，等待正在处理的消息完成")
        return target
    def begin(self, target, snapshot, *, refresh_snapshot=False):
        with self.transaction() as db:
            row = db.execute("SELECT * FROM control").fetchone()
            if row["phase"] == "sync":
                if (target, snapshot) == (row["target"],row["snapshot"]):
                    return row["proof"]
                if not refresh_snapshot or target != row["target"]:
                    raise Conflict("已有交接进行中")
            if db.execute("SELECT 1 FROM events WHERE state='running'").fetchone():
                raise Conflict("正在处理本轮消息，完成后再同步")
            proof = secrets.token_hex(24)
            db.execute("UPDATE control SET phase='sync',target=?,proof=?,snapshot=?", (target,proof,snapshot))
            return proof
    def complete(self, proof, snapshot, returned=()):
        with self.transaction() as db:
            row = db.execute("SELECT * FROM control").fetchone()
            if not proof or (row["proof"],row["snapshot"]) != (proof,snapshot):
                raise Conflict("凭据或快照版本不符")
            if row["phase"] == "ready":
                return row["epoch"]
            for event in returned:
                self.append_in(db, event["id"],event["body"], event["state"])
            epoch = row["epoch"] + 1
            db.execute("UPDATE control SET owner=target,epoch=?,phase='ready'", (epoch,))
            return epoch
    @staticmethod
    def append_in(db, ident, body, state):
        encoded = json.dumps(body, ensure_ascii=False, sort_keys=True)
        row=db.execute("SELECT body,state FROM events WHERE id=?", (ident,)).fetchone()
        if row:
            if row["body"] != encoded:
                raise Conflict("同一输入编号对应不同内容")
            if state=="done" and row["state"]=="queued":
                db.execute("UPDATE events SET state='done' WHERE id=?", (ident,))
            return False
        db.execute("INSERT INTO events(id,body,state,received_at) VALUES(?,?,?,?)",
                   (ident, encoded, state, time.time()))
        return True
    def enqueue(self, ident, body):
        with self.transaction() as db:
            return self.append_in(db,ident,body,"queued")
    def claim(self):
        with self.transaction() as db:
            control=db.execute("SELECT * FROM control").fetchone()
            if control["owner"]!="pc" or control["phase"]!="ready":
                return None
            row=db.execute("SELECT * FROM events WHERE state='queued' ORDER BY seq LIMIT 1").fetchone()
            if not row:
                return None
            db.execute("UPDATE events SET state='running' WHERE id=?", (row["id"],))
            return row["id"],json.loads(row["body"])
    def claim_batch(
        self, debounce_seconds: float = 0.0, *, now: float | None = None,
        max_wait: float | None = None, instant_ptt: bool = False,
    ) -> list[tuple[str, dict]] | None:
        with self.transaction() as db:
            control = db.execute("SELECT owner,phase FROM control").fetchone()
            if (control["owner"], control["phase"]) != ("pc", "ready"):
                return None
            items = []
            received = []
            for row in db.execute("SELECT id,body,received_at FROM events WHERE state='queued' ORDER BY seq"):
                body = json.loads(row["body"])
                if items and (body.get("interaction") or items[0][1].get("interaction")):
                    break
                if items and (body.get("scene", "remote") != items[0][1].get("scene", "remote")
                              or body.get("source", "companion") != items[0][1].get("source", "companion")):
                    break
                items.append((row["id"], body))
                received.append(row["received_at"] or body.get("at", 0))
            if not items:
                return None
            # Preserve queue order and handshake gate. Only a ready microphone batch skips typing delay.
            if debounce_seconds > 0 and not items[0][1].get("interaction") and not (instant_ptt and items[0][1].get("source") == "companion_ptt"):
                now = time.time() if now is None else now
                if max_wait is None:
                    max_wait = max(debounce_seconds * 2.5, debounce_seconds + 15.0)
                if now - max(received) < debounce_seconds and now - min(received) < max_wait:
                    return None
            db.executemany("UPDATE events SET state='running' WHERE id=?", [(ident,) for ident, _ in items])
            return items

    def finish(self, ident, body):
        with self.transaction() as db:
            if db.execute("UPDATE events SET state='done' WHERE id=? AND state='running'",(ident,)).rowcount!=1:
                raise Conflict("消息处理状态已变化")
            self.append_in(db,"reply-"+ident,body,"done")
    def feed(self, after=0):
        with self.transaction() as db:
            return [dict(r,body=json.loads(r["body"])) for r in db.execute(
                "SELECT c.cursor AS seq,e.id,e.body,e.state FROM event_changes c JOIN events e USING(id) "
                "WHERE c.cursor>? ORDER BY c.cursor LIMIT 200",(after,))]

    def tail(self, limit: int) -> dict:
        # Read the messages and their change watermark in the same snapshot.
        with self.transaction() as db:
            cursor = db.execute("SELECT COALESCE(MAX(cursor), 0) FROM event_changes").fetchone()[0]
            rows = db.execute("SELECT seq,id,body,state FROM events ORDER BY seq DESC LIMIT ?", (limit,)).fetchall()
        return {"events": [dict(row, body=json.loads(row["body"])) for row in reversed(rows)], "cursor": cursor}
