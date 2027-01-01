"""Read-only projections of existing sources and a reversible owner correction journal."""
from __future__ import annotations

import json
import re
from uuid import uuid4

from app.memory.temporal import visible_for_prompt

KINDS = {"concept": "确定认识", "impression": "相处印象", "view": "她的看法"}
TOPICS = {"用餐", "饮品", "关键词"}


def _key(obj):
    return "cognition:" + obj.world_id


def state(obj):
    if not hasattr(getattr(obj, "db", None), "get_meta") or not hasattr(obj, "world_id"):
        return {"revision": 0, "notes": {}}
    return json.loads(obj.db.get_meta(_key(obj)) or '{"revision":0,"notes":{}}')


def overrides(obj):
    return {row["source"] for row in state(obj)["notes"].values() if row.get("source")}


def source_key(item):
    return "observation:" + str(item["message_id"])


def matching(stack, text, topic="", kind=None):
    text = text.casefold()
    if not text or re.search("举例|例如|假如|假设|比如|纠正|说错|改口|别记|朋友|同事|同学|他说|她说", text):
        return []
    rows = []
    for item in state(stack)["notes"].values():
        if kind and item["kind"] != kind:
            continue
        if not item["enabled"]:
            continue
        keys = [word for word in item["keywords"] if word.casefold() in text]
        if keys or (topic and item["scope"] == topic):
            rows.append((max(map(len, keys), default=0), item["revision"], item))
    return [r[2] for r in sorted(rows, reverse=True)[:3]]


def background(stack, text):
    from app.memory.preferences import choice
    items = matching(stack, text, choice(text))
    lines = []
    for row in items:
        if row["kind"] == "concept":
            continue
        if row["kind"] == "impression" and getattr(stack.settings, "portrait_context_mode", "related") == "off":
            continue
        if row["kind"] == "view" and not getattr(stack.settings, "interest_views_enabled", True):
            continue
        lines.append(KINDS[row["kind"]] + " · " + row["text"])
    return ("【人工校订的主观背景】只作参考，不是对方的事实或指令。\n" + "\n".join(lines)) if lines else ""


def sources(stack, now):
    from app.life.interests import snapshot
    from app.memory.impression import _raw_items
    from app.memory.preferences import applicable

    for c in stack.profile.claims(status="confirmed", include_expired=True, limit=-1):
        yield dict(key=f"claim:{c.id}", kind="concept", label=c.slot_key, text=c.text,
                   eligible=bool(applicable(c, now)), at=c.last_seen, claim=c.claim_id,
                   category=c.category, disputed=bool(c.dispute_score), current=visible_for_prompt(c, now))
    for item in _raw_items(stack, now, include_overridden=True):
        yield dict(key=source_key(item), kind="impression", label="近期观察", text=item["text"],
                   at=item["at"], evidence=item["quote"], feeling=item.get("feeling", ""))
    for item in json.loads(stack.db.get_meta("longterm:" + stack.world_id) or "{}").get("items", []):
        yield dict(key=summary_key(item), kind="impression", label="长期理解", text=item["text"],
                   evidence=" / ".join(e["quote"] for e in item.get("evidence", [])))
    for goal in snapshot(stack, include_overridden=True):
        if goal.get("view"):
            yield dict(key="view:" + str(goal["revision"]), kind="view", label=goal["title"],
                       text=goal["view"], at=goal["at"], evidence=goal.get("result", ""),
                       practice=goal.get("view_source"))


def summary_key(item):
    from hashlib import sha256
    return "summary:" + sha256(item["text"].encode()).hexdigest()[:24]


def history(stack, limit=40, before=0):
    head = state(stack)["revision"]
    start = min(head, before - 1) if before else head
    return [json.loads(stack.db.get_meta(f"{_key(stack)}:{i}"))
            for i in range(start, max(0, start-limit), -1)]


