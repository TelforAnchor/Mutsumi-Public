"""她的 24 小时作息（纯程序，0 token）。

用户定稿（2026-10-20）：居家为主，上学地点是**月之森**；
周三晚钢琴课、周六上午芭蕾课；恐怖片从兴趣里移除。

文件：`data/routine_schedule.json`。文件坏了就用内置默认表，**绝不阻止启动**。
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, time
from pathlib import Path
from typing import Any

log = logging.getLogger("mutsumi.life.schedule")

DEFAULT_SCHEDULE: dict[str, Any] = {
    "version": 1,
    "weekday": [
        {"start": "00:00", "end": "07:00", "location": "卧室", "activity": "熟睡中", "reply_delay_mult": 5.0, "is_free": False},
        {"start": "07:00", "end": "08:10", "location": "家中/通学路上", "activity": "洗漱、给阳台的黄瓜浇水、去月之森", "reply_delay_mult": 1.5, "is_free": False},
        {"start": "08:10", "end": "12:10", "location": "月之森", "activity": "上课中（偶尔盯着窗外发呆）", "reply_delay_mult": 2.5, "is_free": False},
        {"start": "12:10", "end": "13:10", "location": "月之森 天台/花坛", "activity": "午休，独自吃饭并照看花坛", "reply_delay_mult": 1.0, "is_free": True},
        {"start": "13:10", "end": "15:40", "location": "月之森", "activity": "下午的课", "reply_delay_mult": 2.5, "is_free": False},
        {"start": "15:40", "end": "17:30", "location": "回家路上", "activity": "慢慢走回家", "reply_delay_mult": 1.2, "is_free": False},
        {"start": "17:30", "end": "18:30", "location": "家中", "activity": "吃晚饭", "reply_delay_mult": 1.0, "is_free": True},
        {"start": "18:30", "end": "21:00", "location": "自己的房间", "activity": "练吉他、看书", "reply_delay_mult": 0.8, "is_free": True},
        {"start": "21:00", "end": "23:00", "location": "自己的房间", "activity": "自由时间，看看手机或发呆", "reply_delay_mult": 0.9, "is_free": True},
        {"start": "23:00", "end": "24:00", "location": "卧室", "activity": "准备睡觉", "reply_delay_mult": 1.2, "is_free": True},
    ],
    "weekend": [
        {"start": "00:00", "end": "08:30", "location": "卧室", "activity": "睡眠中", "reply_delay_mult": 5.0, "is_free": False},
        {"start": "08:30", "end": "12:00", "location": "家中阳台/客厅", "activity": "慢吞吞起床，打理黄瓜和盆栽、擦琴弦", "reply_delay_mult": 1.0, "is_free": True},
        {"start": "12:00", "end": "14:00", "location": "家中", "activity": "午饭与午后小憩", "reply_delay_mult": 1.0, "is_free": True},
        {"start": "14:00", "end": "18:00", "location": "自己的房间", "activity": "练琴、看书、上网查感兴趣的事", "reply_delay_mult": 0.9, "is_free": True},
        {"start": "18:00", "end": "23:30", "location": "自己的房间", "activity": "自由独处时间", "reply_delay_mult": 0.8, "is_free": True},
        {"start": "23:30", "end": "24:00", "location": "卧室", "activity": "准备休息", "reply_delay_mult": 1.2, "is_free": True},
    ],
    "overrides": {
        "wed": [
            {"start": "18:30", "end": "20:00", "location": "家中琴房", "activity": "钢琴课", "reply_delay_mult": 2.0, "is_free": False},
            {"start": "20:00", "end": "21:00", "location": "家中琴房", "activity": "练这周的钢琴作业", "reply_delay_mult": 1.0, "is_free": True},
        ],
        "sat": [
            {"start": "09:30", "end": "11:30", "location": "舞蹈教室", "activity": "芭蕾课", "reply_delay_mult": 2.5, "is_free": False},
        ],
    },
}

_WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


@dataclass(frozen=True)
class ScheduleSlot:
    start: time
    end: time
    location: str
    activity: str
    reply_delay_mult: float = 1.0
    is_free: bool = False

    def contains(self, moment: time) -> bool:
        start = _minutes(self.start)
        end = _minutes(self.end) or 24 * 60
        value = _minutes(moment)
        return start <= value < end


def _minutes(value: time) -> int:
    return value.hour * 60 + value.minute


def _parse_time(raw: object, *, allow_24: bool = False) -> time | None:
    text = str(raw or "").strip()
    if text in ("24:00", "24:00:00"):
        return time(0, 0) if allow_24 else None
    try:
        hour, _, minute = text.partition(":")
        return time(int(hour), int(minute))
    except (TypeError, ValueError):
        return None


def _parse_slots(raw: Any) -> list[ScheduleSlot]:
    slots: list[ScheduleSlot] = []
    if not isinstance(raw, list):
        return slots
    for item in raw:
        if not isinstance(item, dict):
            continue
        start = _parse_time(item.get("start"))
        end = _parse_time(item.get("end"), allow_24=True)
        if start is None or end is None:
            continue
        slots.append(
            ScheduleSlot(
                start=start,
                end=end,
                location=str(item.get("location") or ""),
                activity=str(item.get("activity") or ""),
                reply_delay_mult=float(item.get("reply_delay_mult") or 1.0),
                is_free=bool(item.get("is_free")),
            )
        )
    return slots


def _covers_day(slots: list[ScheduleSlot]) -> bool:
    if not slots:
        return False
    ordered = sorted(slots, key=lambda slot: _minutes(slot.start))
    if _minutes(ordered[0].start) != 0:
        return False
    cursor = 0
    for slot in ordered:
        if _minutes(slot.start) != cursor:
            return False
        cursor = _minutes(slot.end) or 24 * 60
    return cursor == 24 * 60


@dataclass
class RoutineSchedule:
    weekday: list[ScheduleSlot]
    weekend: list[ScheduleSlot]
    overrides: dict[str, list[ScheduleSlot]]
    source: str = "default"

    def slots_for(self, moment: datetime) -> list[ScheduleSlot]:
        key = _WEEKDAYS[moment.weekday()]
        base = self.weekend if moment.weekday() >= 5 else self.weekday
        extra = self.overrides.get(key, [])
        if not extra:
            return base
        return [*extra, *base]

    def current(self, moment: datetime) -> ScheduleSlot:
        key = _WEEKDAYS[moment.weekday()]
        # 覆盖日优先（只覆盖它声明的那几段，其余时间仍走基础表）
        for slot in self.overrides.get(key, []):
            if slot.contains(moment.time()):
                return slot
        for slot in self.slots_for(moment):
            if slot.contains(moment.time()):
                return slot
        # 理论上不该出现；兜底给一个"在家发呆"，不让调用方处理 None
        return ScheduleSlot(
            start=time(0, 0),
            end=time(0, 0),
            location="家中",
            activity="发呆",
            reply_delay_mult=1.0,
            is_free=True,
        )


def parse_schedule(payload: Any, *, source: str = "file") -> RoutineSchedule:
    """解析并校验；任何一天不完整就整体退回默认表。"""
    if not isinstance(payload, dict):
        return default_schedule()
    weekday = _parse_slots(payload.get("weekday"))
    weekend = _parse_slots(payload.get("weekend"))
    overrides: dict[str, list[ScheduleSlot]] = {}
    raw_overrides = payload.get("overrides")
    if isinstance(raw_overrides, dict):
        for key, value in raw_overrides.items():
            day = str(key).lower()
            if day not in _WEEKDAYS:
                continue
            slots = _parse_slots(value)
            # 覆盖日允许只覆盖几段（如周三晚钢琴课），不要求和基础表一样铺满 24 小时
            if slots:
                overrides[day] = slots

    if not _covers_day(weekday) or not _covers_day(weekend):
        log.warning("作息表不完整（需要覆盖 00:00–24:00），改用默认表")
        return default_schedule()
    return RoutineSchedule(weekday=weekday, weekend=weekend, overrides=overrides, source=source)


def default_schedule() -> RoutineSchedule:
    return parse_schedule(json.loads(json.dumps(DEFAULT_SCHEDULE)), source="default")


def schedule_path(data_dir: Path | str) -> Path:
    return Path(data_dir) / "routine_schedule.json"


def load_schedule(data_dir: Path | str, *, create: bool = True) -> RoutineSchedule:
    path = schedule_path(data_dir)
    if not path.exists():
        if create:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(
                    json.dumps(DEFAULT_SCHEDULE, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            except OSError:
                log.warning("写作息表失败，用内置默认表", exc_info=True)
        return default_schedule()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        log.warning("作息表读不出来，用内置默认表: %s", path, exc_info=True)
        return default_schedule()
    return parse_schedule(payload)
