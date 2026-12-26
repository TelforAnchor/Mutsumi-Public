"""日程模板：选择、当天计划、生活背景。

数据源：`app/life/life_templates.json`。首次使用时把内置模板写入
`life_templates`；之后以后台数据库为准，用户可编辑草稿、发布、新建或删除。

关键约束：
- 开关关闭时任何调用都不会写计划、不会改变现有生活线；
- 同一天只生成一次计划，重启不重新抽；
- 同一阶段只使用选中的事件/结果/心情，不再二次抽取。
"""

from __future__ import annotations

import hashlib
import json
import random
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.core.logging import get_logger
from app.life.china_calendar import holiday_entry
from app.life.locations import area, phase_location
from app.life.scene_material import enrich
from app.life.scene_progress import STORIES, add_step, recent_steps
from app.life.schedule import ScheduleSlot

log = get_logger("life.templates")

DATA_PATH = Path(__file__).with_name("life_templates.json")
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
SEED_META = "life_templates_seeded"


@lru_cache(maxsize=1)
def _read_seed() -> dict[str, Any]:
    try:
        payload = json.loads(DATA_PATH.read_text(encoding="utf-8"))
        return payload if isinstance(payload, dict) else {}
    except (OSError, ValueError):
        log.warning("日程模板数据读取失败: %s", DATA_PATH, exc_info=True)
        return {}


def ensure_seeded(db: Any) -> int:
    """首次使用写入内置模板；用户全部删除后不自动复活。"""
    if db.get_meta(SEED_META):
        return 0
    seed = _read_seed()
    templates = seed.get("templates") if isinstance(seed.get("templates"), dict) else {}
    if not templates:
        return 0
    count = int(db.scalar("SELECT COUNT(*) FROM life_templates", default=0) or 0)
    now = datetime.now().isoformat(timespec="seconds")
    created = 0
    if count == 0:
        for template_id, payload in templates.items():
            if not isinstance(payload, dict):
                continue
            body = json.dumps(payload, ensure_ascii=False)
            days = payload.get("days") or []
            db.execute(
                "INSERT OR IGNORE INTO life_templates"
                "(id,name,days_json,weight,enabled,draft_json,published_json,created_at,updated_at)"
                " VALUES(?,?,?,?,1,?,?,?,?)",
                (
                    template_id,
                    str(payload.get("name") or template_id),
                    json.dumps(days, ensure_ascii=False),
                    int(payload.get("weight") or 1),
                    body,
                    body,
                    now,
                    now,
                ),
            )
            created += 1
    db.set_meta(SEED_META, "1")
    return created


def _row(row: Any) -> dict[str, Any]:
    published = _json_object(row["published_json"])
    draft = _json_object(row["draft_json"])
    original = _read_seed().get("templates", {}).get(row["id"], {})
    original_phases = {phase["id"]: phase for phase in original.get("phases", [])}
    defaults = [phase["id"] for phase in (published or draft).get("phases", [])
                if isinstance(phase, dict) and phase == original_phases.get(phase.get("id"))]
    for payload in (published, draft):
        enrich(row["id"], payload, original)
    return {
        "id": str(row["id"]),
        "name": str(published.get("name") or row["name"]),
        "days": published.get("days", _json_list(row["days_json"])),
        "weight": int(published.get("weight") or row["weight"] or 1),
        "enabled": bool(row["enabled"]),
        "published": published,
        "draft": draft,
        "draftDirty": draft != published,
        "calendar_defaults": defaults,
        "updatedAt": str(row["updated_at"]),
    }


def _json_object(raw: Any) -> dict[str, Any]:
    try:
        value = json.loads(str(raw or "{}"))
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _json_list(raw: Any) -> list[str]:
    try:
        value = json.loads(str(raw or "[]"))
    except (TypeError, ValueError):
        return []
    return [str(item) for item in value] if isinstance(value, list) else []


