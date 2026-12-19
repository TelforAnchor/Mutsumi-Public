"""生活模拟：让她"正在做的事"真的在变。

没有这一层，状态栏永远是同一句话，主动开口的素材也只有干巴巴的一句
「在干嘛」。有了它，她的生活有自己的节奏——练琴久了会手酸，晚上会困，
院子里的事有季节性。

活动池与概率分布写在人设文件 `motif.md` 里，代码这里是它的结构化版本。
"""

from __future__ import annotations

import random
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING

from app.core.logging import get_logger

if TYPE_CHECKING:
    from app.core.clock import Clock, Moment
    from app.memory.state import StateStore

log = get_logger("proactive.topics")

# 换活动的节奏：**每小时一次**（跨过整点就换）。
#
# 为什么按整点而不是随机间隔（原来是 45~150 分钟随机）：
# 她该有一份可预期的作息——「这个小时她在做什么」问得出来，主动消息也好拿它当素材。
# 随机间隔会让状态在半小时内来回跳，而且没人（包括她自己）预期得到下一秒是什么。
ACTIVITY_TICK_MINUTES = 60


@dataclass(frozen=True)
class Activity:
    """一件她可能在做的事。

    `low` / `high` 是**心情倍率**：心情低时权重乘 `low`，心情高时乘 `high`。
    用倍率而不是硬过滤，是因为心情只是倾向——硬过滤会让心情一低落，
    她的生活就只剩「躺着」，那不像人，像一张情绪表的附属品。
    """

    text: str
    weight: float = 1.0
    hint: str = ""  # 主动开口时可以拿来做情境线索
    low: float = 1.0
    high: float = 1.0
    periods: tuple[str, ...] = ()  # 由下面的时段表反推，不要手写

    def mood_factor(self, mood: float) -> float:
        """心情 → 权重倍率。mood 取值 -100..100，这里线性插值到 low..high。"""
        ratio = max(0.0, min(1.0, (mood + 100.0) / 200.0))
        return self.low + (self.high - self.low) * ratio


# 活动目录：每个活动只在这里写一次（权重 / 情境线索 / 心情倾向）。
# 它属于哪个时段由下面那张时段表决定，同一个活动可以出现在多个时段。
_CATALOGUE: tuple[Activity, ...] = (
    # 练琴：心情好才愿意碰。人设里练琴常伴着「没能让吉他唱起来」的挫败感。
    Activity("练琴", 13, "刚从琴上抬起头", low=0.7, high=1.3),
    Activity("调弦", 4, "弦刚换过", low=0.8, high=1.2),
    Activity("听歌", 8, "耳机只戴了一边", low=1.2, high=1.0),
    Activity("对着谱子发呆", 5, "看谱子看久了", low=1.3, high=0.8),
    Activity("在院子里", 9, "手上有土", low=1.0, high=1.2),
    # 照顾植物是她的安抚方式：心里不好受时反而更会去浇水。
    Activity("给黄瓜浇水", 6, "刚浇完水", low=1.0, high=1.3),
    Activity("看黄瓜长势", 5, "蹲在垄边看了一会儿", low=1.0, high=1.2),
    # 上学不受心情影响：该去就得去，所以 low/high 都是 1。
    Activity("上课", 7, "刚从教室出来"),
    Activity("在图书馆", 4, "周围很安静"),
    Activity("午休", 4, "刚醒", low=1.2, high=0.9),
    Activity("洗漱", 5, "头发还湿着"),
    # 低落时最典型的几件事
    Activity("发呆", 8, "", low=1.5, high=0.6),
    Activity("躺着", 7, "", low=1.6, high=0.5),
    Activity("看手机", 6, "", low=1.1, high=0.9),
    Activity("吃饭", 5, "刚放下筷子", low=1.0, high=1.1),
    Activity("泡茶", 3, "茶还烫着", low=0.8, high=1.3),
    # 出门需要一点心气
    Activity("去便利店", 4, "刚回来", low=0.7, high=1.3),
    Activity("散步", 4, "刚从外面回来", low=0.6, high=1.4),
    Activity("洗澡", 4, "头发还没干", low=0.9, high=1.0),
    Activity("准备睡觉", 6, "已经困了", low=1.2, high=0.9),
    Activity("刚醒", 5, "声音还有点哑"),
    # 乐队那边：既是她的位置，也是压力的来源
    Activity("Ave Mujica 的练习", 4, "刚从练习室回来", low=0.8, high=1.2),
    Activity("整理琴包", 3, "刚收好琴", low=1.2, high=1.0),
)

_CATALOGUE_BY_TEXT: dict[str, Activity] = {item.text: item for item in _CATALOGUE}

