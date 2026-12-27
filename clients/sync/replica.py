"""Consistent memory snapshots, resumable by content hash. Only export explicitly portable files."""
import hashlib
import json
import os
import sqlite3
import tempfile
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path

CHUNK = 1024 * 1024
PORTABLE_DIRS = ("archives", "stickers", "media", "video")
PORTABLE_FILES = ("owner-binding.json", "routine_schedule.json", "companion-stage.html")

def digest(data):
    return hashlib.sha256(data).hexdigest()

def stable(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()

def clone_db(source, destination):
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as src, closing(sqlite3.connect(destination)) as dst:
        src.backup(dst)
        dst.execute("PRAGMA journal_mode=DELETE")
        if dst.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("记忆快照校验失败")

def project_mobile_snapshot(conn):
    if "meta_json" in {row[1] for row in conn.execute("PRAGMA table_info(messages)")}:
        conn.execute("""UPDATE messages SET meta_json=json_remove(meta_json,'$.character_impression')
                        WHERE meta_json LIKE '%"character_impression"%' AND json_valid(meta_json)""")
    for table, projection in (("facts", "archived=1"), ("claims", "status='superseded'")):
        cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if "expires_at" not in cols:
            continue
        tests = [f"{key}<=unixepoch()" for key in ("expires_at", "valid_until") if key in cols]
        if "retracted_at" in cols:
            tests.append("retracted_at IS NOT NULL")
        if "superseded_by" in cols:
            tests.append("coalesce(superseded_by,'')<>''")
        if "valid_from" in cols:
            tests.append("valid_from>unixepoch()")
        if table == "claims" and {"recorded_at", "category", "slot_key", "text"} <= cols:
            from app.memory.temporal import epoch, legacy_bounds

            now = epoch()
            for key, slot, text, recorded in conn.execute(
                "SELECT id,slot_key,text,recorded_at FROM claims WHERE category='recent' AND expires_at IS NULL AND recorded_at IS NOT NULL AND status IN ('confirmed','candidate')"
            ):
                bounds = legacy_bounds(
                    dict(category="recent", slot_key=slot, text=text, recorded_at=recorded)
                )
                if bounds["expires_at"] <= now:
                    conn.execute("UPDATE claims SET status='superseded' WHERE id=?", (key,))
        guard = "status IN ('confirmed','candidate') AND " if table == "claims" else ""
        conn.execute(f"UPDATE {table} SET {projection} WHERE {guard}(" + " OR ".join(tests) + ")")
    conn.execute("DROP TABLE IF EXISTS working_memory_cards")
    conn.execute("DROP TABLE IF EXISTS latent_concerns")
    conn.execute("DROP TABLE IF EXISTS persona_feedback")
    for suffix in ("revisions", "batches", "sources", "entities", "edges"):
        conn.execute(f"DROP TABLE IF EXISTS memory_{suffix}")


def manifest(data, chunks, runtime=None):
    chunks.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=chunks.parent) as scratch:
        snap = Path(scratch) / "mutsumi.db"
        clone_db(data / "mutsumi.db", snap)
        # Settings can hold vendor credentials. Never replicate arbitrary local configuration.
        with closing(sqlite3.connect(snap)) as conn:
            expires={}
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name='media_originals'").fetchone():
                expires={"media/shared-originals/"+key:at for key,at in conn.execute("SELECT digest,expires FROM media_originals")}
            conn.execute("PRAGMA secure_delete=ON")
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name='settings'").fetchone():
                from app.config import CONFIG_SECTIONS
                public = ["config."+field.key for section in CONFIG_SECTIONS
                          if section.key in {"persona","pacing","proactive","vision","models"}
                          for field in section.fields if not field.secret and not any(word in field.key for word in
                          ("url","path","dir","command","token_secret","credential","cookie","proxy"))]
                conn.execute("DELETE FROM settings WHERE key NOT IN ("+",".join("?" for _ in public)+")",public)
            project_mobile_snapshot(conn)
            conn.commit()
            conn.execute("VACUUM")
        files = {"mutsumi.db": snap}
        if runtime:
            profile=Path(scratch)/"runtime.json"
            profile.write_bytes(stable(runtime))
            files["runtime.json"]=profile
        for name in PORTABLE_FILES:
            if (data / name).is_file():
                files[name] = data / name
        for folder in PORTABLE_DIRS:
            for path in (data / folder).rglob("*"):
                if path.is_file() and path.suffix!=".part" and path.resolve().is_relative_to(data.resolve()):
                    files[path.relative_to(data).as_posix()] = path
        entries = {}
        for name, path in sorted(files.items()):
            if name.startswith("media/shared-originals/") and expires.get(name,0)<=time.time():
                continue
            parts = []
            size = 0
            with path.open("rb") as stream:
                while block := stream.read(CHUNK):
                    key = digest(block)
                    target = chunks / key
                    if not target.exists():
                        tmp = target.with_suffix(".part")
                        tmp.write_bytes(block)
                        os.replace(tmp, target)
                    parts.append(key)
                    size += len(block)
            entries[name] = {"parts": parts, "size": size}
            if name in expires:
                entries[name]["expires"]=int(expires[name])
        return {"files": entries, "id": digest(stable(entries))}

