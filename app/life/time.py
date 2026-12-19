"""生活模块统一使用配置时区的墙上时间，兼容旧库的无时区时间戳。"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from app.life.facts import aware


def local_time(moment: datetime | None = None, timezone: str = "Asia/Shanghai") -> datetime:
    return aware(moment or datetime.now(ZoneInfo(timezone)), timezone).replace(tzinfo=None)


def parse_time(value: str, *, timezone: str = "Asia/Shanghai") -> datetime:
    return local_time(datetime.fromisoformat(value), timezone)
