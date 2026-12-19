"""空正文的恢复链：思考草稿回退 → 极短上下文重试 → 本地兜底。

**这一整套是照桌宠的标准做的。** 它的判定与话术（字面量见 `var/tmp/pet_literals.txt`）：

    [Reasoning回退] content为空，reasoning_content长度=
    [Reasoning回退] content为空，但从reasoning_content中提取到了JSON内容 (
    【大模型空 content 原始返回】
    【大模型返回异常】接口请求成功，但没有取到可用回复，正在尝试短上下文重试。原因：
    【空回复短重试】主请求没有可用 content，正在用短上下文自动重试一次。
    【空回复短重试成功】已用极短上下文重新取得回复。原始空返回已被拦截。
    【空回复短重试仍无可用回复】原因：
    【空回复本地兜底】短重试仍无可用正文，已使用最小本地回复继续本轮；未写入 reasoning_content。原因：
    (content_and_reasoning_empty：reasoning_content也为空)  /  (reasoning_only：reasoning_content有…)

它还留了一个 QA 开关 `【空 content 故障复现】已开启：下一次真实聊天主请求会被强制视为空回复。`
专门用来复现这条路径——说明这不是边角情况，是真实高频故障。

---

**为什么我们必须补这一层**：推理型模型（`deepseek-v4` 这类）经常「只想不答」——
`content` 返回**空字符串**、真正的输出全在 `reasoning_content` 里。

旧代码只判了 `content is None`：

    if content is None:
        content = message.get("reasoning_content") or ""

两个问题：
  1. 现实里返回的是 `content: ""`（空字符串），**不是 None**，所以这条回退根本不触发，
     整轮回复直接退化成省略号。
  2. 就算触发了，它是把思考草稿**原文**当正文用。草稿是散文式推理，
     下游的纯文本兜底会把她的「心里话」当消息发出去 —— 这比空回复更糟。

桌宠的做法是**先试着从草稿里抠出 JSON**，抠不到才重试，而不是把草稿原文发出去。
本模块就是这个顺序。
"""

from __future__ import annotations

from dataclasses import dataclass

from app.llm.output import CharacterReply, _extract_json_object, parse_reply
from app.llm.protocol import REPLY_PROTOCOL

EMPTY_RETRY_EVENT = (
    "(System Event: 上一次未提交可用正文，正在进行短重试。"
    "只根据他最后一句正常回应，不输出 reasoning_content。"
    "需要说话时填写 reply_bubbles，动作按情境选择。"
    f"{REPLY_PROTOCOL})"
)


@dataclass
class EmptyReport:
    """空回复的分型，对应桌宠那两个括号里的诊断标签。"""

    content: str = ""
    reasoning: str = ""

    @property
    def content_empty(self) -> bool:
        return not self.content.strip()

    @property
    def reasoning_empty(self) -> bool:
        return not self.reasoning.strip()

    @property
    def reasoning_chars(self) -> int:
        return len(self.reasoning.strip())

    @property
    def kind(self) -> str:
        if self.content_empty and self.reasoning_empty:
            return "content_and_reasoning_empty"
        if self.content_empty:
            return "reasoning_only"  # 有草稿没正文 —— 正是能救的那一类
        return "ok"

    def line(self) -> str:
        return f"{self.kind}｜正文 {len(self.content.strip())} 字，思考草稿 {self.reasoning_chars} 字"


def inspect_empty(content: str, reasoning: str) -> EmptyReport:
    """判断这一轮到底什么都没拿到，还是「只想不答」。"""
    return EmptyReport(content=content or "", reasoning=reasoning or "")


def usable(reply: CharacterReply) -> bool:
    """这一轮有没有拿到**可以据以行动**的结果。

    「空回复」的判据是没有任何可发内容（`silent`），而不是解析失败——
    模型偶尔回一段纯文本也是合法回复，不该被当成空回复去重试。

    **`[PASS]` 必须算「拿到了」**：那是她主动选择不开口，是一个明确的决定，
    不是"没取到回复"。若把它也送进重试，她的沉默会被系统强行推翻成一段话
    （实测：`[PASS]` 被误判后，重试拿回了「嗯。」并发了出去）。
    """
    return reply.is_pass or not reply.silent


def recover_from_reasoning(reasoning: str) -> CharacterReply | None:
    """从思考草稿里抠出 JSON 正文。抠不到返回 None。

    桌宠的做法（`[Reasoning回退] content为空，但从reasoning_content中提取到了JSON内容`）：
    **只认草稿里的 JSON**，不把草稿原文当正文 —— 草稿是给模型自己看的推理，
    原文发出去就是我们这边「出戏」的典型来源。
    """
    text = (reasoning or "").strip()
    if not text:
        return None

    candidate = _extract_json_object(text)
    if candidate is None:
        return None

    reply = parse_reply(candidate)
    if not reply.parse_ok or not usable(reply):
        return None

    reply.warnings.append("recovered_from_reasoning")
    return reply
