"""计划状态的证据、兼容迁移及即时对账；不以模型摘要替代用户原话。"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import asdict
from datetime import datetime
from typing import TYPE_CHECKING, Any

from app.life.reminder_delivery import PENDING
from app.life.time import local_time

if TYPE_CHECKING:
    from app.memory.db import Database


def ensure_schema(db: Database) -> None:
    if db.get_meta("plan_lifecycle_version") == "1":
        return
    columns = {
        "plans": {"revision": "INTEGER NOT NULL DEFAULT 0", "completed_at": "TEXT NOT NULL DEFAULT ''",
                  "check_enabled": "INTEGER NOT NULL DEFAULT 1"},
        "reminders": {"plan_id": "INTEGER", "cancelled_at": "TEXT NOT NULL DEFAULT ''"},
    }
    with db.write() as conn:
        for table, additions in columns.items():
            existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
            for name, definition in additions.items():
                if name not in existing:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
        conn.execute("""CREATE TABLE IF NOT EXISTS plan_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, world_id TEXT NOT NULL, plan_id INTEGER NOT NULL,
            operation_id TEXT NOT NULL UNIQUE, source_ref TEXT NOT NULL DEFAULT '',
            quote TEXT NOT NULL DEFAULT '', before_json TEXT NOT NULL, after_json TEXT NOT NULL,
            created_at TEXT NOT NULL)""")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_plan_events ON plan_events(world_id,plan_id,id DESC)")
        db.set_meta("plan_lifecycle_version", "1")


def normalized_title(text: str) -> str:
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text).casefold())


def record_change(db: Database, before: dict[str, Any], after: dict[str, Any], *,
                  source_ref: str, quote: str, operation_id: str) -> None:
    db.execute(
        "INSERT INTO plan_events(world_id,plan_id,operation_id,source_ref,quote,before_json,after_json,"
        "created_at) VALUES(?,?,?,?,?,?,?,?)",
        (after["world_id"], after["id"], operation_id, source_ref, quote[:2000],
         json.dumps(before, ensure_ascii=False), json.dumps(after, ensure_ascii=False), after["updated_at"]),
    )


def history(db: Database, world_id: str, plan_id: int) -> list[dict[str, Any]]:
    return [dict(row) for row in db.query(
        "SELECT * FROM plan_events WHERE world_id=? AND plan_id=? ORDER BY id DESC LIMIT 50",
        (world_id, plan_id),
    )]


def undo(db: Database, world_id: str, plan_id: int, expected_revision: int) -> bool:
    from app.life.plans import update_plan

    with db.write():
        current = db.query_one("SELECT * FROM plans WHERE id=? AND world_id=?", (plan_id, world_id))
        events = history(db, world_id, plan_id)
        if current is None or not events:
            return False
        if current["revision"] != expected_revision:
            raise ValueError("计划已更新，请刷新后再撤销")
        before = json.loads(events[0]["before_json"])
        changed = update_plan(
            db, plan_id, title=before["title"], steps=json.loads(before["steps_json"]),
            status=before["status"], check_at=before["check_at"], cadence_hours=before["cadence_hours"],
            check_enabled=bool(before["check_enabled"]), source_ref="web:undo",
            expected_revision=expected_revision,
        )
        # 只恢复这次状态变更确实取消的关联提醒；不复活已经发送或另行取消的提醒。
        if before["status"] == "active" and before["check_enabled"]:
            db.execute(
                "UPDATE reminders SET cancelled_at='' WHERE plan_id=? AND world_id=? AND sent=0"
                " AND cancelled_at=?", (plan_id, world_id, current["updated_at"]),
            )
        return changed


_COMPLETE = re.compile(r"已经.{0,8}(?:完成|结束|做完|交完)|(?:完成|做完|交完|结束)[了啦咯]|比赛结束|过去式")
_CANCEL = re.compile(r"取消(?:这个|这项|这条)?计划|不(?:再)?(?:学|做|参加)了")
_MUTE = re.compile(r"(?:不用|不要|别)(?:再)?(?:提醒|催|问进度)")
_RESUME = re.compile(r"(?:重新|再次|继续)(?:开始|进行|学|做)|恢复(?:这个|这项)?计划")
_SUBTASK = re.compile(r"插件|模型|图纸|报告|文档|论文|作业|项目")
_UNCERTAIN = re.compile(r"没(?:有)?(?:做完|完成|结束)|还没|未完成|不是|如果|假如|等.{0,8}(?:做完|完成)|"
                        r"(?:明天|后天|下周|将要|准备|打算).{0,20}(?:完成|结束|做完)|(?:完成|结束|做完)后|"
                        r"(?:他说|她说|朋友说|别人说)|[?？]|[“”「」『』\"`]")


def _topic(title: str) -> str:
    latin = re.findall(r"[a-z][a-z0-9+.-]{2,}", title.casefold())
    if latin:
        return normalized_title(" ".join(latin))
    clean = re.sub(r"^(?:(?:这周|本周|今天|明天|晚上|陪玩家|陪我|我|要|再|把|一起|学习|复习|学|完成|做完|画完|看完|看|做|画)\s*)+", "", title)
    clean = re.sub(r"(?:比赛结束|计划|任务|完成|结束|了)$", "", clean)
    return normalized_title(clean)


def apply_user_update(db: Database, world_id: str, text: str, *, source_ref: str,
                      now: datetime | None = None) -> str:
    """仅自动应用对象明确的原话；含糊表述提供澄清提示，不凭关键词关单。"""
    from app.life.plans import list_plans, update_plan

    if not any(pattern.search(text) for pattern in (_COMPLETE, _CANCEL, _MUTE, _RESUME)):
        return ""
    plans = list_plans(db, world_id, include_done=True)
    if not plans:
        return ""
    normalized = normalized_title(text)
    candidates = [p for p in plans if len(_topic(p.title)) >= 2 and _topic(p.title) in normalized]
    if not candidates:
        return "【计划核对】这句话涉及计划状态，但对象或语气尚不明确。若需要操作，先简短确认具体事项；不要宣称已更改。"
    changed = []
    unclear = False
    clauses = [c for c in re.split(r"(?<=[，,。！？?；;\n])", text) if c.strip()]
    for plan in candidates:
        if source_ref.startswith("message:") and now is not None:
            evidence_time = local_time(now)
            if datetime.fromisoformat(plan.created_at).replace(tzinfo=None) > evidence_time:
                continue
            newer = db.query_one("SELECT created_at FROM plan_events WHERE world_id=? AND plan_id=?"
                                 " ORDER BY id DESC LIMIT 1", (world_id, plan.id))
            if newer and datetime.fromisoformat(newer["created_at"]).replace(tzinfo=None) > evidence_time:
                continue
        scoped = []
        for index, clause in enumerate(clauses):
            if _topic(plan.title) not in normalized_title(clause):
                continue
            if (index + 1 < len(clauses)
                    and re.match(r"\s*(?:已经|早就|完成|做完|结束|不用|不要|别|它|这项)", clauses[index + 1])
                    and not re.search(r"明天|后天|下周|准备|打算|再学|再看", clause) and not any(
                _topic(p.title) in normalized_title(clauses[index + 1]) for p in plans
                if _topic(p.title) != _topic(plan.title)
            )):
                clause += "，" + clauses[index + 1]
            scoped.append(clause)
        relevant = "；".join(scoped)
        subtask = set(_SUBTASK.findall(relevant))
        plan_subtask = set(_SUBTASK.findall(plan.title))
        if subtask != plan_subtask and (subtask or plan_subtask):
            unclear = True
            continue
        if _UNCERTAIN.search(relevant) or (_RESUME.search(relevant) and _COMPLETE.search(relevant)):
            unclear = True
            continue
        # 本次比赛结束不能自动终止明确标记为长期的学习目标。
        if "比赛" in relevant and "结束" in relevant and any(w in plan.title for w in ("长期", "持续", "系统学习")):
            continue
        status = "active" if _RESUME.search(relevant) else (
            "cancelled" if _CANCEL.search(relevant) else "done" if _COMPLETE.search(relevant) else None
        )
        if status is None and not _MUTE.search(relevant):
            continue
        if status == "active" and len(candidates) > 1:
            exact = [p for p in candidates if normalized_title(p.title) in normalized_title(relevant)]
            if len(exact) != 1 or exact[0].id != plan.id:
                unclear = True
                continue
        if status != "active" and plan.status != "active":
            continue
        operation = hashlib.sha256(f"{source_ref}|{plan.id}|{status or 'mute'}".encode()).hexdigest()
        update_plan(db, plan.id, status=status, check_enabled=status == "active" if status else False,
                    source_ref=source_ref, quote=text, operation_id=operation, now=now)
        changed.append(plan.title)
    hint = ("【计划已按用户原话更新】" + "、".join(changed)
            + "。以最新状态为准，不再依据旧记忆追问已结束事项。") if changed else ""
    if unclear:
        hint += "\n【待确认】另有计划状态表述含糊，尚未操作；需要时先询问具体事项。"
    return hint


def is_completed_statement(text: str) -> bool:
    return bool(_COMPLETE.search(text) and not _UNCERTAIN.search(text))


def blocks_stale_plan(db: Database, world_id: str, title: str) -> bool:
    """摘要不能把同主题已结束事件换个名字重建；重新开始由即时对账处理。"""
    # 只折叠明确同义的学习标题，不把“新做一个 Revit 插件”当成旧学习计划。
    identity = normalized_title(title).replace("学习", "学")
    if len(identity) < 2:
        return False
    return any(normalized_title(row["title"]).replace("学习", "学") == identity for row in db.query(
        "SELECT title FROM plans WHERE world_id=? AND status IN ('done','cancelled')", (world_id,),
    ))


def duplicate_groups(db: Database, world_id: str) -> list[dict[str, Any]]:
    """主题相似只作为人工核对候选，不据此自动合并或改写历史。"""
    from app.life.plans import list_plans

    groups: dict[str, list[dict[str, Any]]] = {}
    for plan in list_plans(db, world_id, include_done=True):
        topic = _topic(plan.title)
        if len(topic) >= 2:
            groups.setdefault(topic, []).append(asdict(plan))
    result = []
    for topic, items in groups.items():
        if len(items) < 2 or not any(p["status"] == "active" for p in items):
            continue
        evidence = [dict(r) for r in db.query(
            "SELECT id,content,iso FROM messages WHERE world_id=? AND role='user'"
            " AND lower(content) LIKE ? ORDER BY id DESC LIMIT 20", (world_id, f"%{topic}%"),
        ) if is_completed_statement(r["content"])][:5]
        result.append({"topic": topic, "plans": items, "evidence": evidence})
    return result


def context_line(db: Database, world_id: str, query: str = "", *, include_active: bool = True) -> str:
    rows = db.query(
        "SELECT title,status,check_enabled FROM plans WHERE world_id=?"
        " ORDER BY completed_at DESC,updated_at DESC,id DESC", (world_id,),
    )
    if not include_active:
        rows = [r for r in rows if r["status"] != "active"]
    if not rows:
        return ""
    matching = [r for r in rows if len(_topic(r["title"])) >= 2 and _topic(r["title"]) in normalized_title(query)]
    if matching:
        rows = matching[:12]
    else:
        rows = ([r for r in rows if r["status"] != "active"][:4]
                + [r for r in rows if r["status"] == "active"][:4])
    labels = {"active": "进行中", "done": "已完成", "paused": "暂停", "cancelled": "已取消"}
    return "【计划最新状态，优先于旧摘要】\n进行中仅表示尚未登记结束，不证明用户还没做；本轮新原话优先。\n" + "\n".join(
        f"- {r['title']}：{labels.get(r['status'], r['status'])}"
        + ("（不再主动提醒）" if not r["check_enabled"] else "") for r in rows
    )


def reminder_is_pending(db: Database, reminder_id: int) -> bool:
    return db.query_one(
        "SELECT r.id FROM reminders r LEFT JOIN plans p ON p.id=r.plan_id AND p.world_id=r.world_id"
        f" WHERE r.id=? AND {PENDING}"
        " AND (r.plan_id IS NULL OR (p.status='active' AND p.check_enabled=1))", (reminder_id,),
    ) is not None


def transition_time(now: datetime | None) -> str:
    return local_time(now).isoformat(timespec="microseconds")
