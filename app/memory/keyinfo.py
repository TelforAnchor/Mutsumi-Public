"""「关于他」的关键信息块。

桌宠每次拼 prompt 都会把用户档案里最要紧的几条（名字、城市、关系）单独摆一遍，
不依赖检索——检索是按当前这句话匹配的，问「今天吃什么」时不会把「他住在北京」
捞出来，但模型不知道城市就容易编。这里照抄这个做法：

- 名字/群名来自联系人（接入控制页可改）；
- 备注来自联系人的备注栏（想让她记住城市、职业，写在这里最省事）；
- 关系阶段与态度来自分区状态；
- 剩下的从**已确认的画像断言**里按槽位关键词挑，只挑有把握的几类。

整块很小（默认最多 8 行）、每轮都在，因此不能塞长文本——单条超过 60 字就截断。
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from app.memory.text import truncate

# 槽位关键词 → 展示用的标签。顺序即优先级：同一个标签只取第一条。
_FACT_HINTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("城市", ("城市", "所在地", "住址", "city", "location")),
    ("年龄", ("年龄", "age")),
    ("生日", ("生日", "birthday")),
    ("职业", ("职业", "专业", "工作", "身份", "occupation", "job", "major")),
    ("称呼", ("称呼", "昵称", "姓名", "name")),
)

_CITY_IN_TEXT = re.compile(r"住在([^\s，。；,;！!？?]{2,12})")
_AGE_IN_TEXT = re.compile(r"(\d{1,2})\s*岁")

MAX_LINES = 8
MAX_VALUE = 60


@dataclass
class KeyFact:
    label: str
    value: str


def _clean(value: str, limit: int = MAX_VALUE) -> str:
    """压平成一行并截断。

    **不能走 `memory.text.normalize`**：那是给检索用的，会把中文全角标点
    改成半角（「，」→「,」），摆在 prompt 里很难看。
    """
    return truncate(" ".join(str(value).split()), limit).strip()


def extract_key_facts(claims: Iterable[object], *, limit: int = 5) -> list[KeyFact]:
    """从画像断言里挑出「城市/年龄/生日/职业/称呼」。

    只认**槽位关键词**，外加两条很稳的文本模式（`住在X`、`N岁`）——
    早先在整段文本里模糊匹配「工作」时，把「忙完工作准备休息」也当成了职业。
    """
    found: dict[str, str] = {}
    from app.memory.temporal import epoch, visible_for_prompt

    now = epoch()
    for claim in sorted(claims, key=lambda c: getattr(c, "last_seen", ""), reverse=True):
        if not visible_for_prompt(claim, now):
            continue
        slot = str(getattr(claim, "slot_key", "") or "")
        text = str(getattr(claim, "text", "") or "")
        haystack = slot.lower()

        for label, hints in _FACT_HINTS:
            if label in found:
                continue
            if any(hint in haystack for hint in hints):
                value = _clean(text)
                if value:
                    found[label] = value
                break
        else:
            # 槽位没命中时，只对两条高置信度的文本模式兜底
            if "城市" not in found:
                match = _CITY_IN_TEXT.search(text)
                if match:
                    found["城市"] = _clean(match.group(1))
            if "年龄" not in found:
                match = _AGE_IN_TEXT.search(text)
                if match:
                    found["年龄"] = f"{match.group(1)} 岁"

        if len(found) >= limit:
            break

    return [KeyFact(label, found[label]) for label, _ in _FACT_HINTS if label in found]


def render_key_info(
    *,
    name: str = "",
    kind: str = "private",
    note: str = "",
    relationship: str = "",
    attitude: str = "",
    facts: list[KeyFact] | None = None,
) -> str:
    """拼成一段紧凑的「关于他」。没有任何信息时返回空串。"""
    lines: list[str] = []
    if name:
        lines.append(f"- {'群聊' if kind == 'group' else '名字'}：{_clean(name, 30)}")
    if note:
        lines.append(f"- 备注：{_clean(note, 80)}")
    relation = "｜".join(part for part in (relationship, attitude) if part)
    if relation:
        lines.append(f"- 关系：{_clean(relation, 40)}")
    for fact in facts or []:
        lines.append(f"- {fact.label}：{_clean(fact.value)}")

    if not lines:
        return ""
    return "【关于他】\n" + "\n".join(lines[:MAX_LINES])
