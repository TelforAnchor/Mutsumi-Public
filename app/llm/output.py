"""模型输出的解析与规整。

角色模型被要求返回 JSON，但现实里它偶尔会：
  · 包一层 ```json 代码块
  · 前面先说一句人话
  · 少给字段 / 字段名拼错 / 用中文冒号
  · 直接回一段纯文本（尤其在被追问时）

所以解析必须是"能救就救"的，不能一失败就丢消息。
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass, field

PASS_SENTINEL = "[PASS]"

_JSON_FENCE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL)
_BRACKET_ACTION = re.compile(r"[（(][^）)]{1,500}[）)]")

_STAGE_ACTION = re.compile(
    r"^(?:(?:她|他|若叶睦|小睦|睦|动作[:：]|旁白[:：])"
    r"|(?:轻轻|慢慢|默默|微微|稍稍|缓缓|悄悄|又)*"
    r"(?:点(?:了?点)?头|摇(?:了?摇)?头|低[下着]?头|抬[起了]?头|"
    r"挥(?:了?挥)?手|颔首|微笑|笑了笑|轻笑|叹了?口?气|"
    r"垂下|歪头|皱眉|眨眼|抿(?:了?抿)?嘴|沉默|停顿|看向|移开|转身|"
    r"放下|拿起|伸手|靠近|递[过给出]|坐下|站起|喝了|捧起)"
    r"|(?:she|he|mutsumi|nods|smiles|sighs|waves|pauses)\b)",
    re.IGNORECASE,
)

VALID_EMOTIONS = {
    "calm",
    "silent",
    "shy",
    "happy",
    "sad",
    "worried",
    "surprised",
    "tired",
    "annoyed",
}

AVAILABILITIES = ("sleeping", "busy", "break", "free")
PRESENCES = ("together", "remote")


@dataclass(frozen=True)
class StateUpdate:
    location: str = ""
    activity: str = ""
    availability: str = ""
    presence: str = ""
    co_location: str = ""
    presence_reason: str = ""

    @classmethod
    def parse(cls, data: object) -> StateUpdate | None:
        if not isinstance(data, dict):
            return None

        def value(key: str, limit: int = 120) -> str:
            item = data.get(key)
            return " ".join(item.split())[:limit] if isinstance(item, str) else ""

        availability, presence = value("availability").lower(), value("presence").lower()
        parsed = cls(
            location=value("location"), activity=value("activity", 240),
            availability=availability if availability in AVAILABILITIES else "",
            presence=presence if presence in PRESENCES else "",
            co_location=value("co_location"), presence_reason=value("presence_reason", 240),
        )
        return parsed if any(vars(parsed).values()) else None


@dataclass
class CharacterReply:
    text: str = ""
    text_ja: str = ""
    emotion: str = "calm"
    action: str = ""
    affection_signal: int = 0
    send_sticker: str = ""
    memory_note: str = ""
    # 模型直接给出的分段。比服务端机械切句更自然——节奏由她自己控制。
    bubbles: list[str] = field(default_factory=list)
    # 内心独白。只给后台看，永远不会发出去（发出去就出戏了）。
    inner_thought: str = ""
    parse_ok: bool = True
    raw: str = ""
    warnings: list[str] = field(default_factory=list)
    material_ids: list[int] = field(default_factory=list)
    promise: dict = field(default_factory=dict)
    delivery_channel: str = "auto"
    intentional_silence: bool = False
    state_update: StateUpdate | None = None
    sticker_intent: str = ""
    sticker_as_message: bool = False
    scene_image: str = ""

    @property
    def wants_sticker(self) -> bool:
        return bool(self.send_sticker.strip() or self.sticker_intent.strip())

    @property
    def is_pass(self) -> bool:
        return self.intentional_silence or self.raw.strip().startswith(PASS_SENTINEL)

    @property
    def silent(self) -> bool:
        """既没有说话，也没有动作 —— 那就是真的不出声。"""
        return not self.text.strip() and not self.action.strip() and not self.bubbles and not self.wants_sticker

    def spoken_bubbles(self) -> list[str]:
        """台词始终优先使用模型分段。text 只兼容未提供台词气泡的旧回复。"""
        return _reply_parts(self)[1]

    def outgoing(self, *, include_action: bool = True) -> str:
        action, bubbles = _reply_parts(self)
        if include_action and action:
            bubbles.insert(0, f"（{action}）")
        return "\n".join(bubbles)

    def outgoing_bubbles(self) -> list[str]:
        """纯文字渠道只在第一个气泡渲染一次动作。"""
        action, bubbles = _reply_parts(self)
        if action:
            if bubbles:
                separator = "" if self.bubbles else "\n"
                bubbles[0] = f"（{action}）{separator}{bubbles[0]}"
            else:
                bubbles.append(f"（{action}）")
        return bubbles


def _squeeze(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def _paren_groups(text: str) -> Iterator[tuple[int, int]]:
    pairs = {"(": ")", "（": "）"}
    expected: list[str] = []
    start = 0
    for index, char in enumerate(text):
        if char in pairs:
            if not expected:
                start = index
            expected.append(pairs[char])
        elif expected and char == expected[-1]:
            expected.pop()
            if not expected:
                yield start, index + 1


def _unwrap_action(value: str) -> str:
    value = value.strip()
    while value and next(_paren_groups(value), None) == (0, len(value)):
        value = value[1:-1].strip()
    return value


def split_action_and_speech(text: str, action: str = "") -> tuple[str, str]:
    """拆开旧消息的括号动作与台词，保留普通的括号补充说明。"""
    actions: dict[str, str] = {}
    action = _unwrap_action(action)
    if action:
        groups = list(_paren_groups(action))
        values = [action[lo:hi] for lo, hi in groups]
        if _squeeze("".join(values)) != _squeeze(action):
            values = [action]
        for item in values:
            for part in _unwrap_action(item).split("；"):
                if value := _unwrap_action(part):
                    actions.setdefault(_squeeze(value), value)

    parts = []
    start = 0
    for lo, hi in _paren_groups(text):
        value = _unwrap_action(text[lo:hi])
        key = _squeeze(value)
        before = text[start:lo]
        known = key in actions or all(_squeeze(part) in actions for part in value.split("；"))
        if value and (known or not before.rsplit("\n", 1)[-1].strip() or _STAGE_ACTION.match(value)):
            if not known:
                for part in value.split("；"):
                    if item := _unwrap_action(part):
                        actions.setdefault(_squeeze(item), item)
            parts.append(before)
            start = hi
    parts.append(text[start:])
    speech = re.sub(r"\n(?:[^\S\n]*\n){2,}", "\n\n", "".join(parts)).strip()
    return "；".join(actions.values()), speech


def _reply_parts(reply: CharacterReply) -> tuple[str, list[str]]:
    action, _ = split_action_and_speech("", reply.action)
    source = [item for item in reply.bubbles if item.strip()] or [reply.text]
    bubbles = []
    for item in source:
        found, speech = split_action_and_speech(item, action)
        if not action:
            action = found
        if speech:
            bubbles.append(speech)
    return action, bubbles


def normalize_reply(reply: CharacterReply) -> CharacterReply:
    action, speech = _reply_parts(reply)
    reply.action = action
    reply.text = "\n".join(speech)
    if reply.bubbles:
        reply.bubbles = speech
    return reply


def format_together_text(text: str, action: str = "") -> str:
    clean_action, speech = split_action_and_speech(text, action)
    return "\n".join(part for part in (f"（{clean_action}）" if clean_action else "", speech) if part)


def _extract_json_object(raw: str) -> str | None:
    """从任意文本里抠出第一个"看起来完整"的 JSON 对象。"""
    fence = _JSON_FENCE.search(raw)
    if fence:
        raw = fence.group(1)

    start = raw.find("{")
    if start < 0:
        return None

    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(raw)):
        char = raw[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return raw[start : index + 1]
    return None


def _coerce_int(value: object, default: int = 0) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int | float):
        try:
            return int(value)
        except (OverflowError, ValueError):
            return default
    if isinstance(value, str):
        match = re.search(r"-?\d+", value)
        if match:
            return int(match.group())
    return default


def _coerce_str(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list | tuple):
        return " ".join(_coerce_str(item) for item in value)
    return str(value)


def parse_reply(raw: str) -> CharacterReply:
    """把模型的原始输出变成 CharacterReply。绝不抛异常。"""
    raw = raw or ""
    reply = CharacterReply(raw=raw)
    text = raw.strip()

    if text.startswith(PASS_SENTINEL):
        reply.emotion = "silent"
        return reply

    fence = _JSON_FENCE.fullmatch(text)
    payload = fence[1].strip() if fence else text
    if payload.startswith("["):
        try:
            data = json.loads(payload)
        except ValueError:
            data = None
        if isinstance(data, list) and all(isinstance(item, str) for item in data):
            recovered = _from_dict({"reply_bubbles": data}, raw)
            recovered.warnings.append("recovered_string_array")
            return recovered
        if isinstance(data, list) or re.match(r'\[\s*(?:["{\[\d-]|true\b|false\b|null\b)', payload):
            reply.parse_ok = False
            reply.warnings.append("invalid_reply_array")
            return reply

    candidate = _extract_json_object(text)
    if candidate is not None:
        try:
            data = json.loads(candidate)
            if isinstance(data, dict):
                return _from_dict(data, raw)
        except (ValueError, TypeError):
            reply.warnings.append("json_parse_failed")

    # 兜底：当成纯文本。把明显的 JSON 残渣剥掉。
    cleaned = _JSON_FENCE.sub("", text).strip()
    if cleaned.startswith("{"):
        cleaned = ""
    reply.text = cleaned
    reply.parse_ok = False
    reply.warnings.append("fell_back_to_plain_text")
    return normalize_reply(reply)


def _from_dict(data: dict[str, object], raw: str) -> CharacterReply:
    reply = CharacterReply(raw=raw, state_update=StateUpdate.parse(data.get("state_update")))
    channel = data.get("delivery_channel", "auto")
    reply.delivery_channel = channel if isinstance(channel, str) and channel in {"auto", "text", "voice"} else "auto"

    reply.text = _coerce_str(data.get("text") or data.get("reply") or "").strip()
    reply.text_ja = _coerce_str(data.get("text_ja") or data.get("ja") or "").strip()
    reply.action = _coerce_str(data.get("action") or "").strip()
    reply.memory_note = _coerce_str(data.get("memory_note") or "").strip()
    reply.send_sticker = _coerce_str(data.get("send_sticker") or data.get("sticker") or "").strip()
    reply.sticker_intent = _coerce_str(data.get("sticker_intent") or "").strip()[:60]
    reply.sticker_as_message = data.get("sticker_as_message") is True
    if isinstance(data.get("promise"), dict):
        reply.promise = data["promise"]
    reply.scene_image = data.get("scene_image", "").strip()[:350] if isinstance(data.get("scene_image"), str) else ""
    reply.inner_thought = _coerce_str(data.get("inner_thought") or "").strip()
    ids = data.get("material_ids")
    if isinstance(ids, list):
        reply.material_ids = [item for item in ids if type(item) is int and item > 0][:12]

    # 分段：模型给 reply_bubbles 就用它，没有再看有没有单条的 bubbles
    raw_bubbles = data.get("reply_bubbles") or data.get("bubbles")
    if isinstance(raw_bubbles, list):
        reply.bubbles = [
            _coerce_str(item).strip() for item in raw_bubbles if _coerce_str(item).strip()
        ][:10]
    elif isinstance(raw_bubbles, str) and raw_bubbles.strip():
        reply.bubbles = [part.strip() for part in raw_bubbles.split("\n") if part.strip()][:10]

    emotion = _coerce_str(data.get("emotion") or data.get("new_mood") or "").strip().lower()
    if emotion in VALID_EMOTIONS:
        reply.emotion = emotion
    elif emotion:
        reply.warnings.append(f"unknown_emotion:{emotion}")

    signal = _coerce_int(data.get("affection_signal"), 0)
    reply.affection_signal = max(-1, min(1, signal))

    normalize_reply(reply)
    reply.intentional_silence = (
        reply.emotion == "silent" and reply.silent
        and data.get("reply_bubbles") == [] and data.get("text") == "" and data.get("action") == ""
    )
    return reply


def filter_repeated_bubbles(
    bubbles: list[str], recent_texts: list[str] | tuple[str, ...] = ()
) -> list[str]:
    """去掉与最近回复重复、或本轮内部重复的气泡。

    只比较去掉动作和空白后的正文；短句「嗯/好」也去重，但不做模糊改写——
    真正的语义重复交给 prompt 的【去重】规则，这里负责挡住用户最烦的
    「同一句话短时间连发两遍」。
    """
    recent = {_squeeze(_BRACKET_ACTION.sub("", str(text))) for text in recent_texts}
    def silence_key(value: str) -> str:
        return "<silence>" if value and re.fullmatch(r"[.…。·\s]+", value) else value
    recent = {silence_key(item) for item in recent}
    recent = {item for item in recent if item}
    recent_actions = {_squeeze(action) for text in recent_texts for action in _BRACKET_ACTION.findall(str(text))}
    seen: set[str] = set()
    result: list[str] = []
    for bubble in bubbles or []:
        core = _squeeze(_BRACKET_ACTION.sub("", str(bubble)))
        core = silence_key(core)
        if core:
            duplicated = core in seen or core in recent
            if not duplicated and len(core) >= 4:
                duplicated = any(
                    core in previous or previous in core for previous in recent if len(previous) >= 4
                )
            if duplicated:
                actions = {_squeeze(a) for a in _BRACKET_ACTION.findall(str(bubble))}
                # 克制短句/沉默可反复出现，但新的肢体表达不能随正文一起被吞掉。
                if (core != "<silence>" and len(core) > 3) or not actions or actions <= recent_actions:
                    continue
            seen.add(core)
        result.append(str(bubble).strip())
    return [item for item in result if item]


def is_silence_reply(reply: CharacterReply) -> bool:
    core = "".join(reply.spoken_bubbles()).strip()
    return bool(core and re.fullmatch(r"[.…。·\s]+", core))


def has_reply_action(reply: CharacterReply) -> bool:
    return bool(reply.action.strip() or _BRACKET_ACTION.search(reply.text)
                or any(_BRACKET_ACTION.search(b) for b in reply.bubbles))
