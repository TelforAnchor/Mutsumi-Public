"""Evidence-backed object observations in the existing private life event log."""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.companion.state import contact_scene
from app.life.locations import area

RULE = """
working_card.objects 是最近一次观察，不是物品库存，只有“眼前”可直接拿。对话没涉及就略过。
本轮他本人明确说出已经发生的摆放、移动或耗用，才加 object_changes 数组（最多两项）。
每项 {"id":已有物品编号或新物品0,"revision":所见版本或0,"name":"蓝杯","spot":"书桌上","detail":"","state":"放置","quote":"我把蓝杯放在书桌上了"}。
name、spot、detail 原样取自 quote，quote 须为本轮完整原句。state 可选放置、随身、归还、用尽、拿走。随身仅限明确交给睦携带。
多个同名、指代不清、假设、计划、要求、旧事、转述和图片猜想不写。不要把用户侧物品搬到她面前。"""
_UNCERTAIN = re.compile(
    r"[?？“”「」]|如果|假如|假设|要是|想把|准备|打算|明天|以后|待会|等会|可能|应该|好像|希望|记得|曾经|之前|上次|昨天|去年|据说|还没|没[有把]|别把|不要|并未|能否|是不是|帮我|请你|放.{0,12}吧[。！]?$"
)
_END = {
    "用尽": r"吃完|用完|喝完|吃光|用尽|耗尽",
    "归还": r"归还|还给|还回",
    "拿走": r"拿走|带走|扔掉|丢了|送给",
}
_MOVE = re.compile(
    r"放在|放到|放进|放回|放上|搁在|移到|拿到|收进|摆在|摊在|挂在|留在|在.{1,12}(?:上|里|旁|边|下)"
)
_ACTION = re.compile(
    r"(?:把|将)([^，。；、的]{1,12}?)(放在|放到|放进|放回|搁在|摆在|摊在|挂在|收进)([^，。；、]{1,16})(?=[，。；]|$)"
)
_TOUCH = re.compile(r"拿起|拿出|端起|放下|捧|递|挪|取出|翻开|穿上|吃掉|喝了|打开|把|将|握住|拎起|夹起")
_CLOSED = {"归还", "用尽", "拿走", "撤销"}


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    id: int = Field(default=0, ge=0)
    revision: int = Field(default=0, ge=0)
    name: str = Field(min_length=1, max_length=24)
    spot: str = Field(default="", max_length=36)
    detail: str = Field(default="", max_length=40)
    state: Literal["放置", "随身", "归还", "拿走", "用尽", "撤销"] = "放置"
    side: Literal["共同", "她这边", "我这边"] = "共同"
    quote: str = Field(default="", max_length=140)


def observation_cue(topic):
    return (
        _MOVE.search(topic)
        or any(re.search(pattern, topic) for pattern in _END.values())
        or re.search("带上|带着|拿着|装进", topic)
    )


def enabled(stack):
    return getattr(getattr(stack, "settings", None), "life_objects_enabled", True)


def scene(role):
    s = role.scene
    binding = s.get("binding") or {}
    together = s.get("presence") == "together" and binding.get("active") is not False
    place = (s.get("co_location") if together else "") or role.character.location
    return dict(
        place=place,
        phase=role.key,
        visit=binding.get("started_at") if together else None,
        together=together,
        journey=(role.phase or {}).get("journey"),
    )


def recent(stack, *, history=False):
    # ids are the first event's rowid. Later events supersede it without mutating the evidence.
    rows = stack.db.query(
        "SELECT id,at,details_json FROM life_events WHERE shared=1 AND shareable=0 AND kind='belonging' "
        "AND substr(event_key,1,length(?))=? ORDER BY id DESC",
        (f"object:{stack.world_id}:",) * 2,
    )
    found = set()
    for row in rows:
        item = json.loads(row["details_json"])
        key = item["id"] or row["id"]
        if not history and key in found:
            continue
        found.add(key)
        yield {**item, "id": key, "revision": row["id"], "at": row["at"]}


def access(item, here, now):
    if item["state"] in _CLOSED:
        return item["state"]
    if item["side"] == "我这边":
        return "用户一侧"
    age = (now - datetime.fromisoformat(item["at"])).total_seconds()
    if not 0 <= age <= 3600:
        return "最后见到"
    if item["state"] == "随身" and item["side"] == "她这边":
        return "眼前"
    if not here["place"] or here != item["scene"]:
        return "最后见到"
    if item["side"] == "共同" and not here["together"]:
        return "最后见到"
    spot = item["spot"]
    if any(
        room in spot and room not in here["place"]
        for room in ("厨房", "卧室", "阳台", "玄关", "客厅", "教室")
    ):
        return "最后见到"
    if area(here["place"]) != "home" and re.search("家里|家中|家门口", spot):
        return "最后见到"
    return "眼前"


def view(stack, now, *, history=False):
    here = scene(stack.role_snapshot(now))
    items = []
    for item in recent(stack, history=history):
        if item["state"] != "撤销" or history:
            items.append({**item, "access": "历史" if history else access(item, here, now)})
    return {"enabled": enabled(stack), "items": items, "place": here["place"]}


