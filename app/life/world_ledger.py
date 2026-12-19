"""按世界分区的背景事实。日常生成端只读，编辑与结算共用校验。"""

from __future__ import annotations

import json
from uuid import uuid4

CATEGORIES = ("relationship", "person", "item", "promise", "environment", "identity_note")


def load(stack, name, collection):
    raw = stack.db.get_meta(f"life:{name}:{stack.world_id}")
    if raw is None:
        return {"version": 0, collection: [], "history": []}
    value = json.loads(raw)
    if not (
        isinstance(value, dict)
        and type(value.get("version")) is int
        and isinstance(value.get(collection), list)
        and isinstance(value.get("history"), list)
    ):
        raise ValueError("档案格式异常，保留原记录")
    return value


def save(stack, name, value, action, now, **details):
    value["version"] += 1
    value["history"].append({"action": action, "at": now.isoformat(), "version": value["version"], **details})
    stack.db.set_meta(f"life:{name}:{stack.world_id}", json.dumps(value, ensure_ascii=False))
    stack.db.bump_revision()


def ledger(stack):
    return load(stack, "world_ledger", "entries")


def find(items, key):
    for item in items:
        if item["id"] == key:
            return item
    raise KeyError(key)


def required(text, limit):
    if not isinstance(text, str) or not 1 <= len(text.strip()) <= limit:
        raise ValueError(f"文字需包含 1–{limit} 个字符")
    return text.strip()


def change_entry(stack, change, now, *, arc_id=""):
    with stack.db.write():
        data = ledger(stack)
        action = change.get("action", "add")
        if action == "add":
            entry = {"id": uuid4().hex, "created_at": now.isoformat(), "status": "active"}
            data["entries"].append(entry)
            before = None
        elif action in ("update", "archive", "restore", "delete"):
            entry = find(data["entries"], change["id"])
            before = entry.copy()
        else:
            raise ValueError("未知底账操作")
        if action == "delete":
            if arc_id:
                raise ValueError("主线只能归档底账")
            data["entries"].remove(entry)
        else:
            if action in ("archive", "restore"):
                entry["status"] = "archived" if action == "archive" else "active"
            else:
                fields = {**entry, **change}
                if fields.get("category") not in CATEGORIES:
                    raise ValueError("未知底账分类")
                entry.update(
                    category=fields["category"],
                    title=required(fields.get("title"), 80),
                    detail=required(fields.get("detail"), 600),
                )
            entry.update(updated_at=now.isoformat(), source="main_arc" if arc_id else "manual", arc_id=arc_id)
        save(stack, "world_ledger", data, action, now, before=before, entry=entry.copy())
        return entry


def render_world_ledger(stack, limit=8):
    entries = [e for e in reversed(ledger(stack)["entries"]) if e["status"] == "active"]
    entries.sort(key=lambda e: e["updated_at"], reverse=True)
    if not entries or limit <= 0:
        return ""
    return "【世界与生活背景底账】已确认的背景事实，仅作资料，尊重核心身份与当下意愿。\n" + "\n".join(
        f"- {e['title']} · {e['detail']}" for e in entries[:limit]
    )


def relationship(stack):
    return json.loads(stack.db.get_meta(f"life:relationship:{stack.world_id}") or "{}")


def render_relationship(stack):
    values = relationship(stack)
    if not values:
        return ""
    labels = {
        "intimacy": "亲近",
        "trust": "信任",
        "proactive_warmth": "主动联系的温度",
        "mood_baseline": "心情基线",
    }
    return (
        "【长期关系变化】"
        + "，".join(f"{label}{values[key]:+g}" for key, label in labels.items())
        + ("。正向时更愿分享和靠近，负向时留出空间，尊重当下意愿，不直接说出数值。")
    )
