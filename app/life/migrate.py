"""生活进度的兼容升级：只补列，旧对象及账本不删除。"""

from __future__ import annotations

import json
from datetime import datetime

from app.life.time import local_time
from app.memory.db import Database

THREAD_COLUMNS = {
    "progression_mode": "TEXT NOT NULL DEFAULT 'once'",
    "cycle_no": "INTEGER NOT NULL DEFAULT 1",
    "paused_at": "TEXT NOT NULL DEFAULT ''",
    "progress_json": "TEXT NOT NULL DEFAULT '{}'",
}
EVENT_COLUMNS = {
    "event_key": "TEXT NOT NULL DEFAULT ''",
    "details_json": "TEXT NOT NULL DEFAULT '{}'",
}
MIGRATION_KEY = "life_progression_version"
CYCLIC_KEYS = {"cucumber", "guitar", "piano", "ballet", "reading"}


def ensure_progression_schema(db: Database, *, now: datetime | None = None) -> None:
    if db.get_meta(MIGRATION_KEY) == "1":
        return
    moment = local_time(now).isoformat(timespec="seconds")
    with db.write() as conn:
        for table, columns in (("life_threads", THREAD_COLUMNS), ("life_events", EVENT_COLUMNS)):
            present = {str(row["name"]) for row in conn.execute(f"PRAGMA table_info({table})")}
            for name, definition in columns.items():
                if name not in present:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_life_events_key ON life_events(event_key)"
            " WHERE event_key <> ''"
        )
        # 已经完成的旧线仍保持完成。切换到下一轮需用户显式恢复，防止擅自复活。
        for key in CYCLIC_KEYS:
            conn.execute(
                "UPDATE life_threads SET progression_mode = 'cycle' WHERE key = ? AND source = 'default'",
                (key,),
            )
        school = conn.execute("SELECT id, status, progress_json FROM life_threads WHERE key = 'school' AND source = 'default'").fetchone()
        if school is not None:
            try:
                progress = json.loads(school["progress_json"])
            except (TypeError, ValueError):
                progress = {}
            if not isinstance(progress, dict):
                progress = {}
            progress.setdefault("legacy_status", school["status"])
            conn.execute(
                "UPDATE life_threads SET progression_mode = 'schedule', status = 'active', next_at = NULL, progress_json = ? WHERE id = ?",
                (json.dumps(progress), school["id"]),
            )
        for row in conn.execute("SELECT id, stage, stages_json, progress_json FROM life_threads WHERE key = 'guitar' AND source = 'default'"):
            try:
                stages = json.loads(row["stages_json"])
                progress = json.loads(row["progress_json"])
            except (TypeError, ValueError):
                continue
            if not isinstance(stages, list) or not isinstance(progress, dict):
                continue
            names = {"录音": "整理练习", "弹给他听": "准备分享"}
            changed = False
            for stage in stages:
                if isinstance(stage, dict) and stage.get("name") in names:
                    stage["name"] = names[stage["name"]]
                    changed = True
            if changed:
                progress["legacy_stage"] = row["stage"]
                conn.execute(
                    "UPDATE life_threads SET stages_json = ?, stage = ?, progress_json = ? WHERE id = ?",
                    (json.dumps(stages, ensure_ascii=False), names.get(row["stage"], row["stage"]),
                     json.dumps(progress, ensure_ascii=False), row["id"]),
                )
        conn.execute(
            "UPDATE life_threads SET paused_at = ? WHERE paused = 1 AND paused_at = ''", (moment,)
        )
        # 旧版计划完成仅说明曾按时间模拟，不追认为真实搜索或录音成功。
        conn.execute(
            "UPDATE life_events SET details_json = ?, shareable = 0 WHERE kind = 'plan_done' AND details_json = '{}'",
            (json.dumps({"source": "legacy_time_simulation"}),),
        )
        db.set_meta(MIGRATION_KEY, "1")