def import_phone_history(data, events):
    """Replay immutable mobile turns into the bound memory before granting the PC write authority."""
    if not events:
        return
    pin=json.loads((data/"owner-binding.json").read_text("utf8"))
    with closing(sqlite3.connect(data/"mutsumi.db",timeout=10)) as conn, conn:
        conn.execute("CREATE TABLE IF NOT EXISTS companion_imports(id TEXT PRIMARY KEY, content_hash TEXT NOT NULL)")
        has_contact_chain = conn.execute("SELECT 1 FROM sqlite_master WHERE name='contact_chain'").fetchone()
        changed=False
        for e in events:
            if e["state"]!="done":
                continue
            b=e["body"]
            recorded = b.get("scene")
            if b["role"] == "assistant" and recorded not in ("remote", "together"):
                recorded = b.get("presence")
            if b["role"] not in ("user","assistant") or recorded not in ("remote","together") or not isinstance(b["text"],str):
                raise ValueError("手机会话格式无效")
            key=digest(stable(b))
            old=conn.execute("SELECT content_hash FROM companion_imports WHERE id=?",(e["id"],)).fetchone()
            if old:
                if old[0]!=key:
                    raise ValueError("已同步的消息内容不同")
                continue
            at=int(b["at"])
            proactive = b["role"] == "assistant" and b.get("source") == "mobile_contact"
            routine = b["role"] == "assistant" and b.get("source") == "recurring_agreement"
            routine_meta = {k: b[k] for k in ("source", "routine", "routine_day")} if routine else {}
            cue = b.get("cue")
            action = cue.get("action") if isinstance(cue, dict) else None
            action_meta = {"action": action} if isinstance(action, str) and b["role"] == "assistant" else {}
            if b["role"] == "assistant" and (proactive or e["id"].startswith("reply-")) and "character_impression" in e:
                from app.memory.experience import clean

                note = clean(e["character_impression"])
                if note and len(note) <= 500:
                    action_meta.update(character_impression=note, delivery_status="confirmed")
            text = b["text"]
            if proactive:
                quiet = not text and bool(action_meta.get("action")) and not b.get("picture")
                action_meta["expects_reply"] = not quiet and b.get("expects_reply") is not False
                if quiet:
                    text = f"（{action}）"
                    action_meta["contact_form"] = "action"
            v = b.get("visual")
            if b["role"] == "assistant" and isinstance(v, dict) and v.get("key") == b.get("picture") and b.get("picture"):
                kind = "gesture" if recorded == "together" and v.get("kind") == "gesture" else "sticker"
                visual = {"key": b["picture"], "kind": kind, "mode": "intent" if v.get("mode") == "intent" else "exact",
                          "tag": str(v.get("tag", ""))[:120], "description": " ".join(str(v.get("description", "")).split())[:100]}
                label = "同处动作神态示意" if kind == "gesture" else "发送表情包"
                text = (text + f"\n〔{label}：{visual['description']}〕").strip()
                action_meta.update(visual=visual, actual_channel="sticker", event_id=e["id"], delivery_status="confirmed")
                prefix = "visual44:" + pin["world_id"] + ":"
                def read_visual(name, default, prefix=prefix):
                    row = conn.execute("SELECT value FROM meta WHERE key=?", (prefix + name,)).fetchone()
                    return json.loads(row[0]) if row else default
                counts = read_visual("counts", {})
                for name in ("confirmed", visual["mode"] + "_confirmed"):
                    counts[name] = counts.get(name, 0) + 1
                history = [{"event":e["id"], "key":visual["key"], "mode":visual["mode"], "tag":visual["tag"],
                            "status":"confirmed", "scene":recorded, "at":at, "query":str(v.get("query",""))[:120],
                            "reason":"手机接管期间发送"}, *read_visual("history", [])][:120]
                for name, value in (("counts",counts),("history",history)):
                    conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)",
                                 (prefix+name, json.dumps(value, ensure_ascii=False)))
            association = b.get("association_id")
            association_meta = {"association_id": association} if b["role"] == "assistant" and type(association) is int and association > 0 else {}
            anchors = b.get("memory_anchor_ids")
            if b["role"] == "assistant" and isinstance(anchors, list):
                association_meta["memory_anchor_ids"] = [i for i in anchors[:3] if type(i) is int and i > 0]
            conn.execute("INSERT INTO messages(world_id,conversation_id,role,content,iso,epoch,is_proactive,meta_json) VALUES(?,?,?,?,?,?,?,?)",
                         (pin["world_id"],f"private:{pin['peer_id']}",b["role"],text,
                          datetime.fromtimestamp(at).astimezone().isoformat(),at,int(proactive or routine),
                          json.dumps({"client_id":e["id"],"scene":recorded,"source":"android",**association_meta,**routine_meta,**action_meta,
                                      **{k:b[k] for k in ("picture","original") if k in b}})))
            conn.execute("INSERT INTO companion_imports VALUES(?,?)",(e["id"],key))
            if routine:
                marker = f"routine:{pin['world_id']}:{b['routine']}:{b['routine_day']}"
                conn.execute("INSERT OR IGNORE INTO meta(key,value) VALUES(?,'sent')", (marker,))
            if has_contact_chain and proactive:
                conn.execute("UPDATE contact_chain SET last_sent=MAX(last_sent,?),next_at=MAX(next_at,?),"
                             "unanswered=unanswered+?,lease='',lease_until=0,version=version+1"
                             " WHERE world_id=? AND conversation_id=?",
                             (at, at, int(action_meta["expects_reply"]), pin["world_id"], f"private:{pin['peer_id']}"))
            changed=True
        if changed:
            conn.execute("INSERT INTO meta(key,value) VALUES('memory_revision','1') ON CONFLICT(key) DO UPDATE SET value=CAST(value AS INTEGER)+1")
