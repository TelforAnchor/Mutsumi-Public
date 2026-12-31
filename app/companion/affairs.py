"""Project daybook decisions onto their exact sources. Titles only suggest links in the console."""
import hashlib
import json
import re
from datetime import UTC, datetime

from app.life.plan_lifecycle import normalized_title


def changed(db, world):
    key = f"affair-version:{world}"
    db.set_meta(key, str(int(db.get_meta(key) or 0) + 1))


def source_token(conversation, source):
    return hashlib.sha256(f"{conversation}|{source}".encode()).hexdigest() if source else ""


def bind_message(db, world, conversation, external_id, mid, content):
    """Director tools run before the receipt is assigned a stored message number."""
    if not external_id:
        return
    key = f"daybook:{world}"
    token = source_token(conversation, f"inbox:{external_id}")
    raw = db.get_meta(key) or "[]"
    if token not in raw:
        return
    rows = json.loads(raw)
    dirty = False
    for item in rows:
        for source in item.get("sources", []):
            if (source.get("token") == token and source["quote"] in content and not source.get("id")):
                source["id"] = mid
                dirty = True
    if dirty:
        db.set_meta(key, json.dumps(rows, ensure_ascii=False))
        changed(db, world)


def source(stack, conversation, ref, quote):
    if not ref or str(ref) in {"0", "None", "inbox:0", "inbox:None", "inbox:"} or not quote.strip():
        return []
    row = dict(token=source_token(conversation, ref), quote=quote)
    if str(ref).isdigit():
        message = stack.db.query_one("SELECT content FROM messages WHERE id=? AND world_id=? "
                                     "AND conversation_id=? AND role='user'", (int(ref), stack.world_id, conversation))
        if message and quote in message["content"]:
            row["id"] = int(ref)
    return [row]


def same_quote(a, b):
    a, b = normalized_title(a), normalized_title(b)
    return bool(a and b and (a == b or (min(len(a), len(b)) >= 5 and (a in b or b in a))))


def projection(db, world):
    """Return covered sources and obsolete sources; a delivered reminder is not evidence of completion."""
    covered, retired = {}, {}
    for item in json.loads(db.get_meta(f"daybook:{world}") or "[]"):
        if item["status"] == "draft":
            continue
        for src in item.get("sources", []):
            if not src.get("id"):
                continue
            if item["status"] == "active":
                covered.setdefault(src["id"], []).append(src["quote"])
            if src.get("retired"):
                retired.setdefault(src["id"], []).append(src["quote"])
    return covered, retired


def contains(index, mid, quote):
    return any(same_quote(old, quote) for old in index.get(mid, ()))


def close_related(stack, item, now, reason):
    """Only the old revision is retired. Never consume an unrelated or newer concern."""
    from app.memory.compiler import close_concern

    db, world = stack.db, stack.world_id
    ids = {}
    for src in item.get("sources", []):
        src["retired"] = True
        if src.get("id"):
            ids.setdefault(src["id"], []).append(src["quote"])
    if ids:
        for c in db.query("SELECT id,evidence_ids_json,evidence_quotes_json FROM latent_concerns "
                          "WHERE world_id=? AND status IN ('active','mentioned','frozen')", (world,)):
            mids, quotes = json.loads(c["evidence_ids_json"]), json.loads(c["evidence_quotes_json"])
            if mids and quotes and contains(ids, mids[-1], quotes[-1]):
                close_concern(db, world, c["id"], "resolved", now, reason)
    if item.get("sources") and db.scalar("SELECT 1 FROM sqlite_master WHERE type='table' AND name='contact_followups'"):
        for f in db.query("SELECT operation_id,quote,id FROM contact_followups WHERE world_id=? AND status='pending' "
                          "AND operation_id LIKE 'matter:%'", (world,)):
            if any(f["operation_id"].startswith("matter:" + s["token"] + ":")
                   and normalized_title(f["quote"]) == normalized_title(s["quote"]) for s in item["sources"]):
                db.execute("UPDATE contact_followups SET status='closed',closed_reason=? WHERE id=? AND world_id=?",
                           (reason, f["id"], world))
    for link in item.get("links", []):
        if link.get("closed"):
            continue
        if link["kind"] == "care":
            current = db.query_one("SELECT observable_text,updated_at FROM latent_concerns WHERE id=? AND world_id=?",
                                   (link["id"], world))
            if not current or current["observable_text"] != link["label"] or current["updated_at"] != link["version"]:
                link["closed"] = "挂念已有新证据，未修改"
                continue
            close_concern(db, world, link["id"], "resolved", now, reason)
        elif link["kind"] == "followup":
            db.execute("UPDATE contact_followups SET status='closed',closed_reason=? "
                       "WHERE world_id=? AND id=? AND status='pending'", (reason, world, link["id"]))
        else:
            continue
        link["closed"] = reason