def list_templates(db: Any) -> list[dict[str, Any]]:
    ensure_seeded(db)
    rows = db.query("SELECT * FROM life_templates ORDER BY name ASC")
    return [_row(row) for row in rows]


def get_template(db: Any, template_id: str) -> dict[str, Any] | None:
    ensure_seeded(db)
    row = db.query_one("SELECT * FROM life_templates WHERE id = ?", (template_id,))
    return _row(row) if row is not None else None


def save_template(db: Any, template_id: str, payload: dict[str, Any], *, draft: bool = True) -> bool:
    with db.write():
        return _save_template(db, template_id, payload, draft=draft)


def _save_template(
    db: Any,
    template_id: str,
    payload: dict[str, Any],
    *,
    draft: bool = True,
) -> bool:
    """新建或更新；preserve published when draft=True."""
    ensure_seeded(db)
    template_id = str(template_id or "").strip()[:80]
    if not template_id or not isinstance(payload, dict):
        return False
    body = json.dumps(payload, ensure_ascii=False)
    name = str(payload.get("name") or template_id)
    days = payload.get("days") or []
    weight = int(payload.get("weight") or 1)
    now = datetime.now().isoformat(timespec="seconds")
    existing = db.query_one("SELECT id, published_json FROM life_templates WHERE id = ?", (template_id,))
    _remember_version(db, template_id, "保存草稿" if draft else "保存发布")
    if existing is None:
        db.execute(
            "INSERT INTO life_templates"
            "(id,name,days_json,weight,enabled,draft_json,published_json,created_at,updated_at)"
            " VALUES(?,?,?,?,1,?,?,?,?)",
            (template_id, name, json.dumps(days, ensure_ascii=False), weight, body, body, now, now),
        )
        return True
    if draft:
        db.execute(
            "UPDATE life_templates SET draft_json=?, updated_at=?"
            " WHERE id=?",
            (body, now, template_id),
        )
    else:
        db.execute(
            "UPDATE life_templates SET name=?, days_json=?, weight=?, draft_json=?,"
            " published_json=?, updated_at=? WHERE id=?",
            (name, json.dumps(days, ensure_ascii=False), weight, body, body, now, template_id),
        )
    return True


def publish_template(db: Any, template_id: str) -> bool:
    ensure_seeded(db)
    row = db.query_one("SELECT draft_json FROM life_templates WHERE id = ?", (template_id,))
    if row is None:
        return False
    return save_template(db, template_id, _json_object(row["draft_json"]), draft=False)


def _remember_version(db: Any, template_id: str, reason: str) -> None:
    db.execute("CREATE TABLE IF NOT EXISTS life_template_versions (id INTEGER PRIMARY KEY, template_id TEXT NOT NULL,"
               " at TEXT NOT NULL, reason TEXT NOT NULL, payload_json TEXT NOT NULL)")
    row = db.query_one("SELECT * FROM life_templates WHERE id=?", (template_id,))
    if row:
        db.execute("INSERT INTO life_template_versions(template_id,at,reason,payload_json) VALUES(?,?,?,?)",
                   (template_id, datetime.now().isoformat(timespec="seconds"), reason,
                    json.dumps(dict(row), ensure_ascii=False)))


def template_versions(db: Any, template_id: str) -> list[dict[str, Any]]:
    db.execute("CREATE TABLE IF NOT EXISTS life_template_versions (id INTEGER PRIMARY KEY, template_id TEXT NOT NULL,"
               " at TEXT NOT NULL, reason TEXT NOT NULL, payload_json TEXT NOT NULL)")
    return [dict(row) for row in db.query("SELECT id,at,reason FROM life_template_versions WHERE template_id=? ORDER BY id DESC LIMIT 30", (template_id,))]


def restore_draft(db: Any, template_id: str, version: int) -> bool:
    rows = template_versions(db, template_id)
    if not any(row["id"] == version for row in rows):
        return False
    row = db.query_one("SELECT payload_json FROM life_template_versions WHERE id=? AND template_id=?", (version, template_id))
    saved = _json_object(row["payload_json"])
    return save_template(db, template_id, _json_object(saved["draft_json"]), draft=True)


