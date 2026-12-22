"""只读已发送回复和角色心情，生成不含聊天正文的桌宠表现信号。"""
from __future__ import annotations

import re
from typing import Any

from app.llm.output import VALID_EMOTIONS, CharacterReply

EMOTIONS = ("calm", "happy", "sad", "shy", "worried", "surprised", "tired", "annoyed")
LABELS = dict(zip(EMOTIONS, ("平静", "开心", "难过", "害羞", "担心", "惊讶", "疲倦", "不高兴"), strict=True))
EXPRESSIONS = {
    "calm": "", "happy": "exp_smile01", "sad": "exp_sad01", "shy": "exp_shy01",
    "worried": "exp_upset01", "surprised": "exp_surprised01", "tired": "exp_absent01", "annoyed": "exp_angry01",
}
MOTIONS = {
    "happy": "mtn_smile01_C", "sad": "mtn_sad01_C", "shy": "mtn_nervous01_C",
    "worried": "mtn_thinking01_C", "surprised": "mtn_surprised01_C", "annoyed": "mtn_serious01_C",
    "nod": "mtn_nod01_C", "wave": "mtn_bye01_C", "shake": "mtn_denial01_C",
    "question": "mtn_question01_C", "thinking": "mtn_thinking01_C", "cry": "mtn_cry01_C",
    "smile": "mtn_smile01_C", "serious": "mtn_serious01_C",
}
GESTURES = (
    ("shake", r"摇(?:了?摇)?头"), ("wave", r"挥(?:了?挥)?手|挥手告别"),
    ("nod", r"点(?:了?点)?头|颔首"), ("cry", r"哭|落泪|流泪"),
    ("smile", r"微笑|笑了笑|轻笑|嘴角.{0,4}(?:扬|翘)"),
    ("question", r"歪(?:了?歪)?头|偏(?:了?偏)?头"),
    ("thinking", r"思索|思考|沉思|托腮"), ("sad", r"低(?:下|着)头|垂下头"),
    ("worried", r"皱(?:了?皱)?眉"),
)


def gesture_for(action: str) -> str:
    for gesture, pattern in GESTURES:
        match = re.search(pattern, action)
        if match and not re.search(r"(?:没有|并未|不再|没|不(?!禁|由)|别|不要).{0,2}$", action[:match.start()]):
            return gesture
    return ""


def reply_signal(reply: CharacterReply, delivered: str) -> dict[str, str]:
    action = reply.action
    if not action:
        match = re.match(r"\s*[（(]([^）)]{1,40})[）)]", delivered)
        action = match[1] if match else ""
    gesture = gesture_for(action)
    emotion = reply.emotion if reply.emotion in VALID_EMOTIONS else "calm"
    if emotion == "silent":
        emotion = "calm"
    if emotion == "calm":
        emotion = {"smile": "happy", "cry": "sad", "sad": "sad", "worried": "worried"}.get(gesture, emotion)
    return {"kind": "chat", "emotion": emotion, "gesture": gesture}


def mood_emotion(state: Any) -> str:
    sub = str(getattr(state, "sub_mood", "")).strip().lower()
    if getattr(state, "remaining_turns", 0) > 0 and getattr(state, "intensity", 0) > 0:
        if sub in EMOTIONS:
            return sub
        for emotion, words in {
            "calm": ("安心", "释然", "放心", "放松", "平静"),
            "happy": ("开心", "高兴", "愉快", "微喜"), "sad": ("难过", "低落", "悲伤"),
            "shy": ("害羞", "羞涩"), "worried": ("担心", "不安", "紧张", "心疼"),
            "surprised": ("惊讶", "吃惊"), "tired": ("疲倦", "疲惫", "困倦"),
            "annoyed": ("生气", "不高兴", "烦躁"),
        }.items():
            if sub in words:
                return emotion
    mood = float(getattr(state, "mood", 0))
    return "happy" if mood >= 25 else "sad" if mood <= -25 else "calm"
