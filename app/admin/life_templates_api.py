"""日程模板与当天计划的后台接口。"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from app.admin.api import Ctx
from app.life import journey, school, shared
from app.life.dashboard import director_view
from app.life.facts import aware
from app.life.templates import (
    delete_template,
    get_template,
    list_templates,
    plan_for_web,
    plan_revision,
    publish_template,
    save_template,
    set_enabled,
)

router = APIRouter(prefix="/api/life", tags=["life-templates"])


class TemplateBody(BaseModel):
    payload: dict[str, Any]


class TemplateEnabled(BaseModel):
    enabled: bool = True


class TodayBody(BaseModel):
    phases: list[dict[str, Any]]
    revision: str


def _check_payload(payload: dict[str, Any]) -> None:
    import re

    from app.life.templates import _time

    weight = payload.get("weight", 1)
    if type(weight) is not int or not 1 <= weight <= 10000:
        raise HTTPException(status_code=400, detail="概率权重应为 1–10000 的整数")
    if not isinstance(payload.get("days", []), list) or any(day not in ("mon", "tue", "wed", "thu", "fri", "sat", "sun") for day in payload.get("days", [])):
        raise HTTPException(status_code=400, detail="适用星期不正确")
    phases = payload.get("phases")
    if not isinstance(phases, list) or not phases:
        raise HTTPException(status_code=400, detail="模板至少需要一个阶段")
    if not any(isinstance(phase, dict) and phase.get("enabled") is not False for phase in phases):
        raise HTTPException(status_code=400, detail="至少启用一个日程阶段")
    previous = -1
    ids = set()
    for index, phase in enumerate(phases):
        if not isinstance(phase, dict):
            raise HTTPException(status_code=400, detail=f"阶段 {index + 1} 不是对象")
        if phase.get("enabled") is False:
            continue
        if not str(phase.get("start") or "").strip() or not str(phase.get("end") or "").strip():
            raise HTTPException(status_code=400, detail=f"阶段 {index + 1} 缺少开始/结束时间")
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", str(phase["start"])) or not (
                phase["end"] == "24:00" or re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", str(phase["end"]))):
            raise HTTPException(status_code=400, detail=f"阶段 {index + 1} 时间应为 HH:MM，全天结束用 24:00")
        events = phase.get("events")
        if not isinstance(events, list) or not events:
            raise HTTPException(status_code=400, detail=f"阶段 {index + 1} 没有事件")
        if any(not isinstance(event, str) or not event.strip() or len(event) > 200 for event in events):
            raise HTTPException(status_code=400, detail=f"阶段 {index + 1} 的日程内容不正确")
        start, end = _time(phase["start"]), _time(phase["end"])
        begin = start.hour * 60 + start.minute if start else -1
        finish = 1440 if phase["end"] == "24:00" else end.hour * 60 + end.minute if end else -1
        if begin < previous or not 0 <= begin < finish <= 1440:
            raise HTTPException(status_code=400, detail=f"阶段 {index + 1} 时间无效或与上一阶段重叠；跨天请拆成两段")
        previous = finish
        phase_id = str(phase.get("id") or "")
        if not phase_id or phase_id in ids:
            raise HTTPException(status_code=400, detail="阶段标识缺失或重复，请重新添加该阶段")
        ids.add(phase_id)
        if "experiences" in phase and (not isinstance(phase["experiences"], list) or not phase["experiences"] or any(not isinstance(x, str) or not x.strip() or len(x)>500 for x in phase["experiences"])):
            raise HTTPException(status_code=400, detail="每条经历应为 1 至 500 字")
        if "feelings" in phase and (not isinstance(phase["feelings"], list) or not phase["feelings"] or any(not isinstance(x,dict) or any(not isinstance(x.get(k), str) or not x[k].strip() for k in ("id","label","text")) for x in phase["feelings"])):
            raise HTTPException(status_code=400, detail="心情需要标识、名称和感受描述")
        if "outcomes" in phase:
            outcomes = phase["outcomes"]
            if not isinstance(outcomes, list) or not outcomes or any(not isinstance(item, dict) or not str(item.get("text") or "").strip() for item in outcomes):
                raise HTTPException(status_code=400, detail=f"阶段 {index + 1} 至少填写一种结果")
            for item in outcomes:
                if any(not isinstance(item.get(key, ""), str) or len(item.get(key, "")) > 1000 for key in ("text", "mood_label", "mood_text")):
                    raise HTTPException(status_code=400, detail=f"阶段 {index + 1} 的结果与心情应为简短文字")
                if not isinstance(item.get("moods", []), list) or any(not isinstance(mood, str) for mood in item.get("moods", [])):
                    raise HTTPException(status_code=400, detail=f"阶段 {index + 1} 的心情选择无效")


@router.get("/templates")
async def templates(context: Ctx) -> dict[str, Any]:
    return {"items": list_templates(context.memory.db)}


@router.get("/template-editor-options")
async def options(context: Ctx) -> dict[str, Any]:
    from app.life.templates import editor_options

    return editor_options()


@router.get("/templates/{template_id}/versions")
async def versions(context: Ctx, template_id: str) -> dict[str, Any]:
    from app.life.templates import template_versions

    return {"items": template_versions(context.memory.db, template_id)}


class RestoreBody(BaseModel):
    version: int


@router.post("/templates/{template_id}/restore-draft")
async def restore(context: Ctx, template_id: str, payload: RestoreBody) -> dict[str, Any]:
    from app.life.templates import restore_draft

    if not restore_draft(context.memory.db, template_id, payload.version):
        raise HTTPException(status_code=404, detail="未找到可恢复版本")
    return {"ok": True}


@router.get("/templates/{template_id}")
async def template_detail(context: Ctx, template_id: str) -> dict[str, Any]:
    item = get_template(context.memory.db, template_id)
    if item is None:
        raise HTTPException(status_code=404, detail="没有这个模板")
    return item


@router.post("/templates")
async def create_template(context: Ctx, payload: TemplateBody) -> dict[str, Any]:
    template_id = str(payload.payload.get("id") or "").strip()
    if not template_id:
        raise HTTPException(status_code=400, detail="模板需要 id")
    _check_payload(payload.payload)
    if get_template(context.memory.db, template_id) is not None:
        raise HTTPException(status_code=409, detail="模板 id 已存在")
    save_template(context.memory.db, template_id, payload.payload, draft=False)
    return {"ok": True, "id": template_id}


@router.put("/templates/{template_id}/draft")
async def update_draft(
    context: Ctx, template_id: str, payload: TemplateBody
) -> dict[str, Any]:
    _check_payload(payload.payload)
    if not save_template(context.memory.db, template_id, payload.payload, draft=True):
        raise HTTPException(status_code=404, detail="没有这个模板")
    return {"ok": True, "id": template_id}


@router.post("/templates/{template_id}/publish")
async def publish(context: Ctx, template_id: str) -> dict[str, Any]:
    if not publish_template(context.memory.db, template_id):
        raise HTTPException(status_code=404, detail="没有这个模板")
    return {"ok": True}


@router.post("/templates/{template_id}/enabled")
async def toggle_template(
    context: Ctx, template_id: str, payload: TemplateEnabled
) -> dict[str, Any]:
    if get_template(context.memory.db, template_id) is None:
        raise HTTPException(status_code=404, detail="没有这个模板")
    set_enabled(context.memory.db, template_id, payload.enabled)
    return {"ok": True}


@router.delete("/templates/{template_id}")
async def remove_template(context: Ctx, template_id: str) -> dict[str, Any]:
    if not delete_template(context.memory.db, template_id):
        raise HTTPException(status_code=404, detail="没有这个模板")
    return {"ok": True}


@router.get("/day-plan")
async def day_plan(
    context: Ctx, world: str = Query(default=""), date_text: str = Query(default="", alias="date")
) -> dict[str, Any]:
    stack = context.memory.for_world(world) if world else context.memory
    now = aware(context.clock.now(), context.settings.timezone)
    try:
        target = date.fromisoformat(date_text) if date_text else now.date()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="日期格式应为 YYYY-MM-DD") from exc
    import json

    from app.life.appointments import active, groups

    info = plan_for_web(stack.db, stack.world_id, target, now=now)
    info["appointments"] = dict(enabled=context.settings.life_appointments_enabled,
                                active=groups(active(stack.db, now)),
                                threads=[i for i in sorted(shared.load(stack).values(),key=lambda i:i["at"],reverse=True)
                                         if i["end"] >= (now-timedelta(hours=36)).isoformat()][:24],
                                last=json.loads(stack.db.get_meta("life:appointment:" + stack.world_id) or "{}"))
    if target != now.date():
        from app.life.episodes import ongoing
        from app.life.timeline import phase_rows, resolve

        at = datetime.combine(target, now.timetz())
        info["effectivePlan"] = resolve(stack.db, stack.world_id, at, stack.settings)[1]
        info["timeline"] = phase_rows(stack.db, info["effectivePlan"], now, stack.world_id)
        info["daily_episodes"] = ongoing(stack, now)
        info["day_theme"] = (info["effectivePlan"] or {}).get("day_theme") or ""
    else:
        view = stack.role_snapshot(now)
        info.update(phase=view.phase, current=view.public(), effectivePlan=view.plan)
        info.update(director_view(stack, view, weather=context.weather, moments=context.moments))
    return info


@router.post("/day-plan/appointment/{group}/cancel")
async def cancel_appointment(group: int, context: Ctx):
    from app.life.appointments import active, retire

    db = context.memory.db
    now = aware(context.clock.now(), context.settings.timezone)
    try:
        with db.write():
            retire(db, active(db, now), str(group), now)
            for item in shared.unfinished(context.memory, now):
                if item["group"] == str(group):
                    shared.put(context.memory,dict(item,state="取消",check="",reason="后台撤销",detail=""),
                               now,expected=item["rev"])
            db.bump_revision()
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"ok": True}


class SharedEdit(BaseModel):
    rev: int
    action: str
    progress: str = ""
    remaining: str = ""
    start: str = ""
    end: str = ""
    place: str = ""
    activity: str = ""


@router.post("/day-plan/shared/{key}")
async def edit_shared(key: str, body: SharedEdit, context: Ctx):
    import secrets

    from app.life import appointments as a

    stack = context.memory
    now = aware(context.clock.now(), context.settings.timezone)
    channels = getattr(context, "channels", None)
    if channels and not channels.acquire():
        raise HTTPException(409, "总控交接中，稍后再试")
    try:
        with stack.db.write():
            item = shared.load(stack).get(key)
            if not item or item["rev"] != body.rev:
                raise ValueError("已有新进展，请刷新")
            rows = a.active(stack.db, now)
            before = {k:v for k,v in item.items() if k!="undo"}
            if body.action == "edit":
                item.update(progress=body.progress.strip()[:180],remaining=body.remaining.strip()[:180])
            elif body.action == "quiet":
                item.update(quiet=not item["quiet"])
            elif body.action in ("pause","end"):
                if any(r["source"]=="agreement:"+item["group"] for r in rows):
                    a.retire(stack.db,rows,item["group"],now)
                item.update(state="暂停" if body.action=="pause" else "结束",check="",detail="")
                stack.db.bump_revision()
            elif body.action == "resume":
                start = datetime.fromisoformat(body.start)
                end = datetime.fromisoformat(body.end)
                if (start.date()!=end.date() or not now.date()<=start.date()<=now.date()+timedelta(days=6)
                        or start.tzinfo or end.tzinfo or end<=start):
                    raise ValueError("请选择七天内同一天的起止时间")
                at = start.replace(tzinfo=now.tzinfo)
                if at < now.replace(second=0,microsecond=0):
                    raise ValueError("开始时间已过，请选择当前或未来时间")
                slot = a.Slot(start=start.strftime("%H:%M"),end=end.strftime("%H:%M"),
                              location=body.place.strip(),activity=body.activity.strip())
                day = start.date().isoformat()
                proposal = a.Proposal(op="book",replace=item["group"],day=day,slots=[slot],title=slot.activity)
                token = 10**14+secrets.randbelow(10**14)
                a.apply(stack,proposal,rows,{day:plan_revision(a._plan(stack,at))},now,
                        [0,token],"后台确认的共同安排")
                return {"ok":True}
            elif body.action == "undo" and item.get("undo"):
                item = dict(item["undo"])
            else:
                raise ValueError("无效操作")
            item.update(reason="后台修正",undo=before if body.action in ("edit","quiet") else None)
            shared.put(stack,item,now,expected=body.rev)
        return {"ok":True}
    except ValueError as exc:
        raise HTTPException(409,str(exc)[:150]) from exc
    finally:
        if channels:
            channels.release()


@router.post("/day-plan/regenerate")
async def regenerate_day_plan(
    context: Ctx, world: str = Query(default=""), date_text: str = Query(default="", alias="date")
) -> dict[str, Any]:
    stack = context.memory.for_world(world) if world else context.memory
    now = aware(context.clock.now(), context.settings.timezone)
    try:
        target = date.fromisoformat(date_text) if date_text else now.date()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="日期格式应为 YYYY-MM-DD") from exc
    from app.life.templates import get_plan

    if target < now.date():
        raise HTTPException(status_code=400, detail="历史经历不能重新起草")
    if target == now.date():
        from app.life.director import draft_day

        channels = getattr(context, "channels", None)
        if channels and not channels.acquire():
            raise HTTPException(status_code=409, detail="电脑还未取得总控，请等交接完成")
        try:
            plan = await draft_day(context, now, force=True)
        finally:
            if channels:
                channels.release()
        if plan is None:
            raise HTTPException(status_code=400, detail="请启用生活作息与每日生活导演")
        return {"ok": True, "plan": plan}
    plan = get_plan(stack.db, stack.world_id, target, force=True)
    return {"ok": True, "plan": plan}


@router.put("/day-plan")
async def edit_today(context: Ctx, payload: TodayBody) -> dict[str, Any]:
    from app.life.templates import update_today

    if any(phase.get("enabled") is False for phase in payload.phases):
        raise HTTPException(status_code=400, detail="今日不执行的未来阶段请直接移除，模板停用请在模板中设置")
    _check_payload({"weight": 1, "days": [], "phases": [
        {**phase, "id": phase.get("phase_id"), "events": [phase.get("event", "")]} for phase in payload.phases]})
    for phase in payload.phases:
        if any(not isinstance(phase.get(key, ""), str) or len(phase.get(key, "")) > 500
               for key in ("label", "event", "result_text", "mood_label", "mood_text")):
            raise HTTPException(status_code=400, detail="日程、结果和心情应为简短文字")
    try:
        plan = update_today(context.memory.db, payload.phases, payload.revision, context.clock.now())
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"ok": True, "plan": plan}


@router.get("/school")
async def read_term(context: Ctx, year: int | None = Query(None, ge=2000, le=2199)):
    now = aware(context.clock.now(), context.settings.timezone)
    selected = year or now.year
    return {"term": school.term(context.memory.db, selected), "now": now.isoformat(),
            "knowledge": school.knowledge(context.memory.db, now.date(), year=selected),
            "zone": context.settings.timezone,
            "trip": journey.view(context.memory.db, now, context.memory.world_id)}


@router.put("/school")
async def write_term(context: Ctx, payload: school.Term):
    now = aware(context.clock.now(), context.settings.timezone)
    try:
        return school.save(context.memory.db, payload, now, context.memory.world_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/journey")
async def edit_journey(context: Ctx, payload: journey.Change, preview: bool = False):
    now = aware(context.clock.now(), context.settings.timezone)
    try:
        return journey.apply(context.memory, payload, now, preview=preview, manual=True)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