def editor_options() -> dict[str, Any]:
    seed = _read_seed()
    return {"moods": _moods(seed), "families": _families(seed)}


def set_enabled(db: Any, template_id: str, enabled: bool) -> bool:
    result = db.execute(
        "UPDATE life_templates SET enabled = ?, updated_at = ? WHERE id = ?",
        (1 if enabled else 0, datetime.now().isoformat(timespec="seconds"), template_id),
    )
    return bool(result.rowcount)


def delete_template(db: Any, template_id: str) -> bool:
    ensure_seeded(db)
    _remember_version(db, template_id, "删除前")
    result = db.execute("DELETE FROM life_templates WHERE id = ?", (template_id,))
    return bool(result.rowcount)


def _weekday_key(value: date) -> str:
    return WEEKDAYS[value.weekday()]


def _day_conditions(db, day, world_id):
    rng = random.Random(f"{world_id}:{day}:conditions")
    entry = {}
    notes = []
    weekly_rehearsal = {}
    for calendar_file in (DATA_PATH.with_name("life_calendar.json"), db.path.parent / "life_calendar.json"):
        if not calendar_file.is_file():
            continue
        try:
            calendar = _json_object(calendar_file.read_text(encoding="utf-8-sig"))
        except OSError:
            log.warning("校历读取失败：%s", calendar_file)
            calendar = {}
        if isinstance(calendar.get("_weekly_rehearsal"), dict):
            weekly_rehearsal = calendar["_weekly_rehearsal"]
        layers = [calendar.get(day.strftime("%m-%d"))]
        if calendar_file.parent == DATA_PATH.parent:
            layers.append(holiday_entry(day))
        layers.append(calendar.get(day.isoformat()))
        for layer in layers:
            if isinstance(layer, dict):
                entry.update(layer)
                if layer.get("occasion"):
                    notes.append(str(layer["occasion"]))
    entry["occasion"] = "".join(dict.fromkeys(notes))
    date_type = entry.get("date_type") or ("节假日" if day.strftime("%m-%d") == "01-01" else "休息日" if day.weekday() >= 5 else "上学日")
    from app.life.school import label
    school = label(db, day)
    if school:
        if school in {"返校", "考试"}:
            date_type = "上学日"
        else:
            date_type = "节假日" if date_type == "节假日" else "休息日"
            entry["occasion"] = entry["occasion"].replace("周末调休补班，今天按上学日安排。", "")
        entry["occasion"] += school + "。"
    condition = entry.get("condition") or rng.choices(["平常","空闲","繁忙","疲惫","轻微不适"], [48,25,17,8,2])[0]
    weather = _json_object(db.get_meta("weather_cache"))
    weather_text = str(weather.get("text") or "") if weather.get("forecast_date") == day.isoformat() else ""
    yesterday = db.query_one("SELECT plan_json FROM life_day_plans WHERE world_id='default' AND date=?",
                             ((day - timedelta(days=1)).isoformat(),))
    prior = _json_object(yesterday["plan_json"]).get("conditions", {}) if yesterday else {}
    if prior.get("special") == "病休" and not entry.get("condition"):
        condition = "恢复中"
    special = entry.get("special") or ("台风" if "台风" in weather_text else
              "病休" if prior.get("condition") == "轻微不适" and rng.random() < .25 else
              rng.choices(["无","集体活动"], [99,1])[0])
    weekdays = weekly_rehearsal.get("weekdays")
    rehearsal = entry.get("rehearsal", weekly_rehearsal if isinstance(weekdays, list) and day.weekday() in weekdays else None)
    if school and special == "集体活动" and not entry.get("special"):
        special = "无"
    return dict(date_type=date_type, school=school, condition=condition, special=special, weather=weather_text,
                occasion=str(entry.get("occasion") or ""), rehearsal=rehearsal if date_type == "上学日" and special == "无" else None)


