"""通过同一个事件表回传执行结果。公共投影只包含有限的状态值。"""
import json
from datetime import datetime, timedelta


def record(db, key, kind, at, *, tone="", channel=""):
    if tone not in {"", "安静一些", "轻快一些", "语气稍紧"} or channel not in {"", "voice", "text", "sticker"}:
        raise ValueError("未知的角色状态值")
    with db.write():
        details = {"channel": channel}
        if tone:
            details.update(tone=tone, until=(at + timedelta(minutes=30)).isoformat())
        inserted = db.execute(
            "INSERT OR IGNORE INTO life_events(at,kind,note,shareable,shared,created_at,event_key,details_json)"
            " VALUES(?,?,?,0,0,?,?,?)",
            (at.isoformat(), kind, kind, at.isoformat(), key, json.dumps(details, ensure_ascii=False)))
        if inserted.rowcount and tone:
            db.set_meta("role:tone", json.dumps({"at": at.isoformat(), **details}, ensure_ascii=False))


def outward_tone(db, now):
    item = json.loads(db.get_meta("role:tone") or "{}")
    if item and datetime.fromisoformat(item["at"]) <= now < datetime.fromisoformat(item["until"]):
        return item["tone"]
    return ""
