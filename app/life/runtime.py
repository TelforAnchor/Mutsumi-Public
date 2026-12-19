"""生活运行时：把作息表同步进状态，并处理启动/关闭/心跳。

四维自检里的三个（启动补偿、间隔心跳、关闭落盘）都在这里；
「实时自检」在消息管线里（消耗情绪余温、刷新心跳）。

结算只使用本地日程。后台每日导演与自主检定在服务层调度。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from app.core.logging import get_logger
from app.life.schedule import RoutineSchedule, load_schedule
from app.life.threads import advance_due, complete_plan, due_plans, ensure_defaults
from app.life.time import local_time, parse_time

log = get_logger("life.runtime")

META_LAST_ACTIVE = "last_active_at"


@dataclass
class LifeTickReport:
    activity: str = ""
    location: str = ""
    is_free: bool = True
    slot_key: str = ""
    worlds: int = 0
    offline_minutes: int = 0
    events: int = 0
    details: list[str] = field(default_factory=list)

    def summary_line(self) -> str:
        where = f"（{self.location}）" if self.location else ""
        line = f"{self.activity or '发呆'}{where}"
        if self.events:
            line += f"；生活进展 {self.events} 条"
        if self.offline_minutes:
            line += f"；离线 {self.offline_minutes / 60:.1f} 小时"
        return line


class LifeRuntime:
    def __init__(
        self,
        *,
        settings: Any,
        memory: Any,
        data_dir: Path | str,
        schedule: RoutineSchedule | None = None,
    ) -> None:
        self.settings = settings
        self.memory = memory
        self.data_dir = Path(data_dir)
        self._schedule = schedule
        self._defaults_ready = False

    def _now(self, moment: datetime | None = None) -> datetime:
        clock = getattr(self.memory, "clock", None)
        if moment is None and clock is not None:
            moment = clock.now()
        return local_time(moment, str(getattr(self.settings, "timezone", "Asia/Shanghai")))

    # ------------------------------------------------------------------ 工具
    @property
    def schedule(self) -> RoutineSchedule:
        if self._schedule is None:
            self._schedule = load_schedule(self.data_dir)
        return self._schedule

    def reload(self) -> RoutineSchedule:
        self._schedule = load_schedule(self.data_dir)
        return self._schedule

    # ------------------------------------------------------------------ 心跳
    def tick(self, *, now: datetime | None = None) -> LifeTickReport:
        moment = self._now(now)
        from app.life.timeline import resolve, settle

        db = self.memory.db
        world = getattr(self.memory, "world_id", "default")
        enabled = getattr(self.settings, "life_schedule_enabled", True)
        schedule = self.schedule if enabled else self._schedule
        resolved = resolve(db, world, moment, self.settings, schedule)
        stacks = self.memory.all_world_stacks()
        report = LifeTickReport(worlds=len(stacks), slot_key=resolved[-1] if enabled else "manual")
        for index, stack in enumerate(stacks):
            role, events = settle(stack, moment, settings=self.settings, schedule=schedule,
                                  resolved=resolved, record_events=index == 0)
            report.events += events
            if index == 0:
                actual = role.character
                report.activity, report.location, report.is_free = actual.activity, actual.location, actual.is_free
            stack.state.decay_emotion(now=moment)
        if not enabled:
            return report

        # 生活线：首次补默认六条，然后只推进到期的（纯程序）
        try:
            if not self._defaults_ready:
                ensure_defaults(self.memory.db, now=moment)
                self._defaults_ready = True
            self.memory.db.execute(
                "UPDATE life_threads SET stage = ?, stage_index = 0, next_at = NULL"
                " WHERE progression_mode = 'schedule' AND key = 'school' AND paused = 0",
                (report.activity or "上学",),
            )
            report.events += len(advance_due(self.memory.db, now=moment))
            for plan in due_plans(self.memory.db, now=moment, world_id=world):
                if complete_plan(self.memory.db, int(plan["id"]), now=moment):
                    report.events += 1
        except Exception:  # noqa: BLE001
            log.exception("推进生活线失败")
        return report

    def startup(self, *, now: datetime | None = None) -> LifeTickReport:
        moment = self._now(now)
        offline_minutes = self._offline_minutes(moment)
        report = self.tick(now=moment)
        report.offline_minutes = offline_minutes

        # 设备离线只是时间流逝，不作为用户疏远或关系下降的证据。
        self._touch(moment)
        return report

    def shutdown(self, *, now: datetime | None = None) -> None:
        self._touch(self._now(now))

    # ------------------------------------------------------------------ 内部
    def _touch(self, moment: datetime) -> None:
        try:
            self.memory.db.set_meta(META_LAST_ACTIVE, moment.isoformat(timespec="seconds"))
        except Exception:  # noqa: BLE001 - 落盘失败不该阻断停机
            log.exception("记录 last_active_at 失败")

    def _offline_minutes(self, moment: datetime) -> int:
        try:
            raw = self.memory.db.get_meta(META_LAST_ACTIVE)
        except Exception:  # noqa: BLE001
            return 0
        if not raw:
            return 0
        try:
            last = parse_time(raw, timezone=str(getattr(self.settings, "timezone", "Asia/Shanghai")))
        except (TypeError, ValueError):
            return 0
        return int(max(0.0, (moment - last).total_seconds() / 60))
