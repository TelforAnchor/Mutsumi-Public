"""计划只作主动消息的参考，不把管理字段或过时临时约定变成台词。"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta

from app.life.plans import Plan, due_checks
from app.life.time import local_time
from app.llm.output import _extract_json_object
from app.memory.db import Database


def stale_temporary(plan: Plan, now: datetime) -> bool:
    title = plan.title.strip()
    relative = re.match(r"^(今天|明天|今晚|早上|上午|中午|下午|晚上)", title)
    if not relative:
        return False
    try:
        day = local_time(datetime.fromisoformat(plan.created_at)).date()
        explicit = re.search(r"20\d{2}-\d{2}-\d{2}", title)
        if explicit:
            day = datetime.fromisoformat(explicit.group()).date()
        elif relative.group() == "明天":
            day += timedelta(days=1)
        return day < local_time(now).date()
    except ValueError:
        return True  # 时间损坏只跳过主动追问，不改动记录。


def choose_check(db: Database, world_id: str, now: datetime) -> Plan | None:
    return next((p for p in due_checks(db, world_id, now=now) if not stale_temporary(p, now)), None)


def reference(plan: Plan) -> str:
    return (
        "【内部参考：可选的计划关心，不是台词】\n"
        f"用户曾提出的事项：{plan.title}\n"
        "这只是待确认记录，不代表他现在仍在做，也不代表他尚未完成。"
        "仅在与当前情境有关时自然地问一句；可以不问。不许把标题当作品名加书名号，"
        "不朗读字段、标题、进度标签，不说‘进度是’这类未完成的句子。"
        "不得据此编造你携带了食物、已经见面或正在等他。"
        f"只有真正询问这件事时，JSON 额外字段 plan_check_id 填 {plan.id}，否则填 null。"
        "该字段仅用于内部核对，绝不写进 text、action 或 reply_bubbles。"
    )


def check_still_current(db: Database, plan: Plan) -> bool:
    row = db.query_one("SELECT revision,status,check_enabled FROM plans WHERE id=? AND world_id=?",
                       (plan.id, plan.world_id))
    return bool(row and row["revision"] == plan.revision and row["status"] == "active" and row["check_enabled"])


def asked_selected_plan(plan: Plan, raw: str, text: str) -> bool:
    candidate = _extract_json_object(raw)
    try:
        data = json.loads(candidate) if candidate else {}
    except (ValueError, TypeError):
        return False
    if not isinstance(data, dict) or type(data.get("plan_check_id")) is not int or data["plan_check_id"] != plan.id:
        return False
    spoken = re.sub(r"[（(][^）)]*[）)]", "", text)
    if not re.search(r"吗|么|怎么样|如何|了没|[？?]", spoken):
        return False
    subject = re.sub(r"^(?:(?:今天|明天|今晚|早上|上午|中午|下午|晚上|这周|本周|下周)\s*)+", "", plan.title)
    subject = re.sub(r"^(?:带|买|送|交|完成|画完|看完|学习|复习|学)", "", subject)
    subject = re.sub(r"给(?:若叶睦|小睦|我)$", "", subject).strip()
    return len(subject) >= 2 and subject.casefold() in spoken.casefold()
