"""节流与冷却。

这是防风控的第一道闸门，也是「不骚扰用户」的第一道闸门。
两类限制：
  1. 每日发送总量（硬上限，持久化，重启不清零）
  2. 命名冷却（内存，例如「主动消息 90 分钟内只能一次」）
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from app.core.logging import get_logger

log = get_logger("ratelimit")


class DailyBudget:
    """每日发送条数配额，跨重启保留。"""

    def __init__(self, path: Path, limit: int, *, settings: object | None = None) -> None:
        self.path = path
        self.limit = limit
        # 传了 settings 就以它为准：界面把「每日发送上限」改小，必须立刻生效——
        # 这个数字是防风控的硬闸门，等重启才生效等于这段时间没有闸门。
        self.settings = settings
        self._lock = threading.Lock()
        self._day: date | None = None
        self._used = 0
        self._load()

    @property
    def live_limit(self) -> int:
        if self.settings is not None:
            return int(getattr(self.settings, "daily_send_limit", self.limit))
        return self.limit

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            stored_day = date.fromisoformat(data["day"])
            if stored_day == date.today():
                self._day, self._used = stored_day, int(data.get("used", 0))
        except (OSError, ValueError, KeyError):
            log.warning("每日配额文件损坏，已重置", exc_info=True)

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(
                json.dumps({"day": (self._day or date.today()).isoformat(), "used": self._used}),
                encoding="utf-8",
            )
        except OSError:
            log.warning("每日配额持久化失败", exc_info=True)

    def _rollover(self) -> None:
        today = date.today()
        if self._day != today:
            self._day, self._used = today, 0

    def remaining(self) -> int:
        with self._lock:
            self._rollover()
            return max(0, self.live_limit - self._used)

    def try_consume(self, n: int = 1) -> bool:
        """尝试扣减配额。返回 False 表示今天已经发满了。"""
        with self._lock:
            self._rollover()
            if self._used + n > self.live_limit:
                return False
            self._used += n
            self._save()
            return True

    def stats(self) -> dict[str, int]:
        with self._lock:
            self._rollover()
            limit = self.live_limit
            return {"used": self._used, "limit": limit, "remaining": max(0, limit - self._used)}


@dataclass
class Cooldown:
    """命名冷却。不持久化——重启后重新计时是合理行为。"""

    _until: dict[str, datetime] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def ready(self, name: str) -> bool:
        with self._lock:
            deadline = self._until.get(name)
        return deadline is None or datetime.now() >= deadline

    def remaining_seconds(self, name: str) -> float:
        with self._lock:
            deadline = self._until.get(name)
        if deadline is None:
            return 0.0
        return max(0.0, (deadline - datetime.now()).total_seconds())

    def touch(self, name: str, seconds: float) -> None:
        with self._lock:
            self._until[name] = datetime.now() + timedelta(seconds=seconds)

    def clear(self, name: str | None = None) -> None:
        with self._lock:
            if name is None:
                self._until.clear()
            else:
                self._until.pop(name, None)

    def snapshot(self) -> dict[str, float]:
        return {name: self.remaining_seconds(name) for name in list(self._until)}
