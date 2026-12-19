"""连接聊天/心情与一个桌宠；只关联选定私聊，不改变任何记忆或启动状态。"""
from __future__ import annotations

import time
from collections import deque

from app.desktop.reactions import mood_emotion, reply_signal


class DesktopBridge:
    def __init__(self, pet, contacts, memory) -> None:
        self.pet = pet
        self.contacts = contacts
        self.memory = memory
        self._last_base = None
        self._speech = deque(maxlen=20)

    def target(self):
        from app.private_owner import owner
        return owner(self.contacts, self.memory.settings)

    def targets(self) -> list[dict[str, str]]:
        partner = self.target()
        return [{"value": partner.key, "label": partner.label}] if partner else []

    def info(self) -> dict:
        target = self.target()
        return {"targets": self.targets(), "selected": target.key if target else "",
                "label": target.label if target else "暂无可关联的私聊"}

    def speech_since(self, cursor):
        now = time.monotonic()
        return [{"seq": seq, "text": text} for seq, at, text in tuple(self._speech)
                if seq > cursor and now - at < 10]

    def sync(self) -> None:
        if not self.pet.status()["running"] or not self.pet.config["auto_react"]:
            return
        target = self.target()
        emotion = mood_emotion(self.memory.role_snapshot().character) if target else "calm"
        process_id = getattr(self.pet.process, "pid", id(self.pet.process))
        key = (process_id, target.key if target else "", target.world_id if target else "", emotion)
        if key != self._last_base and self.pet.command(
            "react", packet={"kind": "mood", "emotion": emotion, "gesture": "", "world": target.key if target else ""}
        ):
            self._last_base = key

    def reply(self, reply, conversation_id: str, world_id: str, delivered: str) -> None:
        if not delivered:
            return
        target = self.target()
        if target is None or target.key != conversation_id or target.world_id != world_id:
            return
        watch = getattr(self.memory.settings, "companion_watch_enabled", False)
        if getattr(self.memory.settings, "cloud_brain_mode", False) and (self.memory.settings.resource_game_mode or watch):
            from app.llm.output import split_action_and_speech
            _, spoken = split_action_and_speech(delivered, getattr(reply, "action", "") or "")
            if spoken:
                self._speech.append((time.time_ns(), time.monotonic(), spoken))
        elif watch:
            self.pet.command("speech", text=delivered, watch=True)
        elif getattr(self.pet, "game_mode", False):
            self.pet.command("speech", text=delivered)
        if not self.pet.config["auto_react"] or not self.pet.status()["running"]:
            return
        self.sync()
        packet = reply_signal(reply, delivered)
        self.pet.command("react", packet={**packet, "world": target.key})
