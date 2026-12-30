"""生活线：默认的几件"她一直在做的事"，按时间推进，并留下可分享的具体事件。

用户定稿的默认线（2026-10-20）：种黄瓜、练吉他、钢琴课、芭蕾课、上学（月之森）、看书。
恐怖片已移除。阶段推进**完全由程序按天数算**，不调用模型；
模型只在"怎么讲"时参与（后续阶段）。

每条线可以挂「标志物」（黄瓜的名字、曲名、书名），
这样她分享的是"小绿今天开花了"，而不是"今天做了点事"。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from app.core.logging import get_logger
from app.life.migrate import ensure_progression_schema
from app.life.progression import transition
from app.life.time import local_time, parse_time
from app.memory.db import Database

log = get_logger("life.threads")


@dataclass(frozen=True)
class Stage:
    name: str
    days: int
    ask: str = ""  # 到这一阶段时她可以问用户的问题


@dataclass
class ThreadSpec:
    key: str
    title: str
    kind: str
    stages: list[Stage]
    anchor_kind: str = ""
    anchor_ask: str = ""


DEFAULT_THREADS: tuple[ThreadSpec, ...] = (
    ThreadSpec(
        "cucumber",
        "阳台的黄瓜",
        "plant",
        [
            Stage("播种", 5, "你想叫它什么？"),
            Stage("发芽", 7),
            Stage("长出真叶", 8),
            Stage("开花", 10, "要不要看看它今天开的花"),
            Stage("结果", 8),
            Stage("采摘", 3, "今天摘了一根，想给你看"),
            Stage("休整", 4),
        ],
        anchor_kind="plant",
        anchor_ask="你想叫它什么？",
    ),
    ThreadSpec(
        "guitar",
        "练吉他",
        "music",
        [
            Stage("找谱", 3),
            Stage("慢练", 7, "这次想听哪首？"),
            Stage("合手", 7),
            Stage("整理练习", 4),
            Stage("准备分享", 3),
        ],
        anchor_kind="song",
        anchor_ask="这次想听哪首？",
    ),
    ThreadSpec(
        "piano",
        "钢琴课",
        "music",
        [Stage("预习", 3), Stage("上课", 2), Stage("练习", 4), Stage("回课", 2)],
        anchor_kind="song",
        anchor_ask="这周的曲子你要听吗？",
    ),
    ThreadSpec(
        "ballet",
        "芭蕾课",
        "body",
        [Stage("上课", 2), Stage("拉伸", 3), Stage("课前练习", 2)],
    ),
    ThreadSpec(
        "school",
        "月之森的日常",
        "school",
        [Stage("通学", 1), Stage("上课", 1), Stage("午休", 1), Stage("放学", 1)],
    ),
    ThreadSpec(
        "reading",
        "在看的书",
        "book",
        [
            Stage("选书", 2, "你想知道我在看什么吗？"),
            Stage("读到一半", 3, "看到一段想讲给你听"),
            Stage("读完", 3, "要我讲结局吗？"),
            Stage("想讲给他听", 2),
        ],
        anchor_kind="book",
        anchor_ask="你想知道我在看什么书吗？",
    ),
)

# 用户明确要求时可以新增的生活线模板（例如"学做饭"）
THREAD_TEMPLATES: dict[str, ThreadSpec] = {
    "cooking": ThreadSpec(
        "cooking",
        "学做饭",
        "skill",
        [
            Stage("挑菜谱", 3, "你想吃什么？"),
            Stage("第一次尝试", 4),
            Stage("失败与改进", 5, "今天炒糊了一点"),
            Stage("像样的一顿", 6),
            Stage("做给他吃", 4),
        ],
        anchor_kind="dish",
        anchor_ask="你想吃什么？",
    ),
}


@dataclass
class LifeThread:
    id: int
    key: str
    title: str
    kind: str
    status: str
    stage: str
    stage_index: int
    stages: list[Stage]
    started_at: str
    next_at: str | None
    paused: bool
    source: str = "default"
    progression_mode: str = "once"
    cycle_no: int = 1
    paused_at: str = ""
    progress: dict[str, Any] = field(default_factory=dict)

    @property
    def is_active(self) -> bool:
        return self.status == "active" and not self.paused

    def summary_line(self) -> str:
        if self.progression_mode == "schedule":
            return f"{self.title}：{self.stage}（按作息循环）"
        return f"{self.title}：{self.stage}（第 {self.cycle_no} 轮，第 {self.stage_index + 1}/{len(self.stages)} 阶段）"


@dataclass
class LifeEvent:
    id: int
    thread_id: int | None
    at: str
    kind: str
    note: str
    shared: bool
    thread_title: str = ""
    event_key: str = ""
    details: dict[str, Any] = field(default_factory=dict)


def _iso(moment: datetime) -> str:
    return local_time(moment).isoformat(timespec="seconds")


def _stages(raw: Any) -> list[Stage]:
    try:
        items = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    out: list[Stage] = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        try:
            out.append(
                Stage(
                    name=str(item.get("name") or ""),
                    days=max(1, int(item.get("days") or 1)),
                    ask=str(item.get("ask") or ""),
                )
            )
        except (TypeError, ValueError):
            continue
    return out


def _json_object(raw: Any) -> dict[str, Any]:
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _row_to_thread(row: Any) -> LifeThread:
    stages = _stages(row["stages_json"])
    if row["key"] == "cucumber" and row["source"] == "default" and row["progression_mode"] == "cycle" and stages and stages[-1].name == "采摘":
        stages.append(Stage("休整", 4))
    progress = _json_object(row["progress_json"])
    return LifeThread(
        id=int(row["id"]),
        key=str(row["key"]),
        title=str(row["title"]),
        kind=str(row["kind"]),
        status=str(row["status"]),
        stage=str(row["stage"]),
        stage_index=int(row["stage_index"]),
        stages=stages,
        started_at=str(row["started_at"]),
        next_at=row["next_at"],
        paused=bool(row["paused"]),
        source=str(row["source"]),
        progression_mode=str(row["progression_mode"]),
        cycle_no=int(row["cycle_no"]),
        paused_at=str(row["paused_at"]),
        progress=progress,
    )


def _stages_payload(spec: ThreadSpec) -> str:
    return json.dumps(
        [{"name": stage.name, "days": stage.days, "ask": stage.ask} for stage in spec.stages],
        ensure_ascii=False,
    )


META_SEEDED = "life_threads_seeded"


def ensure_defaults(db: Database, *, now: datetime | None = None) -> int:
    """只在第一次初始化时补默认生活线。

    和底线一样：每次打开页面都补的话，用户删掉的线会被重新种回来。
    """
    ensure_progression_schema(db, now=now)
    if db.get_meta(META_SEEDED) == "1":
        return 0
    created = _insert_missing_defaults(db, now=now)
    db.set_meta(META_SEEDED, "1")
    return created


def restore_defaults(db: Database, *, now: datetime | None = None) -> int:
    """后台「恢复默认」：把缺的默认生活线补回来。"""
    created = _insert_missing_defaults(db, now=now)
    db.set_meta(META_SEEDED, "1")
    return created


def delete_thread(db: Database, thread_id: int) -> bool:
    """删除一条生活线；账本事件保留（thread_id 置空），不丢历史。"""
    with db.write() as conn:
        row = conn.execute("SELECT id FROM life_threads WHERE id = ?", (thread_id,)).fetchone()
        if row is None:
            return False
        conn.execute("DELETE FROM life_anchors WHERE thread_id = ?", (thread_id,))
        conn.execute("UPDATE life_events SET thread_id = NULL WHERE thread_id = ?", (thread_id,))
        conn.execute("DELETE FROM life_threads WHERE id = ?", (thread_id,))
    return True


def _insert_missing_defaults(db: Database, *, now: datetime | None = None) -> int:
    ensure_progression_schema(db, now=now)
    moment = local_time(now)
    created = 0
    with db.write() as conn:
        for spec in DEFAULT_THREADS:
            exists = conn.execute(
                "SELECT 1 FROM life_threads WHERE key = ?", (spec.key,)
            ).fetchone()
            if exists:
                continue
            first = spec.stages[0]
            conn.execute(
                "INSERT INTO life_threads(key, title, kind, status, stage, stage_index,"
                " stages_json, started_at, next_at, last_advanced_at, source, created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    spec.key,
                    spec.title,
                    spec.kind,
                    "active",
                    first.name,
                    0,
                    _stages_payload(spec),
                    _iso(moment),
                    _iso(moment + timedelta(days=first.days)),
                    _iso(moment),
                    "default",
                    _iso(moment),
                ),
            )
            mode = "schedule" if spec.key == "school" else "cycle"
            conn.execute(
                "UPDATE life_threads SET progression_mode = ?, next_at = CASE WHEN ? = 'schedule' THEN NULL ELSE next_at END WHERE key = ?",
                (mode, mode, spec.key),
            )
            created += 1
    return created


def list_threads(db: Database, *, include_done: bool = False) -> list[LifeThread]:
    ensure_progression_schema(db)
    clause = "" if include_done else " WHERE status = 'active'"
    rows = db.query(
        "SELECT * FROM life_threads" + clause + " ORDER BY CASE kind WHEN 'plant' THEN 0 ELSE 1 END, id"
    )
    return [_row_to_thread(row) for row in rows]


def create_thread(
    db: Database,
    spec: ThreadSpec,
    *,
    now: datetime | None = None,
    source: str = "user",
) -> int:
    """新增一条生活线（用户交代或她自己的新兴趣）。key 冲突时返回已有 id。"""
    ensure_progression_schema(db, now=now)
    moment = local_time(now)
    existing = db.query_one("SELECT id FROM life_threads WHERE key = ?", (spec.key,))
    if existing is not None:
        return int(existing["id"])
    first = spec.stages[0]
    with db.write() as conn:
        cursor = conn.execute(
            "INSERT INTO life_threads(key, title, kind, status, stage, stage_index, stages_json,"
            " started_at, next_at, last_advanced_at, source, created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                spec.key,
                spec.title,
                spec.kind,
                "active",
                first.name,
                0,
                _stages_payload(spec),
                _iso(moment),
                _iso(moment + timedelta(days=first.days)),
                _iso(moment),
                source,
                _iso(moment),
            ),
        )
        return int(cursor.lastrowid or 0)


def _advance_one(db: Database, thread_id: int, moment: datetime, *, force: bool = False) -> LifeEvent | None:
    """一条线的一次原子变化；调用者也可用外层事务合并离线追赶。"""
    with db.write():
        row = db.query_one("SELECT * FROM life_threads WHERE id = ?", (thread_id,))
        if row is None:
            return None
        thread = _row_to_thread(row)
        if not thread.is_active or thread.progression_mode == "schedule" or not thread.next_at or not thread.stages:
            return None
        boundary = moment if force else parse_time(thread.next_at)
        if boundary > moment:
            return None
        index = max(0, min(len(thread.stages) - 1, thread.stage_index))
        anchor = None
        if thread.cycle_no == 1 or thread.progress.get("named_cycle") == thread.cycle_no:
            active_id = thread.progress.get("active_anchor_id")
            if active_id:
                anchor = db.query_one("SELECT name FROM life_anchors WHERE id = ? AND thread_id = ?", (active_id, thread.id))
            else:
                anchor = db.query_one("SELECT name FROM life_anchors WHERE thread_id = ? ORDER BY id DESC LIMIT 1", (thread.id,))
        named_title = f"{thread.title}（{anchor['name']}）" if anchor is not None else thread.title
        change = transition(
            key=thread.key, title=named_title, mode=thread.progression_mode,
            index=index, cycle=thread.cycle_no, stages=thread.stages,
            progress=thread.progress, boundary=boundary,
        )
        db.execute(
            "UPDATE life_threads SET stage = ?, stage_index = ?, cycle_no = ?, progress_json = ?,"
            " status = ?, next_at = ?, last_advanced_at = ? WHERE id = ?",
            (thread.stages[change.index].name, change.index, change.cycle,
             json.dumps(change.progress, ensure_ascii=False), "done" if change.done else "active",
             _iso(change.next_at) if change.next_at else None, _iso(boundary), thread.id),
        )
        event_key = f"life:{thread.id}:{thread.cycle_no}:{index}:{_iso(boundary)}"
        event = _record(
            db, thread.id, boundary, "advance", change.note, event_key=event_key,
            details={"source": "simulation", "cycle": change.cycle, "stage": thread.stages[change.index].name},
        )
        return event


def advance_due(db: Database, *, now: datetime | None = None) -> list[LifeEvent]:
    """按旧计划边界补算，离线进展合并为每条线一条待分享摘要。"""
    moment = local_time(now)
    ensure_progression_schema(db, now=moment)
    rows = db.query(
        "SELECT id, next_at FROM life_threads WHERE status = 'active' AND paused = 0"
        " AND progression_mode <> 'schedule' AND next_at IS NOT NULL ORDER BY next_at"
    )
    events: list[LifeEvent] = []
    for row in rows:
        try:
            if parse_time(str(row["next_at"])) > moment:
                continue
        except (TypeError, ValueError):
            log.warning("生活线时间无效，保留记录待修正: id=%s", row["id"])
            continue
        with db.write():
            produced: list[LifeEvent] = []
            # 上限使极长离线分批追赶，不阻塞个人电脑启动。
            for _ in range(256):
                event = _advance_one(db, int(row["id"]), moment)
                if event is None:
                    break
                produced.append(event)
            if len(produced) > 1:
                db.execute_many("UPDATE life_events SET shareable = 0 WHERE id = ?", [(item.id,) for item in produced])
                current = db.query_one("SELECT * FROM life_threads WHERE id = ?", (row["id"],))
                thread = _row_to_thread(current)
                event = _record(
                    db, thread.id, moment, "catchup",
                    f"{thread.title}这段时间有 {len(produced)} 次进展，现在是第 {thread.cycle_no} 轮「{thread.stage}」。",
                    event_key=f"catchup:{produced[-1].event_key}",
                    details={"source": "simulation", "from": produced[0].at, "through": produced[-1].at, "transitions": len(produced), "stage": thread.stage},
                )
                events.append(event)
            else:
                events.extend(produced)
    return events


def _record(
    db: Database, thread_id: int | None, moment: datetime, kind: str, note: str,
    *, event_key: str = "", details: dict[str, Any] | None = None,
) -> LifeEvent:
    ensure_progression_schema(db, now=moment)
    iso = _iso(moment)
    cursor = db.execute(
        "INSERT INTO life_events(thread_id, at, kind, note, shareable, shared, created_at, event_key, details_json)"
        " VALUES(?,?,?,?,1,0,?,?,?)",
        (thread_id, iso, kind, note[:300], iso, event_key, json.dumps(details or {"source": "simulation"}, ensure_ascii=False)),
    )
    return LifeEvent(
        id=int(cursor.lastrowid or 0), thread_id=thread_id, at=iso, kind=kind,
        note=note[:300], shared=False, event_key=event_key, details=details or {"source": "simulation"},
    )


def add_anchor(
    db: Database, thread_id: int, *, name: str, kind: str = "object",
    named_by: str = "her", now: datetime | None = None,
) -> int | None:
    """保留历史名字，同时记录名字属于当前哪一轮对象。"""
    cleaned = str(name or "").strip()[:40]
    if not cleaned:
        return None
    ensure_progression_schema(db, now=now)
    moment = _iso(local_time(now))
    with db.write():
        thread = db.query_one("SELECT cycle_no, progress_json FROM life_threads WHERE id = ?", (thread_id,))
        if thread is None:
            return None
        existing = db.query_one("SELECT id FROM life_anchors WHERE thread_id = ? AND name = ?", (thread_id, cleaned))
        if existing is not None:
            db.execute(
                "UPDATE life_anchors SET named_by = ?, last_mentioned_at = ? WHERE id = ?",
                (named_by, moment, int(existing["id"])),
            )
            anchor_id = int(existing["id"])
        else:
            cursor = db.execute(
                "INSERT INTO life_anchors(thread_id, kind, name, named_by, created_at) VALUES(?,?,?,?,?)",
                (thread_id, kind, cleaned, named_by, moment),
            )
            anchor_id = int(cursor.lastrowid or 0)
        progress = _json_object(thread["progress_json"])
        progress["named_cycle"] = int(thread["cycle_no"])
        progress["active_anchor_id"] = anchor_id
        db.execute("UPDATE life_threads SET progress_json = ? WHERE id = ?", (json.dumps(progress), thread_id))
        return anchor_id


def anchors_for(db: Database, thread_id: int) -> list[dict[str, Any]]:
    rows = db.query(
        "SELECT id, kind, name, named_by FROM life_anchors WHERE thread_id = ? ORDER BY id",
        (thread_id,),
    )
    return [dict(row) for row in rows]


def pending_shares(db: Database, *, limit: int = 5, world_id: str = '', exclude_kinds: tuple[str, ...] = ()) -> list[LifeEvent]:
    """还没讲过的生活进展（按时间倒序取最近的）。"""
    ensure_progression_schema(db)
    exclude = " AND e.kind NOT IN (" + ",".join("?" for _ in exclude_kinds) + ")" if exclude_kinds else ""
    rows = db.query(
        "SELECT e.*, COALESCE(t.title, '') AS thread_title FROM life_events e"
        " LEFT JOIN life_threads t ON t.id = e.thread_id"
        " WHERE e.shareable = 1 AND e.shared = 0"
        " AND (COALESCE(json_extract(e.details_json,'$.world_id'),'')='' OR json_extract(e.details_json,'$.world_id')=?)"
        + exclude + " ORDER BY e.id DESC LIMIT ?",
        (world_id, *exclude_kinds, limit),
    )
    return [
        LifeEvent(
            id=int(row["id"]),
            thread_id=row["thread_id"],
            at=str(row["at"]),
            kind=str(row["kind"]),
            note=str(row["note"]),
            shared=bool(row["shared"]),
            thread_title=str(row["thread_title"]),
            event_key=str(row["event_key"]),
            details=_json_object(row["details_json"]),
        )
        for row in rows
    ]


def recent_materials(db: Database, *, world_id: str, now: datetime, limit: int = 8) -> list[LifeEvent]:
    """近期角色素材；观察另由感知上下文提供，不能挤掉角色自己的经历。"""
    result = []
    for event in pending_shares(db, limit=100, world_id=world_id, exclude_kinds=("observation", "media")):
        try:
            age = (local_time(now) - local_time(datetime.fromisoformat(event.at))).total_seconds()
        except (ValueError, TypeError):
            continue
        if 0 <= age <= 86400:
            result.append(event)
            if len(result) >= limit:
                break
    return result


def mark_shared(db: Database, event_ids: list[int]) -> int:
    if not event_ids:
        return 0
    placeholders = ",".join("?" * len(event_ids))
    cursor = db.execute(
        f"UPDATE life_events SET shared = 1 WHERE id IN ({placeholders})", event_ids
    )
    return int(cursor.rowcount or 0)


def record_reply_materials(db: Database, turn, outgoing: str, now: datetime) -> None:
    if (turn.delivery_meta.get("delivery_status") != "confirmed" or not outgoing
            or outgoing != "\n".join(turn.reply.outgoing_bubbles())):
        return
    offered = turn.context_manifest.get("offered_materials", ())
    record_delivery(db, [eid for eid in turn.reply.material_ids if eid in offered], now)


def record_delivery(db: Database, event_ids: list[int], now: datetime) -> None:
    """Only for explicit material references in fully confirmed deliveries."""
    if not event_ids:
        return
    at = now.isoformat()
    with db.write():
        mark_shared(db, event_ids)
        db.execute(
            "INSERT OR IGNORE INTO life_events(at,kind,note,shareable,shared,created_at,event_key,details_json) "
            "SELECT ?,'material_delivered','已在对话中引用',0,1,?,'told:'||id,"
            "json_object('world_id',json_extract(details_json,'$.world_id'),'source_id',id) "
            "FROM life_events WHERE id IN (SELECT value FROM json_each(?)) AND shareable=1 "
            "AND kind IN ('reading_found','practice_finished','personal_moment') AND json_valid(details_json)",
            (at, at, json.dumps(event_ids)))


def _pieces(note: str) -> set[str]:
    """把一句进展拆成可匹配的短语：标题、阶段名、关键词。"""
    import re

    raw = str(note or "")
    parts = {piece.strip() for piece in re.split(r"[：:；;，,。、「」\s]+", raw)}
    parts |= set(re.findall(r"[\u4e00-\u9fffA-Za-z0-9]{2,12}", raw))
    return {piece for piece in parts if 2 <= len(piece) <= 20}


def mark_shared_for_text(db: Database, events: list[LifeEvent], text: str) -> int:
    """新进展要求提到具体阶段，不能仅提“黄瓜”就消耗多个里程碑。

    全部标记会把没讲过的进展也藏起来；一条都不标会让她反复讲同一件事。
    """
    spoken = str(text or "")
    if not spoken:
        return 0
    hit = [
        event.id
        for event in events
        if (
            str(event.details.get("stage") or "") in spoken
            if event.details.get("stage")
            else any(piece in spoken for piece in _pieces(event.note))
        )
    ]
    return mark_shared(db, hit)


def force_advance(db: Database, thread_id: int, *, now: datetime | None = None) -> LifeEvent | None:
    """只推进指定线；暂停与作息线不通过此入口推进。"""
    moment = local_time(now)
    ensure_progression_schema(db, now=moment)
    with db.write():
        row = db.query_one("SELECT * FROM life_threads WHERE id = ?", (thread_id,))
        if row is not None and row["status"] == "done" and row["progression_mode"] == "cycle":
            thread = _row_to_thread(row)
            if not thread.stages:
                return None
            cycle = thread.cycle_no + 1
            db.execute(
                "UPDATE life_threads SET status = 'active', stage = ?, stage_index = 0, cycle_no = ?,"
                " started_at = ?, next_at = ?, last_advanced_at = ?, progress_json = ? WHERE id = ?",
                (thread.stages[0].name, cycle, _iso(moment), _iso(moment + timedelta(days=thread.stages[0].days)),
                 _iso(moment), json.dumps({"version": 1, "previous_outcome": "旧轮已完成"}, ensure_ascii=False), thread_id),
            )
            return _record(db, thread_id, moment, "cycle_start", f"{thread.title}开始第 {cycle} 轮：{thread.stages[0].name}。",
                           event_key=f"cycle_start:{thread_id}:{cycle}", details={"source": "simulation", "cycle": cycle})
        return _advance_one(db, thread_id, moment, force=True)


def set_paused(db: Database, thread_id: int, paused: bool, *, now: datetime | None = None) -> bool:
    ensure_progression_schema(db, now=now)
    moment = local_time(now)
    with db.write():
        row = db.query_one("SELECT * FROM life_threads WHERE id = ?", (thread_id,))
        if row is None:
            return False
        if bool(row["paused"]) == paused:
            return True
        next_at = row["next_at"]
        if not paused and row["paused_at"] and next_at:
            duration = max(timedelta(0), moment - parse_time(str(row["paused_at"])))
            next_at = _iso(parse_time(str(next_at)) + duration)
        db.execute(
            "UPDATE life_threads SET paused = ?, paused_at = ?, next_at = ? WHERE id = ?",
            (1 if paused else 0, _iso(moment) if paused else "", next_at, thread_id),
        )
    return True


# ------------------------------------------------------------------ 动态生活

def _slug(text: str) -> str:
    import hashlib

    return "custom_" + hashlib.md5(str(text).encode("utf-8")).hexdigest()[:8]


GENERIC_STAGES: tuple[Stage, ...] = (
    Stage("开始尝试", 4),
    Stage("慢慢练习", 7),
    Stage("有点样子", 7),
    Stage("做给他看", 4),
)


def create_custom_thread(
    db: Database,
    title: str,
    *,
    kind: str = "skill",
    now: datetime | None = None,
    max_active: int = 6,
) -> int | None:
    """从对话里新建一条生活线（"你最近在学做饭"）。

    上限 6 条；标题重复时复用已有线。返回新 id，超限返回 None。
    """
    cleaned = str(title or "").strip()[:30]
    if not cleaned:
        return None
    key = _slug(cleaned)
    existing = db.query_one("SELECT id FROM life_threads WHERE key = ?", (key,))
    if existing is not None:
        return int(existing["id"])
    active = int(
        db.scalar("SELECT COUNT(*) FROM life_threads WHERE status = 'active' AND key LIKE 'custom\\_%' ESCAPE '\\'", default=0) or 0
    )
    if active >= max_active:
        return None
    spec = ThreadSpec(key, cleaned, kind, list(GENERIC_STAGES))
    return create_thread(db, spec, now=now, source="conversation")


def record_note(
    db: Database, note: str, *, now: datetime | None = None, thread_title: str = ""
) -> int | None:
    """记一条生活小事（不一定属于某条线）。"""
    cleaned = str(note or "").strip()[:200]
    if not cleaned:
        return None
    thread_id = None
    if thread_title:
        row = db.query_one("SELECT id FROM life_threads WHERE title = ?", (thread_title,))
        if row is not None:
            thread_id = int(row["id"])
    event = _record(db, thread_id, local_time(now), "note", cleaned)
    return event.id


def add_plan(
    db: Database, at: datetime, action: str, *, location: str = "",
    now: datetime | None = None, max_days: int = 7, execution_kind: str | None = None, world_id: str = '',
) -> int | None:
    """动态安排保留待办；仅明确标为 simulated 的角色日常可以按时完成。"""
    ensure_progression_schema(db, now=now)
    moment = local_time(now)
    at = local_time(at)
    cleaned = str(action or "").strip()[:100]
    if not cleaned:
        return None
    if not 0 <= (at - moment).total_seconds() <= max_days * 86400:
        return None
    if execution_kind is None:
        from app.life.arrangements import classify_arrangement
        execution_kind = classify_arrangement(cleaned)
    if execution_kind not in {"simulated", "tool", "pending_review"}:
        raise ValueError("未知安排类型")
    note = cleaned + (f"（{location}）" if location else "")
    cursor = db.execute(
        "INSERT INTO life_events(thread_id, at, kind, note, shareable, shared, created_at, details_json)"
        " VALUES(NULL,?,?,?,0,0,?,?)",
        (_iso(at), "plan", note, _iso(moment), json.dumps({"execution_kind": execution_kind, "source": "planned",
                                                        "world_id": world_id if execution_kind != 'simulated' else ''})),
    )
    return int(cursor.lastrowid or 0)


def due_plans(db: Database, *, now: datetime | None = None, world_id: str | None = None) -> list[dict[str, Any]]:
    ensure_progression_schema(db, now=now)
    moment = local_time(now)
    rows = db.query("SELECT * FROM life_events WHERE kind = 'plan' AND shared = 0 ORDER BY at")
    due = []
    for row in rows:
        try:
            details = _json_object(row['details_json'])
            if world_id is not None and details.get('world_id') and details['world_id'] != world_id:
                continue
            if parse_time(str(row["at"])) <= moment:
                from app.life.arrangements import classify_arrangement

                due.append({**dict(row), 'classification': classify_arrangement(row['note'])})
        except (TypeError, ValueError):
            log.warning("安排时间无效，保留待修正: id=%s", row["id"])
    return due


def complete_plan(db: Database, event_id: int, *, now: datetime | None = None) -> bool:
    """完成有明确模拟类型的生活安排。工具或来源未知的安排保持待执行。"""
    ensure_progression_schema(db, now=now)
    with db.write():
        row = db.query_one("SELECT * FROM life_events WHERE id = ? AND kind = 'plan'", (event_id,))
        if row is None or _json_object(row["details_json"]).get("execution_kind") != "simulated":
            return False
        if parse_time(str(row["at"])) > local_time(now):
            return False
        details = _json_object(row["details_json"])
        details.update({"source": "simulation", "completed_at": _iso(local_time(now))})
        db.execute(
            "UPDATE life_events SET kind = 'plan_done', shared = 0, shareable = 1, details_json = ? WHERE id = ?",
            (json.dumps(details, ensure_ascii=False), event_id),
        )
    return True


def review_plan(db: Database, event_id: int, *, action: str, result: str = "", now: datetime | None = None) -> bool:
    """显式处理遗留安排；模拟与用户提供的实际结果具有不同来源。"""
    with db.write():
        row = db.query_one("SELECT * FROM life_events WHERE id=? AND kind='plan'", (event_id,))
        if row is None:
            return False
        details = _json_object(row["details_json"])
        details["reviewed_at"] = _iso(local_time(now))
        if action == "simulate":
            from app.life.arrangements import classify_arrangement
            if classify_arrangement(row['note']) != 'simulated':
                raise ValueError('此安排涉及工具、共同约定或来源不明，请录入实际结果或保留待办')
            if any(word in row["note"] for word in ("查资料", "搜索", "上网", "下载", "新闻", "查天气", "查询")):
                raise ValueError("此安排需要实际工具结果，请完成后在网页录入结果")
            details.update(execution_kind="simulated", source="user_reviewed_simulation")
            kind, shareable = "plan", 0
        elif action == "record":
            if not result.strip():
                raise ValueError("请填写你确认的实际完成结果")
            details.update(source="user_report", result=result.strip()[:1000], completed_at=_iso(local_time(now)))
            kind, shareable = "plan_done", 1
        elif action == "cancel":
            details["source"] = "user_cancelled"
            kind, shareable = "plan_cancelled", 0
        else:
            raise ValueError("未知处理方式")
        note = f"{row['note']}；用户确认的结果：{result.strip()[:500]}" if action == "record" else row["note"]
        db.execute("UPDATE life_events SET kind=?,shareable=?,note=?,details_json=? WHERE id=?",
                   (kind, shareable, note, json.dumps(details, ensure_ascii=False), event_id))
    return True