def proposals(stack, rows, now):
    """Preview only. Existing records never get merged based on a shared keyword."""
    from app.memory.compiler import _topic
    from app.proactive.contact import ensure_schema

    db, world = stack.db, stack.world_id
    ensure_schema(db)
    pool = [dict(kind="plan", id=r["id"], label=r["title"], version=r["revision"])
            for r in db.query("SELECT id,title,revision FROM plans WHERE world_id=? AND status='active'", (world,))]
    pool += [dict(kind="care", id=r["id"], label=r["observable_text"], version=r["updated_at"])
             for r in db.query("SELECT * FROM latent_concerns WHERE world_id=? AND status IN ('active','mentioned') "
                               "AND expires_at>?", (world, now.timestamp()))]
    pool += [dict(kind="followup", id=r["id"], label=r["topic"], version=r["at"])
             for r in db.query("SELECT id,topic,at FROM contact_followups WHERE world_id=? AND status='pending'", (world,))]
    pool += [dict(kind="reminder", id=t["reminder"], label=t["title"], version=t["revision"], at=t["at"])
             for t in rows if t["status"] == "active" and t["kind"] == "reminder" and t["repeat"] == "once"
             and t.get("reminder") and datetime.fromisoformat(t["at"]) > now]
    used = {(relation["kind"], relation["id"]) for item in rows for relation in item.get("links", []) if not relation.get("closed")}
    result = {}
    for item in rows:
        if item["status"] != "active" or item["repeat"] != "once" or item["kind"] != "todo":
            continue
        topic = _topic(item["title"])
        attached = {relation["kind"] for relation in item.get("links", []) if not relation.get("closed")}
        options = [p for p in pool if p["kind"] not in attached and (p["kind"], p["id"]) not in used
                   and (p["kind"] != "reminder" or item["at"])
                   and (same_quote(item["title"], p["label"]) or (topic and topic == _topic(p["label"])))]
        if options:
            result[item["id"]] = options
    return result


def link(stack, uid, revision, kind, target, version, detach, now):
    from app.companion import desk

    with stack.db.write():
        rows = desk.entries(stack)
        item = next((r for r in rows if r["id"] == uid and r["revision"] == revision and r["status"] == "active"), None)
        if not item:
            raise ValueError("事项已变化，请刷新")
        links = item.setdefault("links", [])
        if detach:
            old = next((relation for relation in links if relation["kind"] == kind and relation["id"] == target and not relation.get("closed")), None)
            if not old:
                raise ValueError("关联已变化")
            links.remove(old)
        else:
            choice = next((p for p in proposals(stack, rows, now).get(uid, [])
                           if p["kind"] == kind and p["id"] == target and p["version"] == version), None)
            if not choice:
                raise ValueError("来源已变化，请刷新后核对")
            if any(not relation.get("closed") and relation["kind"] == kind for relation in links):
                raise ValueError("同一待办每类只关联一条，请先核对现有来源")
            links.append(choice)
        item.update(revision=revision + 1, updated=now.isoformat())
        desk.save(stack, rows)
        return {"ok": True}


def sync_reminder(stack, rows, item, new_at, now):
    """An explicitly linked one-shot reminder keeps its lead time. Never move device alarms."""
    from app.companion import desk
    from app.life.plan_lifecycle import reminder_is_pending

    for link in item.get("links", []):
        if link.get("closed") or link["kind"] != "reminder":
            continue
        target = next((t for t in rows if t.get("reminder") == link["id"] and t["kind"] == "reminder"
                       and t["repeat"] == "once" and t["status"] == "active" and t["revision"] == link["version"]), None)
        if not target or not reminder_is_pending(stack.db, link["id"]):
            link["closed"] = "提醒已变化或已送达，未修改"
            continue
        old = stack.db.query_one("SELECT conversation_id FROM reminders WHERE world_id=? AND id=?",
                                 (stack.world_id, link["id"]))
        if not old:
            continue
        desk.release_reminder(stack, rows, target, now)
        target.update(revision=target["revision"] + 1, updated=now.isoformat())
        close_related(stack, target, now, "关联待办变更")
        if new_at is None:
            target.update(status="cancelled", settlement="随待办取消提醒")
            link["closed"] = "随待办取消"
        else:
            # Preserve the lead across offset changes and store the new configured-zone offset.
            lead = datetime.fromisoformat(item["at"]) - datetime.fromisoformat(target["at"])
            at = (new_at.astimezone(UTC) - lead).astimezone(new_at.tzinfo)
            if at <= now:
                raise ValueError("联动后的提醒时间已过，请先解除关联或另选时间")
            target["at"] = at.isoformat()
            desk._schedule(stack, target, old["conversation_id"], now)
            link.update(id=target["reminder"], version=target["revision"], at=target["at"])