def _choose_template(db: Any, day: date, world_id: str, conditions=None) -> dict[str, Any] | None:
    ensure_seeded(db)
    rows = [
        _row(row)
        for row in db.query(
            "SELECT * FROM life_templates WHERE enabled = 1 ORDER BY id"
        )
    ]
    conditions = conditions or _day_conditions(db, day, world_id)
    external = conditions["date_type"]
    preferred = {"台风":"typhoon","病休":"sick_leave","重大事件休整":"sick_leave","临时变动":"irregular","集体活动":"group_activity"}.get(conditions["special"])
    if preferred is None and external == "上学日":
        preferred = "rainy_school" if "雨" in conditions["weather"] else "school_busy" if conditions["condition"] == "繁忙" else "school_free"
    elif preferred is None and conditions["condition"] in ("疲惫", "轻微不适", "繁忙"):
        preferred = "holiday_alone"
    allowed = {preferred} if preferred else {"holiday_alone", "holiday_companion"}
    builtins = _read_seed().get("templates", {})
    candidates = [
        item
        for item in rows
        if (item["id"] in allowed and (item["days"] == builtins.get(item["id"], {}).get("days") or _weekday_key(day) in item["days"] or not item["days"]))
        or (item["id"] not in builtins and (not item["days"] or _weekday_key(day) in item["days"]) and conditions["special"] == "无")
    ]
    if not candidates and conditions["special"] == "无":
        candidates = [item for item in rows if item["id"] in ({"school_busy","school_free"} if external == "上学日" else {"holiday_alone","holiday_companion"}) and (not item["days"] or _weekday_key(day) in item["days"])]
    if not candidates:
        return None
    rng = random.Random(f"{world_id}:{day.isoformat()}:template")
    total = sum(max(1, int(item["weight"])) for item in candidates)
    pick = rng.uniform(0, max(1, total))
    cursor = 0.0
    for item in candidates:
        cursor += max(1, int(item["weight"]))
        if pick <= cursor:
            return item
    return candidates[-1]


def _families(seed: dict[str, Any]) -> dict[str, Any]:
    value = seed.get("result_families")
    return value if isinstance(value, dict) else {}


def _moods(seed: dict[str, Any]) -> dict[str, Any]:
    value = seed.get("moods")
    return value if isinstance(value, dict) else {}


def _event_family(event: str) -> str:
    # 旧模板按整段时间绑定结果族，混合活动会把“看书”抽成“叶子发黄”。
    # 这里只纠正明确可识别的内置类别；未知情况不编具体结果，用户自定结果不受此分类限制。
    for words, family in (
        (("测验", "小测", "考试", "听写", "默写"), "RF02"),
        (("练琴", "吉他", "钢琴", "弹琴", "练曲", "琴谱"), "RF08"),
        (("黄瓜", "浇水", "浇花", "花盆", "叶子", "园艺", "种植"), "RF07"),
        (("看书", "读书", "阅读", "小说", "翻书"), "RF09"),
        (("早餐", "午饭", "晚饭", "吃饭", "做饭", "自己做", "吃东西"), "RF06"),
        (("公交", "通学", "赶路", "上学", "回家", "买早餐"), "RF05"),
        (("洗碗", "收拾房", "打扫", "家务", "整理衣"), "RF11"),
        (("睡", "午觉", "补觉", "休息", "发呆", "趴桌"), "RF10"),
        (("复习", "作业", "课", "数学", "英语", "生物", "古文", "笔记", "单词", "历史"), "RF01"),
        (("散步", "逛", "出门", "外出"), "RF13"),
        (("看手机", "听歌", "听雨", "等消息", "独处"), "RF16"),
    ):
        if any(word in event for word in words):
            return family
    return ""


