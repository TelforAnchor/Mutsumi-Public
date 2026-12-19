"""沉默出口与去重。

「不烦人」这件事有两半：**该不该开口**（planner 决定）和**开口说的是不是废话**
（这里决定）。桌宠用 `[PASS]` 机制解决第二半，这里照搬，另外补一层文本去重——
模型很容易连着几天说「今天过得怎么样」。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.memory import text as T

PASS_SENTINEL = "[PASS]"

# 他多久没说话，才算「可以想他了」。
#
# 用户 2026-10-19 定的节奏：**每 20 分钟检定一次，但要 45 分钟没说话才允许开口**。
# 这个门槛有两处要用（planner 的决策闸门、这里的出口闸门），放在一起免得改一处漏一处。
IDLE_ENOUGH_MIN = 45.0

# 「无信息量」的常见套话。命中不等于一定不说，但会拉高 PASS 的倾向。
_EMPTY_PHRASES = (
    "在干嘛",
    "在做什么",
    "今天过得怎么样",
    "今天怎么样",
    "最近怎么样",
    "想我了吗",
    "有没有想我",
    "在吗",
    "忙不忙",
    "吃饭了吗",
)

_DUPLICATE_THRESHOLD = 0.62
_HISTORY_TIMESTAMP = re.compile(r"\[原消息时间[ \t]+[^\]\r\n]{1,100}\]")


def _comparison_text(text: str) -> str:
    # 旧记录可能已混入时间标记；只在比较视图移除，不改写历史数据。
    return T.normalize(_HISTORY_TIMESTAMP.sub("", text or ""))


def leaks_plan_fields(text: str) -> bool:
    return bool(re.search(
        r"(?:^|\n)\s*(?:到期关心|计划标题|plan_check_id|check_at|cadence_hours)\s*[:：=]"
        r"|《[^》\n]{1,80}》\s*[，,:：]?\s*进度\s*(?:是|为)?\s*[。.…]*\s*(?:$|\n)"
        r"|(?:^|[。！？\n])\s*进度(?:是|为)\s*[。.…]*\s*$", text,
    ))


@dataclass
class SilenceVerdict:
    allow: bool
    reason: str = ""
    matched: str = ""

    @property
    def blocked(self) -> bool:
        return not self.allow


def parse_pass(raw: str) -> bool:
    """模型是否选择了沉默。"""
    return (raw or "").strip().startswith(PASS_SENTINEL)


def _bigrams(text: str) -> set[str]:
    tokens = T.tokens(text)
    return set(tokens.split()) if tokens else set()


def similarity(a: str, b: str) -> float:
    """bigram Jaccard。中文短句上比编辑距离更稳。"""
    left, right = _bigrams(a), _bigrams(b)
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def is_duplicate(text: str, recent: list[str], *, threshold: float = _DUPLICATE_THRESHOLD) -> tuple[bool, str]:
    """和最近说过的话比。返回 (是否重复, 撞上的那句)。"""
    cleaned = _comparison_text(text)
    if not cleaned:
        return True, ""
    spoken = _comparison_text(re.sub(r"[（(][^）)]*[）)]", "", text))
    for previous in recent:
        if not previous:
            continue
        comparable = _comparison_text(previous)
        previous_spoken = _comparison_text(re.sub(r"[（(][^）)]*[）)]", "", previous))
        if (len(spoken) >= 4 and len(previous_spoken) >= 4
                and (spoken == previous_spoken or similarity(spoken, previous_spoken) >= threshold)):
            return True, previous  # 换一个括号动作不能掩盖重复发送同一段台词。
        # 单字/纯省略号没有bigram，也必须能拦住完全相同的主动重放。
        if cleaned == comparable or similarity(cleaned, comparable) >= threshold:
            return True, previous
    return False, ""


def looks_empty(text: str) -> str:
    """套话检测。返回命中的套话，没命中返回空串。"""
    cleaned = re.sub(r"\s+", "", text or "")
    if len(cleaned) > 12:
        return ""
    for phrase in _EMPTY_PHRASES:
        if phrase in cleaned:
            return phrase
    return ""


def evaluate(
    text: str,
    *,
    recent_texts: list[str],
    minutes_since_user: float | None,
    consecutive_unanswered: int,
    idle_enough_min: float = IDLE_ENOUGH_MIN,
    max_unanswered: int = 2,
    history_echo: bool = False,
    low_mood: bool = False,
) -> SilenceVerdict:
    """最后一关：真的要发之前再过一遍。

    模型有时会忽略 `[PASS]` 指令硬说话，所以出口处再兜一次。
    """
    cleaned = (text or "").strip()
    if not cleaned:
        return SilenceVerdict(False, "空文本")
    if history_echo or _HISTORY_TIMESTAMP.search(cleaned):
        return SilenceVerdict(False, "内部历史时间标记混入正文，取消本次主动消息")
    if leaks_plan_fields(cleaned):
        return SilenceVerdict(False, "内部计划字段或未完成的进度询问")

    question = r"还好吗|还好么|好点了?[吗么]|好些了?[吗么]"
    if low_mood and re.search(question, cleaned) and any(re.search(question, old) for old in recent_texts):
        return SilenceVerdict(False, "已问候过，避免重复追问")
    duplicate, hit = is_duplicate(cleaned, recent_texts)
    if duplicate:
        return SilenceVerdict(False, "和最近说过的话太像", hit)

    if consecutive_unanswered >= max_unanswered:
        return SilenceVerdict(False, f"连发{max_unanswered}条都没被回应，先安静")

    if minutes_since_user is not None and minutes_since_user < idle_enough_min:
        return SilenceVerdict(False, "他刚说完话，还没到可以另起话题的时候")

    # 套话只有在"刚聊过"的时候才被拦；隔了很久发一句「在干嘛」是正常的
    if looks_empty(cleaned) and minutes_since_user is not None and minutes_since_user < 180:
        return SilenceVerdict(False, "最近聊过，这句是套话", cleaned)

    return SilenceVerdict(True)