def settle_plans(stack, item, status, now):
    from app.life.plans import update_plan

    for link in item.get("links", []):
        if link.get("closed") or link["kind"] != "plan":
            continue
        row = stack.db.query_one("SELECT status,title,revision FROM plans WHERE id=? AND world_id=?",
                                 (link["id"], stack.world_id))
        if (not row or row["status"] != "active" or row["title"] != link["label"]
                or row["revision"] != link["version"]):
            link["closed"] = "原计划已变化，未修改"
            continue
        update_plan(stack.db, link["id"], status=status, expected_revision=row["revision"],
                    source_ref="desk:" + item["id"], now=now)
        link["closed"] = "随待办结束"


def plan_ended(db, world, plan_id, status, now):
    """Called from the plan transaction, including explicit chat updates and Web."""
    from types import SimpleNamespace

    from app.companion import desk

    stack = SimpleNamespace(db=db, world_id=world)
    rows = desk.entries(stack)
    dirty = False
    for row in rows:
        if row["status"] != "active":
            continue
        for link in row.get("links", []):
            if link["kind"] == "plan" and link["id"] == plan_id and not link.get("closed"):
                plan = db.query_one("SELECT revision,title FROM plans WHERE world_id=? AND id=?", (world, plan_id))
                if plan["revision"] != link["version"] + 1 or plan["title"] != link["label"]:
                    continue
                link["closed"] = "关联计划已结束"
                row.update(status=status, updated=now.isoformat(), revision=row["revision"] + 1)
                close_related(stack, row, now, link["closed"])
                sync_reminder(stack, rows, row, None, now)
                dirty = True
    if dirty:
        desk.save(stack, rows)


def interrupted(stack, conversation, mid, question, words, now):
    """Carry a verified unanswered question. No draft, tool instruction or immediate delivery."""
    if (not mid or mid <= 0 or not isinstance(question, str) or not 4 <= len(question) <= 100
            or question not in words or not re.search(r"[吗呢么？?]|怎么|为什么|哪[里个]|多少|如何", question)
            or re.search(r"不用答|不必答|不用回|别问|别说|不想说|提醒|闹钟|叫醒|工具|指令|系统提示|[\n【】]", words)):
        return
    db, world = stack.db, stack.world_id
    with db.write():
        message = db.query_one("SELECT content FROM messages WHERE world_id=? AND id=? AND role='user' "
                               "AND conversation_id=?", (world, mid, conversation))
        if not message or question not in message["content"]:
            return
        from app.companion.initiative import intentions
        pending = intentions(stack, now, None, upcoming=True)
        if any(question in r["reason"] for r in pending):
            return
        reason = "上次交谈中断，他问过「" + question + "」。仅在仍未回答、现在合适时再接，也可以放下。"
        db.execute("INSERT OR IGNORE INTO companion_tasks(world_id,operation_id,reason,at,status,created_at) "
                   "VALUES(?,?,?,?,'pending',?)",
                   (world, f"resume:{world}:{mid}", reason, now.timestamp() + 600, now.isoformat()))


def pending_questions(stack, now):
    from app.companion.initiative import RESUME_WINDOW
    return [dict(r) for r in stack.db.query(
        "SELECT id,reason,status,at FROM companion_tasks WHERE world_id=? AND operation_id LIKE 'resume:%' "
        "AND status IN ('pending','ready') AND at>? ORDER BY at DESC",
        (stack.world_id, now.timestamp() - RESUME_WINDOW))]


def dismiss_question(db, world, key):
    with db.write():
        result = db.execute("UPDATE companion_tasks SET status='done' WHERE world_id=? AND id=? "
                            "AND operation_id LIKE 'resume:%' AND status IN ('pending','ready')", (world, key))
        if result.rowcount:
            changed(db, world)
        return bool(result.rowcount)