def result_applicable(phase: dict[str, Any]) -> bool:
    if phase.get("custom_outcome") or phase.get("result_generic"):
        return True
    family = _event_family(str(phase.get("event") or ""))
    return bool(family and family == phase.get("family"))


def _related_weight(event: str, detail: str) -> int:
    motifs = (("琴","谱","弦","拨片"), ("黄瓜","叶","藤","园艺"), ("书","书签","翻页"),
              ("同桌","同学","邻座"), ("题","算式","解题"), ("杯","喝水","温水"),
              ("枕","被角","床"), ("指路","路标","岔口","路线"))
    return 1 + 5 * sum(any(w in event for w in words) and any(w in detail for w in words) for words in motifs)


def build_plan(db: Any, world_id: str, day: date) -> dict[str, Any] | None:
    conditions = _day_conditions(db, day, world_id)
    template = _choose_template(db, day, world_id, conditions)
    if template is None:
        return None
    payload = template["published"] or template["draft"]
    phases = payload.get("phases") if isinstance(payload, dict) else None
    if not isinstance(phases, list):
        return None
    seed = _read_seed()
    families = _families(seed)
    moods = _moods(seed)
    rng = random.Random(f"{world_id}:{day.isoformat()}:{template['id']}:plan")
    used_events: set[str] = set()
    history = recent_steps(db, day)
    used_stories = set()
    plan_phases: list[dict[str, Any]] = []
    for phase in phases:
        if not isinstance(phase, dict):
            continue
        if phase.get("enabled") is False:
            continue
        events = [str(item) for item in phase.get("events") or [] if str(item).strip()]
        if not events:
            continue
        available = [item for item in events if item not in used_events] or events
        continuing = {event for key,(p,_) in history.items() if key not in used_stories and p["story_step"] < 2
                      for event in STORIES[key][0]}
        event = rng.choices(available, weights=[4 if e in continuing else 1 for e in available])[0]
        used_events.add(event)
        custom = isinstance(phase.get("outcomes"), list)
        family = str(phase.get("family") or "RF01") if custom else _event_family(event)
        family_data = families.get(family) if isinstance(families.get(family), dict) else {}
        results = phase.get("outcomes") if isinstance(phase.get("outcomes"), list) else family_data.get("results", [])
        result = rng.choices(results, weights=[_related_weight(event, r["text"]) for r in results])[0] if results else {"id": "R1", "text": "「{event}」结束了。", "moods": ["calm"]}
        mood_ids = [str(item) for item in result.get("moods") or [] if str(item) in moods]
        mood_id = rng.choice(mood_ids) if mood_ids else "calm"
        mood_data = moods.get(mood_id) or {"label": "平静", "text": "没什么波动"}
        if phase.get("feelings"):
            candidates = phase["feelings"]
            preferred = set(mood_ids)
            if not preferred:
                if any(w in result["text"] for w in ("问号","卡在","漏","没想通","还累")):
                    preferred.update(("confused","worried","tired","focused"))
                elif any(w in result["text"] for w in ("清楚","记清","顺利","舒服","弄清","找回","找到")):
                    preferred.update(("calm","quiet_happy","relieved","focused"))
            feeling = rng.choices(candidates, weights=[6 if f["id"] in preferred else 1 for f in candidates])[0]
            mood_id, mood_data = feeling["id"], feeling
        plan_phases.append(
            {
                "phase_id": str(phase.get("id") or ""),
                "start": str(phase.get("start") or ""),
                "end": str(phase.get("end") or ""),
                "label": str(phase.get("label") or ""),
                "event": event,
                "location": phase_location({**phase, "event": event}, template["id"]),
                "experience": rng.choices(phase["experiences"], weights=[_related_weight(event, e) for e in phase["experiences"]])[0] if phase.get("experiences") else "",
                "setting": phase.get("setting", ""),
                "event_id": str(phase.get("id") or ""),
                "family": family,
                "calendar_default": phase.get("id") in template["calendar_defaults"],
                "custom_outcome": custom,
                "result_generic": not custom and not family,
                "result_id": str(result.get("id") or ""),
                "result_text": str(result.get("text") or "").replace("{event}", event),
                "mood_id": mood_id,
                "mood_label": str(result.get("mood_label") or mood_data.get("label") or "") if custom or family else "",
                "mood_text": str(result.get("mood_text") or mood_data.get("text") or "") if custom or family else "",
                **{key: phase[key] for key in ("is_free", "reply_delay_mult") if key in phase},
            }
        )
        if phase.get("setting") and conditions["special"] not in ("病休","重大事件休整","台风"):
            add_step(plan_phases[-1], history, used_stories)
    name = template["name"]
    if conditions["special"] == "重大事件休整":
        name = "重大事件后的休整日"
        for p in plan_phases:
            p["setting"] = "今天需要把整天留给休整。睦先照顾吃饭和休息这样的小事，事情的来由只依照已经知道的消息。"
            p["label"] = {"morning":"缓慢起身","lunch":"午餐","evening":"晚餐"}.get(p["phase_id"], p["label"])
    return {
        "conditions": conditions,
        "template_id": template["id"],
        "template_name": name,
        "date": day.isoformat(),
        "seed": f"{world_id}:{day.isoformat()}:{template['id']}",
        "phases": plan_phases,
    }


