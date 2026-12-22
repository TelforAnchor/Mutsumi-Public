"""生成后的唯一正文：去重、清洗和语音台词均从这里派生。"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

from app.llm.guard import fallback_reply
from app.llm.output import CharacterReply, filter_repeated_bubbles, split_action_and_speech
from app.llm.protocol import clean_reply
from app.qq.sender import sanitize_outgoing
from app.tts import has_spoken_content


@dataclass
class FinalReply:
    reply: CharacterReply
    bubbles: list[str]
    deduped: bool
    fallback: bool


def finalize_reply(reply: CharacterReply, recent: list[str], *, limit: int) -> FinalReply:
    candidate = clean_reply(reply)
    action = sanitize_outgoing(candidate.action)
    last_action = next((previous for line in reversed(recent)
                        if (previous := split_action_and_speech(line)[0])), "")
    if action and not candidate.spoken_bubbles() and not candidate.wants_sticker:
        # A second nod may answer a different question. There is no speech to deduplicate.
        candidate = replace(candidate, action=action, text="", bubbles=[])
        return FinalReply(candidate, candidate.outgoing_bubbles(), False, False)
    if action and action == last_action:
        action = ""
    candidate = replace(candidate, action=action)
    rendered = [sanitize_outgoing(item) for item in candidate.outgoing_bubbles()]
    rendered = [item for item in rendered if item][:max(1, limit)]
    filtered = filter_repeated_bubbles(rendered, recent)
    if not filtered and rendered:
        # 简短应答可以自然重复，避免把正常应答变成系统状态提示。
        _, spoken = split_action_and_speech(rendered[0], action)
        brief = re.fullmatch(r"[.…\s]*(?:嗯|好|晚安|早安|午安|知道了|听到了|我在|谢谢|没事)(?:[，,][^。！？]{1,8})?[。.…！!\s]*", spoken)
        if (len(spoken) <= 3 or brief) and has_spoken_content(spoken):
            filtered = [rendered[0]]
    deduped = len(filtered) != len(rendered)
    fallback = not filtered and not candidate.wants_sticker
    if fallback:
        candidate = fallback_reply(candidate)
        return FinalReply(candidate, candidate.outgoing_bubbles(), deduped, fallback)
    speech = [body for item in filtered if (body := split_action_and_speech(item, action)[1])]
    candidate = replace(candidate, text="\n".join(speech), bubbles=speech if candidate.bubbles else [])
    return FinalReply(candidate, candidate.outgoing_bubbles(), deduped, fallback)


def voice_script(reply: CharacterReply, *, full: bool = False) -> str:
    text = "".join(reply.spoken_bubbles())
    if not full and len(text) > 24:
        cut = max(text.rfind(mark, 0, 24) for mark in "。！？，,.!?")
        text = text[:cut + 1] if cut >= 5 else text[:24]
    return text if has_spoken_content(text) else ""
