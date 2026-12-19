"""群里谁在叫她。

私聊不需要判断——只有他一个人。群里不一样：几十号人在聊，每一条都回就变成了
刷屏机器人。所以群聊默认只在**被点名**时才应声，认两种叫法：

  1. 有人 **@她**（OneBot 的 `at` 段里 qq 是她自己的号）
  2. 正文里**出现了她的名字**（名字可在「设置 · QQ 连接」里补充）

这样「@她」和「直接叫名字」都叫得动，而旁边的闲聊聊不到她。
判断放在准入层（`AccessControl`），所以没被叫到的消息**根本不会进对话管线**——
不回复、不花 token、也不会往她的长期记忆里灌群里的闲聊。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.config import Settings
    from app.qq.models import IncomingMessage


def at_targets(message: IncomingMessage) -> set[str]:
    """这条消息里 @ 了谁（返回 QQ 号的字符串集合）。"""
    return {
        str(segment.data.get("qq") or "")
        for segment in message.segments
        if segment.type == "at" and segment.data.get("qq")
    }


def is_at_me(message: IncomingMessage, self_id: int) -> bool:
    """有人 @ 她吗。

    @全体成员（qq == "all"）不算——那不是在叫她。
    """
    if not self_id:
        return False
    return str(self_id) in at_targets(message)


def name_hit(text: str, names: tuple[str, ...]) -> str:
    """正文里叫到她的名字了吗。返回命中的那个名字，没命中返回空串。

    **短名字要当心**：单字名（比如只写「睦」）在中文里会撞上无关的词
    （「和睦相处」）。所以默认名字都取两个字以上，单字留给用户自己决定。
    """
    if not text:
        return ""
    lowered = text.lower()
    for name in names:
        if name and name.lower() in lowered:
            return name
    return ""


def trigger_names(settings: Settings) -> tuple[str, ...]:
    """她会应声的名字：机器人昵称 + 用户额外填的。

    昵称永远算一个——她自己的名字都不认就说不过去了。
    """
    raw = str(getattr(settings, "group_trigger_names", "") or "").replace("，", ",")
    candidates: list[str] = [str(getattr(settings, "bot_nickname", "") or "")]
    candidates.extend(raw.split(","))

    out: list[str] = []
    for item in candidates:
        name = item.strip()
        if name and name not in out:
            out.append(name)
    return tuple(out)


def is_addressed(message: IncomingMessage, *, self_id: int, names: tuple[str, ...]) -> tuple[bool, str]:
    """她在群里被叫到了吗。返回 (是否被叫到, 原因/命中的名字)。

    匹配用的是 `real_text()` 之后的正文——`[图片]`、`[@]` 这些是 `segments_to_text`
    折出来的**占位符**，不是用户打的字。不剥掉的话，一个叫「图片」的名字会被
    任何一张图误触发。
    """
    from app.qq.models import real_text

    if is_at_me(message, self_id):
        return True, "@她"
    hit = name_hit(real_text(message.text or ""), names)
    if hit:
        return True, f"叫了「{hit}」"
    return False, ""


def describe(settings: Settings) -> dict[str, Any]:
    """给后台界面看的说明。"""
    return {
        "mode": getattr(settings, "group_reply_mode", "mention"),
        "names": list(trigger_names(settings)),
    }
