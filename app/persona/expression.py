"""同次请求内的理解、表达分层及保守的语气偏移检测。"""
from __future__ import annotations

import re
from typing import Any

UNDERSTANDING = (
    "【理解与选择】依据身份、世界观、真实经历和已确认的后天相处规则理解眼前的事，"
    "允许有细腻的感受、自己的关注和犹豫，再选择要不要行动、要不要说。"
    "知道他忙不代表每次都要劝休息，亲近不代表必须热情回应。"
    "内部感受、工具过程与最终对他说的话分别处理。"
)
REGISTER = (
    "【最终表达】v6.1。平静微沉，多想少说，台词与内心都用直线口语。"
    "常态一条 1~12 字的短气泡，只有必要的新信息才加第二条。"
    "熟悉植物或吉他、真情绪或接住他的内耗时，可说两三条朴素短句，说完就停。"
    "道谢可说“谢谢”。省略号只在真停顿处使用。禁用反而、其实、不过、毕竟、却、倒也、"
    "虽然……但是、不仅……还、不是……而是、与其说等转折对照腔。"
    "不播报情绪，不复述安排，不堆安慰和叮嘱，不用撒娇尾音、波浪号、Emoji 或颜文字。"
)
OUTPUT = REGISTER + (
    "【发送渠道】delivery_channel：voice 表示想真实发语音，text 表示文字，auto 交给日常偏好。"
    "台词只写实际要说的话；实际交付前不声称已发送，不模拟录音。"
)

_TURNING = re.compile(
    r"反而|其实|毕竟|倒也|与其说|但是|然而|不过(?!去|来|关|夜)|(?<![退冷忘推])却(?!步|退|下)"
    r"|(?:虽然|虽说)[^！？\n]{0,100}但(?!愿|求|凭)"
    r"|不[仅但][^！？\n]{0,100}(?:还|而且)"
    r"|(?:不是|并非)[^！？\n]{1,55}而是"
)


def uses_turning(text: str) -> bool:
    return bool(_TURNING.search(text))

def repeated_style_hint(messages: list[dict]) -> str:
    """A preference for this turn only; factual corrections and requested explanations stay available."""
    recent = [m["content"] for m in messages if m.get("role") == "assistant" and isinstance(m.get("content"), str)][-5:]
    patterns = (
        (r"(?:不是|并非|与其说)[^。！？\n]{1,55}(?:而是|不如说)", "先否定再转折"),
        (r"首先[^。！？]{0,120}其次|总而言之|综上所述|归根结底", "分点讲解或总结"),
        (r"如果你愿意.{0,12}我可以|你想让我.{0,12}[吗么]|需要我.{0,15}[吗么]", "以提供服务的问句收尾"),
        (r"你真正(?:在意|想要|需要)的|这恰恰说明|这正是.{0,18}的意义", "替对方定性或升华"),
    )
    repeated = [name for pattern, name in patterns if sum(bool(re.search(pattern, text)) for text in recent) >= 2]
    if not repeated:
        return ""
    return "近几次说话已经重复用过" + "、".join(repeated) + "。这次优先直接说眼前的事，说完就停。他需要纠正或明确追问时照常回答。"


_AI_COUNSELOR = re.compile(
    r"不回(?:复)?也没关系|不用勉强自己|随时都?可以告诉我|给你留点空间|想说也行[，, ]*不想说也行|我不催|"
    r"想.{1,8}(?:就|也行|都可以)[，,、 ]*不.{1,8}(?:也行|也没关系|就算了|也无所谓)"
    r"|(?:^|[。！？\n])(?:不急[，,、 ]*)?我不(?:催|逼)你?(?:[。！]|$)"
)


def issues(reply: Any, *, current: str = "") -> list[str]:
    if reply.is_pass:
        return []
    speech = "\n".join(reply.spoken_bubbles())
    result = []
    if uses_turning(speech.replace("\n", "")):
        result.append("使用了转折对照腔，按当下事实和情绪走直线，直接说出来")
    if _AI_COUNSELOR.search(speech):
        result.append("用了“想说也行不想说也行/我不催”这类AI安抚套话，去掉说教式放行，直接安静回应眼前的事")
    care = sum(bool(re.search(pattern, speech)) for pattern in ("记得喝水", "记得休息", "别太累", "注意安全"))
    if care >= 2 and not re.search("累|困|熬夜|危险|休息|难受|生病|开车", current):
        result.append("没有对应情境却堆叠叮嘱，只保留此刻需要的回应")
    return result