def get_plan(
    db: Any, world_id: str, day: date, *, force: bool = False
) -> dict[str, Any] | None:
    # 作息属于角色本人；记忆分区只隔离关系，不复制一个人当天的经历。
    # 旧分区日程保留作历史，不删除或覆盖。
    world_id = "default"
    if not force:
        row = db.query_one(
            "SELECT plan_json FROM life_day_plans WHERE world_id = ? AND date = ?",
            (world_id, day.isoformat()),
        )
        if row is not None:
            payload = _json_object(row["plan_json"])
            from app.life.adaptive import effective

            return _with_locations(effective(db, payload or None))
    plan = build_plan(db, world_id, day)
    if plan is None:
        return None
    now = datetime.now().isoformat(timespec="seconds")
    db.execute(
        "INSERT INTO life_day_plans(world_id,date,template_id,seed,plan_json,created_at,updated_at)"
        " VALUES(?,?,?,?,?,?,?)"
        " ON CONFLICT(world_id,date) DO UPDATE SET template_id=excluded.template_id,"
        " seed=excluded.seed, plan_json=excluded.plan_json, updated_at=excluded.updated_at",
        (
            world_id,
            day.isoformat(),
            plan["template_id"],
            plan["seed"],
            json.dumps(plan, ensure_ascii=False),
            now,
            now,
        ),
    )
    from app.life.adaptive import effective

    return _with_locations(effective(db, plan))


def _with_locations(plan: dict[str, Any] | None) -> dict[str, Any] | None:
    if not plan:
        return plan
    # 旧日程按原阶段补齐地点，保留数据库中的计划及经历。
    return {**plan, "phases": [
        {**phase, "location": phase_location(phase, plan["template_id"])}
        for phase in plan["phases"]
    ]}


def _time(value: str) -> time | None:
    try:
        hour, _, minute = str(value).partition(":")
        return time(int(hour), int(minute))
    except (TypeError, ValueError):
        return None


def current_phase(plan: dict[str, Any] | None, now: datetime) -> dict[str, Any] | None:
    if not plan:
        return None
    value = now.hour * 60 + now.minute
    phases = plan.get("phases") or []
    for phase in phases:
        start = _time(phase.get("start"))
        end = _time(phase.get("end"))
        start = start.hour * 60 + start.minute if start is not None else None
        end = 1440 if phase.get("end") == "24:00" else (end.hour * 60 + end.minute if end is not None else None)
        if start is None or end is None:
            continue
        matches = start <= value < end if end > start else value >= start or value < end
        if matches:
            return phase
    return None