# 全天 8 个时段 → 这段时间她可能做的事。
#
# 时段取值与 `Clock.period_of()` 严格一致（清晨/早晨/上午/中午/下午/傍晚/晚上/深夜）。
# 为什么按时段分组、而不是给每个活动标注"适用于哪些时段"：前者读起来就是
# 「早上她会做什么」，一眼能看出某个时段是不是空了；后者是个交叉表，
# 加一个活动得在脑子里把所有时段过一遍。
_PERIOD_POOL: dict[str, tuple[str, ...]] = {
    "清晨": ("刚醒", "洗漱", "发呆", "在院子里", "给黄瓜浇水"),
    "早晨": ("刚醒", "洗漱", "吃饭", "练琴", "在院子里", "给黄瓜浇水", "看黄瓜长势", "发呆"),
    "上午": ("上课", "在图书馆", "在院子里", "看黄瓜长势", "练琴", "发呆"),
    "中午": ("吃饭", "午休", "看手机", "上课", "刚醒"),
    "下午": (
        "上课",
        "在图书馆",
        "练琴",
        "调弦",
        "听歌",
        "在院子里",
        "看黄瓜长势",
        "泡茶",
        "去便利店",
        "Ave Mujica 的练习",
        "对着谱子发呆",
    ),
    "傍晚": ("在院子里", "给黄瓜浇水", "散步", "吃饭", "Ave Mujica 的练习", "听歌", "练琴"),
    "晚上": (
        "练琴",
        "调弦",
        "听歌",
        "吃饭",
        "泡茶",
        "散步",
        "洗澡",
        "整理琴包",
        "Ave Mujica 的练习",
        "看手机",
        "对着谱子发呆",
        "躺着",
    ),
    "深夜": ("洗澡", "准备睡觉", "躺着", "看手机", "发呆"),
}


def _flatten_pool() -> tuple[Activity, ...]:
    """把时段表摊平成「活动 + 它出现在哪些时段」，供后台展示与一致性校验用。"""
    where: dict[str, list[str]] = {}
    for period, texts in _PERIOD_POOL.items():
        for text in texts:
            where.setdefault(text, []).append(period)
    out: list[Activity] = []
    for text, periods in where.items():
        base = _CATALOGUE_BY_TEXT.get(text)
        if base is None:
            # 时段表里写了个目录里没有的活动。不在这里抛异常（导入期崩掉太狠），
            # 但要留痕：tests/test_proactive.py 有一条用例专门盯这个一致性。
            log.warning("时段表里的活动「%s」不在目录中，将被忽略", text)
            continue
        out.append(replace(base, periods=tuple(periods)))
    return tuple(out)


ACTIVITIES: tuple[Activity, ...] = _flatten_pool()

_SLEEP_TEXT = "已经睡了"

# 某个时段一项活动都排不上时的兜底。
#
# 以前这里是「退化成抽全部活动」，于是只要睡眠时段没盖住清晨
# （默认 00:30–07:30 恰好盖住了 05:00–07:00 这个空档，所以一直没暴露），
# 她就会在早上六点「上课」。宁可发呆，也不要说明显不合理的事。
_FALLBACK_ACTIVITY = Activity("发呆", 1)

# 活动 → 情境线索（"刚从琴上抬起头"这种）。
#
# **必须在导入时就铺满**：以前只有被抽中过才写入，于是进程重启后
# `hint_for()` 对从数据库恢复出来的那个活动一无所知，主动消息里就少一句线索。
_ACTIVITY_MEMORY: dict[str, str] = {item.text: item.hint for item in ACTIVITIES}
_ACTIVITY_MEMORY[_SLEEP_TEXT] = ""


