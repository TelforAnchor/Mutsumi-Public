"""会话级语音偏好与发送账本；模型台词不改变真实能力和开关。"""
from __future__ import annotations

import hashlib
import json
import random
from datetime import datetime
from typing import Any

from app.tts import persistent_request, wants_voice


class VoicePreferences:
    def __init__(self, db: Any, world: str, conversation: str) -> None:
        self.db = db
        self.key = f'voice_pref:{world}:{conversation}'

    def state(self) -> dict[str, Any]:
        raw = self.db.get_meta(self.key)
        return json.loads(raw) if raw else {'mode': 'auto', 'remaining': 0, 'expires': 0,
                                           'last_success': 0, 'last_reason': '', 'request_token': ''}

    def save(self, state: dict[str, Any]) -> None:
        self.db.set_meta(self.key, json.dumps(state, ensure_ascii=False))

    def request(self, text: str, message_id: Any, now: datetime) -> None:
        want = wants_voice(text)
        if want is None:
            return
        state = self.state()
        token = hashlib.sha256(f'{message_id}:{text}'.encode()).hexdigest()
        if state['request_token'] == token:
            return
        persistent = persistent_request(text)
        few = any(word in text for word in ('几句', '几条', '后面', '接下来'))
        state.update(mode=('requested' if want else 'text_only'), remaining=(999 if persistent else 3 if few else 1) if want else 0,
                     expires=0 if persistent else now.timestamp()+1800, request_token=token,
                     last_reason='已保存语音请求' if want else '按你的要求使用文字')
        self.save(state)

    def set_enabled(self, enabled: bool) -> None:
        state = self.state()
        state.update(mode='requested' if enabled else 'text_only', remaining=3 if enabled else 0,
                     expires=datetime.now().timestamp()+1800, request_token='', last_reason='网页调整')
        self.save(state)

    def active_request(self, now: datetime) -> bool:
        state = self.state()
        return state['mode'] == 'requested' and state['remaining'] > 0 and (not state['expires'] or now.timestamp() < state['expires'])

    def choose(self, reply: Any, settings: Any, now: datetime, *, draw=None, habit_request: bool = False) -> bool:
        state = self.state()
        if state['mode'] == 'text_only':
            return False
        if self.active_request(now):
            return True
        if now.timestamp()-state['last_success'] < int(getattr(settings, 'tts_auto_cooldown_minutes', 5))*60:
            return False
        if habit_request:
            return True
        emotion = str(reply.emotion)
        group = 'warm' if emotion in {'happy', 'shy'} else 'low' if emotion in {'sad', 'worried'} else 'normal'
        default = {'normal': 10, 'warm': 35, 'low': 20}[group]
        chance = float(getattr(settings, f'tts_auto_{group}_percent', default))/100
        return (draw or random.random)() < chance

    def note(self, reason: str) -> None:
        state = self.state()
        state['last_reason'] = reason[:240]
        self.save(state)

    def delivered(self, now: datetime) -> None:
        state = self.state()
        if self.active_request(now) and state['remaining'] < 999:
            state['remaining'] -= 1
        state.update(last_success=now.timestamp(), last_reason='语音发送成功')
        self.save(state)

    def status(self, now: datetime) -> dict[str, Any]:
        state = self.state()
        return {**state, 'voiceMode': self.active_request(now), 'autoVoice': state['mode'] != 'text_only'}


def for_turn(stack: Any, message: Any) -> VoicePreferences:
    return VoicePreferences(stack.db, getattr(stack, 'world_id', 'default'), message.conversation_id)


def migrate_single_private(db: Any, contacts: Any) -> None:
    """旧全局偏好只有归属唯一时才承接；旧存档键保留以便追溯迁移来源。"""
    marker = 'voice_pref:migration:1'
    if db.get_meta(marker):
        return
    candidates = [c for c in contacts.contacts() if c.enabled and c.kind == 'private']
    if len(candidates) == 1:
        contact = candidates[0]
        pref = VoicePreferences(db, contact.world_id, contact.key)
        if not db.get_meta(pref.key):
            try:
                remaining = int(db.get_meta('voice_mode_remaining') or ('3' if db.get_meta('voice_mode') == '1' else '0'))
            except ValueError:
                remaining = 0
            if remaining > 0:
                state = pref.state()
                state.update(mode='requested', remaining=min(999, remaining), expires=datetime.now().timestamp()+1800,
                             last_reason='承接旧版唯一私聊的语音请求')
                pref.save(state)
    db.set_meta(marker, '1')