def context_line(db: Any, world_id: str, now: datetime, *, own_phase=None, resolved=None) -> str:
    plan = resolved if resolved is not None else get_plan(db, world_id, now.date())
    phase = current_phase(plan, now)
    c = (plan or {}).get("conditions") or _day_conditions(db, now.date(), world_id)
    c = dict(c)
    background = "，".join(str(c[k]) for k in ("date_type","occasion","condition","special") if c.get(k) and c[k] != "无")
    if phase and phase.get("journey"):
        return f"【同行】{phase['location']}，{phase['event']}。沿用已知环境，等他说明下一站。"
    if phase and phase.get("autonomous"):
        own_phase = {"activity": phase["event"], "location": phase["location"]}
    if own_phase:
        return f"【生活背景】{background}。现在正在{own_phase['activity']}，地点是{own_phase['location']}。这件事仍在进行，按眼前的话题决定要不要提起。"
    if phase is None:
        return f"【今日背景】{background}。" if c.get("occasion") else ""
    weather = _json_object(db.get_meta("weather_cache"))
    sky = weather.get("text") if weather.get("forecast_date") == now.date().isoformat() else c.get("weather")
    weather_note = f"今日天气{sky}。" if sky else ""
    outside = phase.get("phase_id") in ("commute","after_school","assembly","return","activity","free")
    if sky:
        if "台风" in sky:
            weather_note += "有遮蔽处就留在那里，室外活动暂缓。"
        elif "雪" in sky:
            weather_note += "脚下容易打滑，步子缩短一些。" if outside else "从屋里看雪，窗外的反光比平日亮。"
        elif "雨" in sky:
            weather_note += "走路时避开路沿的积水，收伞后让湿伞离书包远一点。" if outside else "窗外的雨声把屋内的声音衬得更近，东西尽量放在干燥处。"
        elif "晴" in sky and 8 <= now.hour < 16:
            weather_note += "经过开阔处时会留意哪边遮阳。" if outside else "需要看清细小的字或纹路时，她愿意借一点自然光。"
        elif ("阴" in sky or "云" in sky) and 8 <= now.hour < 16:
            weather_note += "光线柔和，远处的颜色不太分明。" if outside else "屋里可能偏暗，看细处时将东西移到光线好一点的地方。"
    pace = {"恢复中":"昨天因病休息，今天刚恢复，先试日常的小事，有点累就停。","疲惫":"今天做事一小段就歇手，能坐时先坐下。","轻微不适":"保留必要安排，略去费力的部分。","繁忙":"先顾眼前必须做的事，空当很短。","空闲":"有余裕多看一会儿自己喜欢的细节。"}.get(c.get("condition"), "")
    return (
        "【生活背景】"
        f"{background}。{weather_note}{pace}"
        f"现在是 {now:%H:%M}，你在{phase.get('label') or '做自己的事'}。"
        f"正在：{phase.get('event') or ''}。"
        f"{phase.get('setting') or ''}"
        f"当前角色模拟细节：{phase.get('experience') or ''}"
        "阶段尚在进行，不要把预设结果说成已经发生。"
        "结果心情只在阶段实际结束后生效，当前感受以状态与已发生的经历为准。"
        "（这是背景，不要逐条汇报，也不要提模板或系统。）"
    )


def phase_availability(phase: dict[str, Any]) -> tuple[bool, float]:
    text = f"{phase.get('label') or ''}{phase.get('event') or ''}"
    place = phase_location(phase)
    busy = (area(place) == "transit"
            or place == "月之森教室" and "午休" not in text and "课间" not in text
            or any(word in text for word in ("熟睡", "睡眠", "上课", "课堂", "自习", "练琴", "排练", "通学", "路上")))
    free = bool(phase.get("is_free", not busy))
    try:
        delay = max(0.5, min(3.0, float(phase.get("reply_delay_mult", 1.0 if free else 1.8))))
    except (TypeError, ValueError):
        delay = 1.0 if free else 1.8
    return free, delay