def observe(stack, role, now, change, source, *, origin, text="", received=None):
    if not enabled(stack) and origin != "后台":
        return
    here = scene(role)
    data = change.model_dump()
    name, quote = change.name, change.quote
    if origin != "后台":
        if (
            not source
            or not quote
            or quote not in text
            or _UNCERTAIN.search(text)
            or re.search(r"没放|没有|不曾|想放|会放|别放|要放|先别|放了吗|放哪|据说", text)
        ):
            return
        if received and not -30 <= (now - received).total_seconds() <= 300:
            return
        if name not in quote or name in {"这个", "那个", "它", "东西", "我", "你"}:
            return
        if change.spot not in quote or change.detail not in quote or change.state == "撤销":
            return
        clauses = [part for part in re.split("[，,。！；;\n]", quote) if name in part]
        if change.state in _END and not any(re.search(_END[change.state], part) for part in clauses):
            return
        if change.state == "放置" and not any(_MOVE.search(part) and change.spot in part for part in clauses):
            return
        if change.state == "随身":
            if not here["together"] or not re.search("你带上了|你带着|你拿着|你收进了|你装进了", quote):
                return
            data["side"] = "她这边"
        elif origin == "睦":
            data["side"] = "共同" if here["together"] else "她这边"
        else:
            data["side"] = "共同" if here["together"] else "我这边"
    if change.state == "放置" and not change.spot:
        raise ValueError("请填写最后见到的位置")
    if change.state == "随身" and data["side"] != "她这边":
        raise ValueError("随身表示她本人携带，请核对物品在哪一侧")
    if data["side"] == "共同" and not here["together"] and change.state not in _CLOSED:
        raise ValueError("当前隔屏，请指定物品在哪一侧")
    with stack.db.write():
        rows = list(recent(stack))
        old = next((r for r in rows if r["id"] == change.id), None)
        if change.id and (not old or old["revision"] != change.revision):
            raise ValueError("物品已变化，请刷新后再确认")
        if not old and (change.revision or change.state in _CLOSED):
            raise ValueError("请先选择具体物品")
        if origin != "后台":
            matches = [r for r in rows if r["name"] == name and r["state"] not in _CLOSED]
            if old:
                if old["name"] != name or old["state"] in _CLOSED or len(matches) != 1:
                    return
                if (old["side"] == "我这边") != (data["side"] == "我这边"):
                    return
                if received and received.timestamp() + 1 < datetime.fromisoformat(old["at"]).timestamp():
                    return
            elif matches:
                return
        key = f"object:{stack.world_id}:{source}"
        if stack.db.scalar("SELECT 1 FROM life_events WHERE event_key=?", (key,)):
            return
        data.update(origin=origin, scene=here)
        if change.state in _CLOSED:
            data.update(spot="", detail="", side=old["side"])
        stamp = now.isoformat()
        stack.db.execute(
            "INSERT INTO life_events(at,kind,note,shareable,shared,created_at,event_key,details_json) "
            "VALUES(?,'belonging','物品变化',0,1,?,?,?)",
            (stamp, stamp, key, json.dumps(data, ensure_ascii=False)),
        )
        stack.db.bump_revision()
        return True


def relevant(stack, role, topic, now):
    if not enabled(stack) or not topic:
        return []
    here = scene(role)
    history = bool(re.search("以前|昨天|之前|原来|上次|上周", topic))
    rows = [r for r in recent(stack, history=history) if r["state"] != "撤销"]
    refs = re.search(r"刚才那|放哪|放在哪|放到哪|刚刚的|装着|昨天借|还剩", topic)
    result = []
    seen = set()
    for row in rows:
        name = row["name"]
        if name in topic or (len(name) > 1 and name[-2:] in topic) or (refs and len(result) < 3):
            brief = {k: row[k] for k in ("id", "revision", "name", "spot", "detail", "state", "side", "at")}
            brief.update(
                access=access(row, here, now), place=row["scene"]["place"] if row["side"] != "我这边" else ""
            )
            if row["id"] in seen:
                brief["access"] = "历史位置"
            seen.add(row["id"])
            result.append(brief)
    return result[:5]


def accept(stack, role, now, changes, offered, source, text, received):
    known = {(x["id"], x["revision"]) for x in offered if x.get("access") != "历史位置"}
    for n, raw in enumerate(changes[:2]):
        try:
            change = Observation.model_validate(raw)
            if change.id and (change.id, change.revision) not in known:
                continue
            observe(stack, role, now, change, f"{source}:{n}", origin="用户", text=text, received=received)
        except (ValidationError, ValueError):
            continue


def guard(stack, role, action, now, conversation):
    """Recheck right before delivery. Ambiguous identity does not establish access."""
    if not action or not enabled(stack) or not _TOUCH.search(action):
        return action
    relevant_items = [
        item
        for item in relevant(stack, role, action, now)
        if item["name"] in action and item["access"] != "历史位置"
    ]
    for name in {item["name"] for item in relevant_items}:
        matches = [item for item in relevant_items if item["name"] == name]
        usable = [
            item
            for item in matches
            if item["access"] == "眼前"
            and (item["side"] != "共同" or contact_scene(role, conversation) == "together")
        ]
        if len(usable) != 1:
            return ""
    return action


def after_reply(stack, role, action, now, source):
    if not enabled(stack) or not action or _UNCERTAIN.search(action):
        return
    match = _ACTION.search(action)
    if not match:
        return
    name, _, spot = match.groups()
    matches = [r for r in recent(stack) if r["name"] == name and r["state"] not in _CLOSED]
    if len(matches) > 1:
        return
    old = matches[0] if matches else {}
    if old and access(old, scene(role), now) != "眼前":
        return
    change = Observation(
        id=old.get("id", 0), revision=old.get("revision", 0), name=name, spot=spot, quote=match[0]
    )
    observe(stack, role, now, change, source, origin="睦", text=action)