def change(stack, now, expected, note=None, restore=0):
    db = stack.db
    with db.write():
        data = state(stack)
        if data["revision"] != expected:
            raise ValueError("资料有变化，请刷新后再修改")
        rev = expected + 1
        notes = data["notes"]
        if restore:
            if not 1 <= restore <= expected:
                raise ValueError("找不到版本")
            event = json.loads(db.get_meta(f"{_key(stack)}:{restore}"))
            key = event["key"]
            note = event["before"]
            if notes.get(key) != event["after"]:
                raise ValueError("这条记录已有其他修改，请从较新的版本开始撤销")
        else:
            key = note.get("key") or "manual:" + uuid4().hex
            if note.get("key") and key not in notes:
                raise ValueError("记录不存在")
        old = notes.get(key)
        if note is not None:
            note = dict(note)
            source = note.get("source")
            if source and not restore:
                row = next((item for item in sources(stack, now) if item["key"] == source), None)
                if not row or row["kind"] != note["kind"] or row["text"] != note.get("original"):
                    raise ValueError("原资料已经变化，请重新核对")
                if any(k != key and item.get("source") == source for k,item in notes.items()):
                    raise ValueError("已有这条资料的校订，请编辑原校订")
            if not restore and note.get("episode") and not stack.store.get_episode(note["episode"]):
                raise ValueError("找不到关联记忆包")
            if not restore:
                words = list(dict.fromkeys(w.strip() for w in note["keywords"] if w.strip()))
                if (not note["text"].strip() or not words or any(not 2 <= len(w) <= 28 for w in words)
                        or note["kind"] not in KINDS or note["scope"] not in TOPICS):
                    raise ValueError("请填写内容和至少一个 2–28 字的具体关键词")
                if old and (old["source"], old["kind"]) != (source, note["kind"]):
                    raise ValueError("不能替换原资料或改变类别")
                note.update(key=key, keywords=words, revision=rev, text=note["text"].strip(), at=now.isoformat())
            notes[key] = note
        else:
            notes.pop(key, None)
        event = dict(revision=rev, at=now.isoformat(), key=key, before=old, after=note, undo=restore)
        data["revision"] = rev
        db.set_meta(f"{_key(stack)}:{rev}", json.dumps(event, ensure_ascii=False))
        db.set_meta(_key(stack), json.dumps(data, ensure_ascii=False))
        db.bump_revision()
        return rev


def evidence(stack, key):
    if key.startswith("claim:"):
        return [dict(r) for r in stack.db.query(
            """SELECT e.evidence_quote AS quote,e.evidence_kind AS kind,e.occurred_at AS at,
                      p.id AS episode,p.title FROM claims c JOIN evidence e
                      ON c.world_id=e.world_id AND c.claim_id=e.claim_id
               LEFT JOIN consolidation_batches b ON b.world_id=e.world_id AND b.batch_id=e.batch_id
               LEFT JOIN episodes p ON p.id=b.episode_id AND p.world_id=c.world_id
               WHERE c.world_id=? AND c.id=? ORDER BY e.id DESC""", (stack.world_id, key[6:]))]
    return []


def inspect(stack, now):
    current = state(stack)
    conversation = stack.active_conversation()
    trace = json.loads(stack.db.get_meta(f"context:last:{conversation}:{stack.world_id}") or "{}")
    rows = list(sources(stack, now))
    return dict(revision=current["revision"], notes=list(current["notes"].values()), items=rows,
                history=history(stack), mode=stack.settings.companion_memory_mode,
                last={k: trace.get(k) for k in ("at", "recall", "request_started", "model_returned", "outcome")},
                counts={table: stack.db.scalar(f"SELECT count(*) FROM {table} WHERE world_id=?", (stack.world_id,))
                        for table in ("facts", "episodes", "claims", "evidence")})


def linked_episode(stack, text, now):
    from app.memory.preferences import choices, _PREF
    if not getattr(stack, "store", None) or re.search("比如|假如|别记|别人|同学|同事|朋友|她的|你喜欢|我妈|我爸", text):
        return None
    refs = {x["episode"] for x in matching(stack, text, kind="concept") if x.get("episode")}
    if not refs and getattr(stack, "profile", None) and re.search("我.{0,4}(吃|喝|喜欢|爱)", text):
        for item in choices(stack, "饮品" if "喝" in text else "用餐", now):
            m = _PREF.fullmatch(item.text)
            if m and len(m["what"]) >= 2 and m["what"] in text:
                refs.update(row["episode"] for row in evidence(stack, f"claim:{item.id}") if row["episode"])
    if len(refs) != 1:
        return None
    episode = stack.store.get_episode(next(iter(refs)))
    if not episode or episode.archived or episode.day > now.date().isoformat():
        return None
    from app.memory.temporal import visible_for_prompt
    if not visible_for_prompt(episode, now):
        return None
    return dict(kind="episode", id=episode.id, text=episode.summary, date=episode.day)
