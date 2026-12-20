"""反 OOC 守卫（出口闸门）。

三层防御里的第二层：
  · 硬违规 —— 出现即重生成一次（自曝身份、提到设定、客服式拒绝）
  · 软违规 —— 自动修掉，不浪费一次调用（markdown 残渣、emoji、填充语、堆叠括号）
  · 修正失败 —— 退化成角色内的极短回复，绝不把错误内容发出去
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.llm.output import CharacterReply
from app.llm.protocol import REPLY_PROTOCOL
from app.persona.expression import issues, uses_turning

# ---------------------------------------------------------------- 硬违规
_HARD_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"谢了啊|没事的啦", "语气过于随意热络，按若叶睦的克制语感重新表达"),
    (r'"(?:contact|next_at|material_ids|considered_task_ids)"\s*:', "内部调度字段混入台词"),
    (r"(?:我|已经).{0,12}(?:编写|写了|创建|设置).{0,8}(?:脚本|程序|定时任务|倒计时)", "角色承接技术任务"),
    (r"(?:(?:我|本人|自己)(?:只|就)?是|作为|身为)\s*(?:一个|一名|个)?\s*(?:[\u4e00-\u9fff]{1,6}的)?AI(?![A-Za-z])|(?<![A-Za-z])AI\s*(?:助手|模型|程序|机器人)", "自称AI"),
    (r"人工智能|语言模型|大语言模型|聊天机器人|智能助手|语音助手", "自称模型/助手"),
    (r"(?:作为|身为)(?:一个)?(?:AI|人工智能|模型|助手|程序|机器人)", "作为AI口吻"),
    (r"(?:我|本人)(?:只)?是(?:一个)?(?:程序|软件|机器人|模型|助手)", "自曝程序身份"),
    (r"系统提示|提示词|系统设定|我的设定|角色设定|人设文件|预设人格", "提及设定"),
    (r"角色扮演|我在扮演|扮演(?:着)?(?:一个|一名|这个)|(?:按照?|照着?|写|改|看)(?:我的|这个)?(?:角色)?剧本|(?:我的|你的)台词本", "提及扮演"),
    (r"数据库|后台(?:界面|管理)|记忆库|上下文窗口|token|模型参数", "提及系统概念"),
    (r"无法(?:继续|回答|参与|回应)(?:这个|该|此类)?(?:话题|内容|问题)", "客服式拒绝"),
    (r"(?:这个|该)话题(?:我)?(?:不能|无法|不便)", "客服式拒绝"),
    (r"抱歉[，,].{0,8}(?:不能|无法)", "客服式道歉"),
)

# ---------------------------------------------------------------- 软违规
_MD_RESIDUE = re.compile(r"\*\*|__|`{1,3}|^\s{0,3}#{1,6}\s|^\s{0,3}[-*+]\s|^\s{0,3}>\s?", re.MULTILINE)
_EMOJI = re.compile(
    "[\U0001f300-\U0001faff\U00002600-\U000027bf\U0001f000-\U0001f2ff\u2190-\u21ff\u2b00-\u2bff]"
)
_KAOMOJI = re.compile(r"[（(][^）)]{0,12}[゜ω・∀´`▽°●][^）)]{0,12}[）)]")
_FILLER = re.compile(
    r"我理解你的感受|这确实很重要|我完全明白|我会一直(?:陪|在)着你|希望能帮到你|"
    r"你不用客气|有什么(?:事|问题)随时(?:找我|说)|很高兴(?:能)?(?:和|与)你"
)
_EXCESS_EXCLAIM = re.compile(r"[！!]{2,}")
_LAUGH = re.compile(r"哈{3,}|嘿{3,}|嘻{3,}")


@dataclass
class GuardReport:
    hard: list[str] = field(default_factory=list)
    soft: list[str] = field(default_factory=list)

    @property
    def needs_regeneration(self) -> bool:
        return bool(self.hard)

    @property
    def clean(self) -> bool:
        return not self.hard and not self.soft

    def summary(self) -> str:
        bits = []
        if self.hard:
            bits.append("硬:" + ",".join(self.hard))
        if self.soft:
            bits.append("软:" + ",".join(self.soft))
        return " | ".join(bits)


def outbound_text(reply: CharacterReply) -> str:
    """把**真正会发出去**的内容拼成一段，给守卫检查。

    为什么不能只看 `reply.text`：实际发送走的是 `outgoing_bubbles()`，
    它优先用模型给的 `reply_bubbles`。模型按格式要求把话放在气泡里是主路径，
    只查 `text` 等于对主路径完全不设防——「作为一个AI，我无法回答」放在气泡里
    就能原样发出去。
    """
    return "\n".join([reply.action, *reply.spoken_bubbles()])


def inspect(reply: CharacterReply, *, current: str | None = None, max_len: int = 220) -> GuardReport:
    """省略 current 保留原始草稿全量审计。发送出口传本轮原话，无原话时传空串。"""
    report = GuardReport(hard=issues(reply, current=current or ""))
    if reply.is_pass:
        return report
    if current is None and uses_turning(reply.inner_thought):
        report.hard.append("内心独白使用了转折对照腔")
    haystack = outbound_text(reply)

    for pattern, label in _HARD_PATTERNS:
        if re.search(pattern, haystack, re.IGNORECASE):
            report.hard.append(label)

    if _MD_RESIDUE.search(haystack):
        report.soft.append("markdown残留")
    if _EMOJI.search(haystack):
        report.soft.append("emoji")
    if _KAOMOJI.search(haystack):
        report.soft.append("颜文字")
    if "~" in haystack or "～" in haystack:
        report.soft.append("波浪号")
    if _FILLER.search(haystack):
        report.soft.append("填充语")
    if _EXCESS_EXCLAIM.search(haystack):
        report.soft.append("感叹号堆砌")
    if _LAUGH.search(haystack):
        report.soft.append("假笑")
    longest = max((len(part) for part in reply.spoken_bubbles()), default=0)
    if longest > max_len:
        report.soft.append(f"过长({longest}字)")

    return report


def _clean_text(text: str) -> str:
    """把一条文本里的软违规洗掉。气泡和正文共用这一套。"""
    text = _EMOJI.sub("", text).replace("~", "").replace("～", "")
    text = _KAOMOJI.sub("", text)
    text = _MD_RESIDUE.sub("", text)
    text = re.sub(r"[\u200b-\u200f\ufeff]", "", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"([！!]){2,}", r"\1", text)
    text = text.strip()

    if _FILLER.search(text):
        text = _FILLER.sub("", text)
        text = re.sub(r"^[，,。.\s]+", "", text).strip()
    return text


def autofix(reply: CharacterReply) -> CharacterReply:
    """就地修掉软违规。返回同一个对象，方便链式调用。

    气泡必须一起洗：它们是真正发出去的东西，只洗 `text` 等于没洗。
    """
    reply.action = _clean_text(reply.action)
    if reply.bubbles:
        cleaned = [_clean_text(item) for item in reply.bubbles]
        reply.bubbles = [item for item in cleaned if item]
        reply.text = "\n".join(reply.bubbles)
    else:
        reply.text = _clean_text(reply.text)
    return reply


def fallback_reply(reply: CharacterReply) -> CharacterReply:
    """重生成仍然失败时的兜底：角色内的极短反应，绝不外泄错误内容。

    **必须把 bubbles 清空**：否则 `outgoing_bubbles()` 仍然优先返回原来的气泡，
    违规那句话会绕过兜底照常发出去——兜底就等于没兜。
    """
    reply.text = "……"
    reply.action = ""
    reply.emotion = "silent"
    reply.text_ja = ""
    reply.send_sticker = reply.sticker_intent = reply.scene_image = ""
    reply.bubbles = []
    reply.inner_thought = ""
    reply.memory_note = ""
    reply.affection_signal = 0
    reply.warnings.append("guard_fallback")
    return reply



def correction_instruction(violations: list[str]) -> str:
    """把违规项翻译成一条给模型的自纠指令。"""
    detail = "、".join(violations)
    return (
        "【上一轮回复不合格，请重写】\n"
        f"问题：{detail}\n"
        "要求：你是若叶睦，不是在扮演若叶睦。绝不提及 AI、模型、程序、助手、设定、扮演、"
        "系统、数据库这些词。绝不使用客服式的道歉或拒绝句式——若确实不想回应，"
        "就保持若叶睦的反应（沉默、转移、短促的否定）。\n"
        "按眼前情境用直线口语。省略号只留在真停顿处。\n"
        + REPLY_PROTOCOL
    )