class LifeSimulator:
    """推进"正在做的事"，并给出主动开口时可用的情境线索。"""

    def __init__(self, state: StateStore, clock: Clock) -> None:
        self.state = state
        self.clock = clock

    # ------------------------------------------------------------------ 推进
    def advance(self, *, force: bool = False, mirror_states: Sequence[StateStore] = ()) -> str:
        """必要时换一件事。返回当前的活动描述。

        `mirror_states` 是其它记忆分区的状态——同一个活动会一并写过去。
        记忆按对象分区之后这一点很重要：她只有一个人，不能对 A 说在练琴、
        同时对 B 说在浇花。
        """
        moment = self.clock.moment()
        current = self.state.get()

        if moment.is_sleeping:
            if current.activity != _SLEEP_TEXT or force:
                self._apply(_SLEEP_TEXT, mirror_states)
            return _SLEEP_TEXT

        # 睡醒之后如果还挂着"已经睡了"，必须立刻换掉
        stale_sleep = current.activity == _SLEEP_TEXT
        if not force and not stale_sleep and not self._is_due(current.activity_updated):
            return current.activity or "发呆"

        # 心情参与抽取：她心情不好时更可能躺着或发呆，心情好时才愿意去散步、练琴。
        activity = self._pick(moment, mood=current.mood, avoid=current.activity)
        self._apply(activity.text, mirror_states)
        _ACTIVITY_MEMORY[activity.text] = activity.hint
        log.debug("生活推进 -> %s（同步 %d 个分区）", activity.text, len(mirror_states))
        return activity.text

    def _apply(self, activity: str, mirror_states: Sequence[StateStore]) -> None:
        self.state.set_activity(activity)
        for state in mirror_states:
            try:
                state.set_activity(activity)
            except Exception:
                log.debug("同步活动到其它分区失败", exc_info=True)

    def _is_due(self, updated_at: str) -> bool:
        """该换了吗：跨过整点就换。

        按**整点**判断，不用「距上次多少分钟」——那样 10:59 换过一次的话，
        11:00 会再换一次，一个小时内换两回；而且换的时刻会随机漂移。
        """
        if not updated_at:
            return True
        try:
            last = datetime.fromisoformat(updated_at)
        except ValueError:
            return True
        return datetime.now().hour != last.hour

    def _pick(self, moment: Moment, *, mood: float, avoid: str = "") -> Activity:
        """从**这个时段**的活动里按心情加权抽一件。

        两个要点：
          · 只在本时段的池子里抽。退化成"抽全部活动"会让她清晨五点去上课。
          · 心情参与权重（`Activity.mood_factor`），但只是倾向、不是门槛。
        """
        texts = _PERIOD_POOL.get(moment.period) or ()
        pool = [_CATALOGUE_BY_TEXT[text] for text in texts if text in _CATALOGUE_BY_TEXT]
        if not pool:
            # 这个时段一项都排不上。宁可发呆，也别退化成抽全部活动。
            log.debug("时段 %s 没有可选活动，退化为发呆", moment.period)
            return _FALLBACK_ACTIVITY
        if len(pool) > 1 and avoid:
            trimmed = [item for item in pool if item.text != avoid]
            if trimmed:
                pool = trimmed
        # 权重下限给一点，免得心情极端时某个活动被压到 0、永远抽不到
        weights = [max(0.01, item.weight * item.mood_factor(mood)) for item in pool]
        return random.choices(pool, weights=weights, k=1)[0]

    # ------------------------------------------------------------------ 心情
    def drift_mood(self, *, hours: float, mirror_states: Sequence[StateStore] = ()) -> float:
        """心情随时间回归基线，并把新值同步到其它记忆分区。返回变化量。

        **为什么由这里负责（每半小时一次），而不是每日保养**：

        原来只有 `daily_maintenance`（每天 04:30）会调它，而衰减曲线是按小时设计的
        （rate=0.15/小时，半衰期约 4.6 小时）。一天只跑一次的结果是
        `factor = min(1, 0.15×24) = 1` —— **一步直接跳回基线**，根本没有「回归」的过程。
        更糟的是它拿 `state.updated_at` 反推经过时间，而这个字段被任何一次 patch 顶掉
        （换活动也会写它），所以如果恰好一小时前换过活动，`hours < 1` 就直接
        `return 0` —— 心情完全不动。于是心情实际上是一条冻住的直线，每天凌晨随机
        跳一次。

        现在改成按固定步长推进：调用方（半小时一次的生活任务）传 `hours=0.5`，
        曲线就真的按设计走。不依赖任何时间戳，也就不会被人顺手写坏。

        副作用：程序没在跑的时候心情不衰减。这是刻意的——她不在，日子就没过。
        """
        before = self.state.get().mood
        after = self.state.apply_mood_drift(hours=hours).mood
        delta = after - before
        if abs(delta) < 0.01:
            return 0.0
        for state in mirror_states:
            try:
                state.patch(mood=after)
            except Exception:
                log.debug("同步心情到其它分区失败", exc_info=True)
        return delta

    # ------------------------------------------------------------------ 线索
    @staticmethod
    def hint_for(activity: str) -> str:
        return _ACTIVITY_MEMORY.get(activity, "")

    def context_line(self) -> str:
        """给主动消息用的「当前生活状态」一行描述。"""
        moment = self.clock.moment()
        state = self.state.get()
        activity = state.activity or "发呆"
        hint = self.hint_for(activity)
        base = f"{moment.period} / {activity}"
        if hint:
            base += f"，{hint}"
        return base


# ------------------------------------------------------------------ 时段权重
# 越接近 1 越容易主动开口。深夜为 0——她睡着了。
_HOUR_WEIGHTS: tuple[tuple[int, float], ...] = (
    (0, 0.0),    # 00:00
    (1, 0.0),
    (6, 0.0),
    (7, 0.35),   # 刚醒，偶尔会先说话
    (8, 0.4),
    (9, 0.55),
    (11, 0.65),
    (12, 0.8),   # 午饭时间
    (14, 0.6),
    (17, 0.85),  # 傍晚最容易想起他
    (19, 0.95),
    (21, 1.0),
    (22, 0.8),
    (23, 0.45),
)


def hour_weight(hour: int) -> float:
    """按小时取权重（阶梯查表，取不超过当前小时的最后一档）。"""
    weight = 0.0
    for start, value in _HOUR_WEIGHTS:
        if hour >= start:
            weight = value
        else:
            break
    return weight
