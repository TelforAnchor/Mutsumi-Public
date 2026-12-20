"""内部字段与可见文字分离；不从台词标签推断或执行状态更新。"""
from __future__ import annotations

import json
import re

from app.llm.output import VALID_EMOTIONS, CharacterReply, normalize_reply

REPLY_JSON_SHAPE = (
    '{"inner_thought":"","reply_bubbles":[],"text":"","text_ja":"","emotion":"calm",'
    '"action":"","affection_signal":0,"send_sticker":"","memory_note":"","delivery_channel":"auto",'
    '"state_update":{"location":"","activity":"","availability":"","presence":"","co_location":""}}'
)
REPLY_PROTOCOL = (
    "【输出协议】最外层只提交一个合法 JSON（json）对象 {...}，填全以下字段。"
    "即使只答一个「嗯。」也禁止裸数组，不输出代码块、分析或解释。\n"
    f"{REPLY_JSON_SHAPE}\n"
    "inner_thought 必填，写第一人称内心活动，保持直线、真实，永不外发。"
    "reply_bubbles 是唯一台词来源，每条写一句实际说的话。text 留空。"
    "历史的时间、交付渠道和场景标记只供理解。台词和动作里不复述这些标记或系统提示。"
    "action 单独写当下的微动作，去掉外层括号，台词里不重复。无需动作时填空字符串。"
    "emotion 可为 calm | silent | shy | happy | sad | worried | surprised | tired | annoyed。"
    "affection_signal 为 -1、0 或 1。text_ja、send_sticker、memory_note 无内容填空字符串。"
    "state_update 只填有依据的当前角色细节，可留空字段。availability 可填 sleeping | busy | break | free，"
    "presence 可填 together | remote。用户的位置和同处关系以已确认状态为准。"
    "无台词时用空 reply_bubbles；全无表达时填空台词和动作，emotion 用 silent。"
)

_FIELD = re.compile(r'^\s*[#*`"\s]*(delivery_channel|affection_signal|memory_note|sticker_intent|sticker_as_message|scene_image|send_sticker|inner_thought|state_update|emotion|情绪|亲近信号|记忆候选)'
                    r'["`\s]*[:：]\s*(.*)$', re.I)
_INLINE_FIELD = re.compile(r'\b(?:affection_signal|memory_note|sticker_intent|sticker_as_message|scene_image|send_sticker|inner_thought|state_update)\b["\s]*[:：]', re.I)
_RECORDING_ACTION = re.compile(r'(?:按|点|松开|摁).{0,8}(?:录音|语音)(?:键|按钮)?|(?:录好|录完|发送|发出).{0,6}语音|语音.{0,6}(?:发出|发送成功)')
RECORDING_ACTION = re.compile(_RECORDING_ACTION.pattern + r'|(?:手机|麦克风).{0,12}(?:嘴边|唇边|嘴旁)')
_NUMBER_REFERENCE = re.compile(r'\[\[\s*\d+\s*\]\]')
_HISTORY_TAG = re.compile(
    r"[\[【](?:原消息时间[ \t:：]+\d{4}-\d{2}-\d{2}[T ][0-9:.+Z-]+"
    r"|实际交付[ \t]*[:：][ \t]*(?:文字|语音转写)|原消息场景[ \t]*[:：][ \t]*(?:同处|隔屏))[ \t]*[\]】]"
)
_RATE_NOTICE = re.compile(r"^[ \t]*用户消息过频[，,][ \t]*(?:请)?等待后继续[。.!！]?[ \t]*$")


def clean_game_text(text: str) -> str:
    return _NUMBER_REFERENCE.sub("", text).strip()


def parse_game_comment(raw: str) -> CharacterReply | None:
    """定时游戏发言只接受明确台词或表情选择。格式不完整时保持沉默。"""
    try:
        result = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(result, dict):
        return None
    if result.get("should_speak", True) is not True:
        return None
    visual = {k: result[k].strip()[:limit] for k, limit in
              (("send_sticker", 120), ("sticker_intent", 60), ("scene_image", 350))
              if isinstance(result.get(k), str)}
    visual["sticker_as_message"] = result.get("sticker_as_message") is True
    bubbles = result.get("reply_bubbles")
    candidates = bubbles if isinstance(bubbles, list) else [result.get("text")]
    emotion = result.get("emotion")
    for candidate in candidates:
        if not isinstance(candidate, str):
            continue
        spoken = clean_reply(CharacterReply(text=clean_game_text(candidate))).spoken_bubbles()
        if spoken and any(char.isalnum() for char in spoken[0]):
            return CharacterReply(
                text=spoken[0], **visual,
                emotion=emotion if isinstance(emotion, str) and emotion in VALID_EMOTIONS else "calm",
                delivery_channel="text",
            )
    if visual.get("send_sticker") or visual.get("sticker_intent"):
        return CharacterReply(text="", delivery_channel="text", **visual)
    return None


def voice_action(reply: CharacterReply) -> bool:
    return bool(RECORDING_ACTION.search(reply.action) or any(
        RECORDING_ACTION.search(m[0]) for text in (reply.text, *reply.bubbles)
        for m in re.finditer(r'[（(][^）)]*[）)]', text)))


def clean_visible(text: str) -> str:
    visible = []
    for line in str(text or "").splitlines():
        cleaned = _HISTORY_TAG.sub("", line)
        if (cleaned != line and not cleaned.strip()) or _RATE_NOTICE.fullmatch(cleaned.strip()):
            continue
        visible.append(cleaned)
    text = "\n".join(visible)
    lines = text.splitlines()
    for index, line in enumerate(lines):
        field = _FIELD.match(line)
        if not field:
            continue
        key, value = field.groups()
        if key.casefold() in {"emotion", "情绪"} and value.strip(' "\',。').casefold() not in VALID_EMOTIONS:
            continue
        if key.casefold() in {"affection_signal", "亲近信号"} and not re.fullmatch(r'["\s]*[-+]?\d+[",\s]*', value):
            continue
        return "\n".join(lines[:index]).strip()
    inline = _INLINE_FIELD.search(str(text or ""))
    if inline:
        return str(text)[:inline.start()].rstrip(' \n\t（("\'')
    return str(text or "").strip()


def clean_reply(reply: CharacterReply) -> CharacterReply:
    before = (reply.text, reply.action, list(reply.bubbles))
    if any(_HISTORY_TAG.search(text) for text in (reply.text, reply.action, *reply.bubbles)):
        reply.warnings.append("history_annotation_removed")
    if reply.delivery_channel == "auto" and voice_action(reply):
        reply.delivery_channel = "voice"
    reply.text = clean_visible(reply.text)
    reply.action = clean_visible(reply.action)
    reply.bubbles = [value for item in reply.bubbles if (value := clean_visible(item))]
    # 实际录制/发送由通道执行，不能用括号动作冒充成功；台词及其余动作保留。
    def real_action(text: str) -> str:
        return re.sub(r'[（(][^）)]*[）)]', lambda m: '' if _RECORDING_ACTION.search(m[0]) else m[0], text).strip()

    reply.text = real_action(reply.text)
    reply.bubbles = [value for item in reply.bubbles if (value := real_action(item))]
    if _RECORDING_ACTION.search(reply.action):
        reply.action = ''
    if before != (reply.text, reply.action, reply.bubbles):
        reply.warnings.append("protocol_fields_removed")
    return normalize_reply(reply)
