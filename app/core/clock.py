"""时间与作息。角色「活在时间里」的感知来源。

所有对外接口都返回配置时区下的本地时间，绝不混用 UTC。
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

WEEKDAY_CN = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


@dataclass(frozen=True)
class Moment:
    """某一刻的完整时间上下文。"""

    dt: datetime
    period: str  # 清晨 / 早晨 / 上午 / 中午 / 下午 / 傍晚 / 晚上 / 深夜
    weekday: str
    is_weekend: bool
    is_sleeping: bool

    @property
    def date_str(self) -> str:
        return self.dt.strftime("%Y-%m-%d")

    @property
    def time_str(self) -> str:
        return self.dt.strftime("%H:%M")

    def short_line(self) -> str:
        """一行给模型看的时间描述。"""
        return f"{self.date_str} {self.weekday} {self.time_str}（{self.period}）"


class Clock:
    def __init__(
        self,
        tz_name: str,
        sleep_start: time,
        sleep_end: time,
        *,
        settings: object | None = None,
    ) -> None:
        self.tz = ZoneInfo(tz_name)
        self.sleep_start = sleep_start
        self.sleep_end = sleep_end
        # 传了 settings 就以它为准：界面改作息时段后必须立刻生效。
        # 构造时拷一份的话，用户改完还在按旧时段判断睡眠/深夜不回复。
        self.settings = settings

    @property
    def live_sleep_start(self) -> time:
        if self.settings is not None:
            return getattr(self.settings, "sleep_start", self.sleep_start)
        return self.sleep_start

    @property
    def live_sleep_end(self) -> time:
        if self.settings is not None:
            return getattr(self.settings, "sleep_end", self.sleep_end)
        return self.sleep_end

    # ------------------------------------------------------------------ basic
    def now(self) -> datetime:
        return datetime.now(self.tz)

    def today(self) -> date:
        return self.now().date()

    def start_of_day(self, dt: datetime | None = None) -> datetime:
        """配置时区下的「今天 0 点」。

        「今天已经主动找过几次」这类计数必须按**本地**日界切，而不是 UTC：
        `epoch - epoch % 86400` 在 Asia/Shanghai 得到的是本地 08:00，
        于是一天的额度在早上八点就重置了，后半夜发的那些还会被算进"昨天"。
        """
        local = dt.astimezone(self.tz) if dt is not None else self.now()
        return datetime.combine(local.date(), time.min, tzinfo=self.tz)

    def day_start_epoch(self, dt: datetime | None = None) -> float:
        return self.start_of_day(dt).timestamp()

    # --------------------------------------------------------------- periods
    @staticmethod
    def period_of(dt: datetime) -> str:
        hour = dt.hour
        if 5 <= hour < 7:
            return "清晨"
        if 7 <= hour < 9:
            return "早晨"
        if 9 <= hour < 11:
            return "上午"
        if 11 <= hour < 13:
            return "中午"
        if 13 <= hour < 17:
            return "下午"
        if 17 <= hour < 19:
            return "傍晚"
        if 19 <= hour < 23:
            return "晚上"
        return "深夜"

    def in_sleep_window(self, dt: datetime | None = None) -> bool:
        """判断是否处于「睡觉」时段。支持跨零点。"""
        if night := getattr(self, "night", None):
            return night.status((dt or self.now()).astimezone(self.tz))["asleep"]
        current = (dt or self.now()).time()
        start, end = self.live_sleep_start, self.live_sleep_end
        if start <= end:
            return start <= current < end
        return current >= start or current < end

    def moment(self, dt: datetime | None = None) -> Moment:
        local = dt.astimezone(self.tz) if dt is not None else self.now()
        return Moment(
            dt=local,
            period=self.period_of(local),
            weekday=WEEKDAY_CN[local.weekday()],
            is_weekend=local.weekday() >= 5,
            is_sleeping=self.in_sleep_window(local),
        )

    # -------------------------------------------------------------- proximity
    def minutes_since(self, when: datetime) -> float:
        return (self.now() - when.astimezone(self.tz)).total_seconds() / 60.0

    def humanize_gap(self, when: datetime) -> str:
        """把「距上次说话多久」变成一句人话，给模型判断语气用。"""
        minutes = self.minutes_since(when)
        if minutes < 2:
            return "刚刚"
        if minutes < 60:
            return f"{int(minutes)} 分钟前"
        hours = minutes / 60
        if hours < 12:
            return f"{int(hours)} 小时前"
        if when.astimezone(self.tz).date() == (self.now() - timedelta(days=1)).date():
            return "昨天"
        if hours < 48:
            return f"大概 {int(hours)} 小时前"
        days = hours / 24
        if days < 8:
            return f"{int(days)} 天前"
        if days < 40:
            return f"大概 {int(days / 7)} 周前"
        return f"大概 {int(days / 30)} 个月前"

    def next_morning(self) -> datetime:
        """下一个「起床」时间点，用于深夜回复的延迟调度。"""
        now = self.now()
        candidate = datetime.combine(now.date(), self.live_sleep_end, tzinfo=self.tz)
        if candidate <= now:
            candidate += timedelta(days=1)
        return candidate


def jitter_ms(lo: int, hi: int) -> float:
    """闭区间随机毫秒。集中在一处，方便以后换成非均匀分布。"""
    if hi <= lo:
        return float(lo)
    return random.uniform(lo, hi)