def plan_for_web(db: Any, world_id: str, day: date, *, now: datetime | None = None) -> dict[str, Any]:
    plan = get_plan(db, world_id, day)
    now = now or datetime.now()
    return {
        "date": day.isoformat(),
        "plan": plan,
        "phase": current_phase(plan, now) if day == now.date() else None,
        "now": now.isoformat(),
        "revision": plan_revision(plan),
        "adjustments": [dict(row) for row in db.query("SELECT id,phase_id,payload,recorded_at,status FROM life_adjustments WHERE date=? ORDER BY id", (day.isoformat(),))],
        "resultWarnings": {phase["phase_id"]: "旧候选与活动不相符，具体结果待确认" for phase in (plan or {}).get("phases", []) if not result_applicable(phase)},
    }


def plan_revision(plan: dict[str, Any] | None) -> str:
    return hashlib.sha256(json.dumps(plan, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def update_today(db: Any, phases: list[dict[str, Any]], expected_revision: str, now: datetime) -> dict[str, Any]:
    """只替换尚未开始的安排，已发生/正在发生的阶段不可追溯改写。"""
    with db.write():
        plan = get_plan(db, "default", now.date())
        if not plan or plan_revision(plan) != expected_revision:
            raise ValueError("今日日程已变化，请刷新后重新修改")
        hhmm = now.strftime("%H:%M")
        fixed = [phase for phase in plan["phases"] if phase["start"] <= hhmm]
        fixed_by_id = {phase["phase_id"]: phase for phase in fixed}
        changed = {phase["phase_id"]: phase for phase in phases}
        if any(changed.get(key) != phase for key, phase in fixed_by_id.items()):
            raise ValueError("正在进行或已经结束的安排必须保留原样")
        if any(phase["start"] <= hhmm and phase["phase_id"] not in fixed_by_id for phase in phases):
            raise ValueError("新安排只能放在当前时间之后")
        db.execute("CREATE TABLE IF NOT EXISTS life_day_plan_versions (id INTEGER PRIMARY KEY, date TEXT NOT NULL, at TEXT NOT NULL, plan_json TEXT NOT NULL)")
        db.execute("INSERT INTO life_day_plan_versions(date,at,plan_json) VALUES(?,?,?)",
                   (plan["date"], now.isoformat(), json.dumps(plan, ensure_ascii=False)))
        from app.life.adaptive import without_draft

        original = {phase["phase_id"]: phase for phase in plan["phases"]}
        manual = set(plan.get("manual_ids", []))
        manual.update(p["phase_id"] for p in phases if original.get(p["phase_id"]) != p)
        # The web editor clones every field. A replaced activity must not realize its old beat.
        phases = [phase if phase["phase_id"] in fixed_by_id else {
            **(phase if original.get(phase["phase_id"]) == phase else without_draft(phase)),
            "custom_outcome": True,
        } for phase in phases]
        phases = [dict(p, manual_fixed=True) if p["phase_id"] in manual else p for p in phases]
        updated = {**plan, "phases": phases, "edited_at": now.isoformat(), "manual_ids":sorted(manual)}
        db.execute("UPDATE life_day_plans SET plan_json=?,updated_at=? WHERE world_id='default' AND date=?",
                   (json.dumps(updated, ensure_ascii=False), now.isoformat(), plan["date"]))
        db.execute("UPDATE life_adjustments SET status='superseded' WHERE date=? AND status='active'", (plan["date"],))
        return updated


def template_slot(phase: dict[str, Any]) -> ScheduleSlot:
    free, delay = phase_availability(phase)
    return ScheduleSlot(start=_time(phase.get("start")) or time(0), end=_time(phase.get("end")) or time(0),
                        location=phase_location(phase), activity=f"{phase.get('label') or ''}：{phase.get('event') or ''}".strip("："),
                        is_free=free, reply_delay_mult=delay)
