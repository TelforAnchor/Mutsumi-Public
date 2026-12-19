"""桌宠表现调度：短期聊天情绪、长期心情、动作冷却和手动优先。"""
from __future__ import annotations

import math
import time

from app.desktop.reactions import EMOTIONS, EXPRESSIONS, LABELS, MOTIONS

HOLD_SECONDS = {"calm": 20, "happy": 40, "sad": 60, "shy": 36, "worried": 50,
                "surprised": 16, "tired": 50, "annoyed": 40}
GESTURE_SECONDS = 2.8
FACE = {
    "happy": {"ParamMouthForm": .6, "ParamEyeLSmile": .5, "ParamEyeRSmile": .5},
    "sad": {"ParamMouthForm": -.4, "ParamBrowLForm": -.5, "ParamBrowRForm": -.5},
    "shy": {"ParamMouthForm": .25, "ParamCheek": .6, "ParamTere": .6},
    "worried": {"ParamMouthForm": -.15, "ParamBrowLY": .3, "ParamBrowRY": .3},
    "surprised": {"ParamMouthOpenY": .15, "ParamBrowLY": .45, "ParamBrowRY": .45},
    "annoyed": {"ParamMouthForm": -.3, "ParamBrowLForm": -.6, "ParamBrowRForm": -.6},
}


class ReactionPlayer:
    def __init__(self, report, *, clock=time.monotonic) -> None:
        self.report = report
        self.clock = clock
        self.model = None
        self.animation = None
        self.item = {}
        self.world = ""
        self.base = "calm"
        self.transient = "calm"
        self.until = 0.0
        self.manual_until = 0.0
        self.cooldown_until = 0.0
        self.pending = ""
        self._mood_motion = False
        self._applied = None
        self._expression = ""
        self._emotion = "calm"
        self._mode = "mood"
        self._can_apply = False
        self._auto_motion = False
        self._motion_until = 0.0
        self._gesture = ""
        self._gesture_started = 0.0
        self._params = {}
        self._names = set()
        self._preview_until = 0.0
        self._expressions = {}
        self._motions = {}

    def bind(self, model, item: dict, animation) -> None:
        self.unbind()
        self.model, self.item, self.animation = model, item, animation
        self._expressions = {name.removesuffix(".exp3"): name for name in item["expressions"]}
        self._motions = {motion["group"]: motion for motion in reversed(item["motions"])}
        names = set(model.GetParamIds())
        self._names = names
        face_names = {key for values in FACE.values() for key in values}
        self._params = {name: (model.GetParamDefaultById(name), model.GetParamMinById(name), model.GetParamMaxById(name))
                        for name in names & face_names}

    def unbind(self) -> None:
        self.model = self.animation = None
        self._applied = None
        self._auto_motion = False
        self._gesture = ""
        self._params = {}
        self._names = set()

    def receive(self, packet: dict) -> None:
        if not isinstance(packet, dict):
            return
        kind, emotion = packet.get("kind"), packet.get("emotion")
        if kind not in {"mood", "chat", "preview"} or emotion not in EMOTIONS:
            return
        now = self.clock()
        world = str(packet.get("world", self.world))
        if world != self.world:
            self._stop_auto()
            self.world = world
            self.until = 0
            self.pending = ""
            self._mood_motion = False
        if kind == "mood":
            if emotion != self.base:
                self._mood_motion = now >= self.until and now >= self.manual_until
                if self._mood_motion and (self._auto_motion or self._gesture):
                    self._stop_auto()
            self.base = emotion
            return
        self._mood_motion = False
        if kind == "preview":
            self.manual_until = self.cooldown_until = 0
            self._preview_until = now + HOLD_SECONDS[emotion]
            if self.animation is not None:
                self.animation.stop()
            self._auto_motion = False
            self._gesture = ""
        else:
            self._preview_until = 0
        changed = emotion != self._emotion
        if changed and (self._auto_motion or self._gesture):
            self._stop_auto()
        self.transient, self.until = emotion, now + HOLD_SECONDS[emotion]
        gesture = packet.get("gesture", "")
        self.pending = str(gesture or emotion) if gesture or changed or kind == "preview" else ""
        if now < self.manual_until:
            self.pending = ""  # 不积压过时动作，手动结束后只恢复仍有效的表情。

    def _stop_auto(self) -> None:
        if self._auto_motion and self.animation is not None:
            self.animation.stop()
        self._auto_motion = False
        self._gesture = ""

    def manual_override(self) -> None:
        self._stop_auto()
        if self.model is not None and self._applied is not None:
            self.model.ResetExpression()
        self.manual_until = self.clock() + 20
        self.pending = ""
        self._mood_motion = False
        self._applied = None
        self._can_apply = False

    def before_update(self, enabled: bool) -> None:
        if self.model is None:
            return
        now = self.clock()
        if self._auto_motion and (now >= self._motion_until or not self.animation.manual):
            self._stop_auto()
        self._can_apply = False
        if not enabled and now >= self._preview_until:
            self._stop_auto()
            self._mood_motion = False
            if self._applied is not None:
                self.model.ResetExpression()
                self._applied = None
            self._mode = "disabled"
            return
        if now < self.manual_until or (self.animation.manual and not self._auto_motion):
            self._mood_motion = False
            self._mode = "manual"
            return
        self._can_apply = True
        if now >= self.until:
            self.pending = ""
        self._emotion = self.transient if now < self.until else self.base
        self._mode = "preview" if now < self._preview_until else "chat" if now < self.until else "mood"
        wanted = EXPRESSIONS[self._emotion]
        self._expression = self._expressions.get(wanted) if wanted else ""
        key = (self._emotion, self._expression)
        if key != self._applied:
            if self._expression:
                self.model.SetExpression(self._expression)
            else:
                self.model.ResetExpression()
            self._applied = key
            self.report("status", values=self.status())
        pending = self.pending or (self.base if self._mood_motion and now >= self.until else "")
        self.pending = ""
        self._mood_motion = False
        if pending and now >= self.cooldown_until and pending != "calm":
            self.cooldown_until = now + 12
            group = MOTIONS.get(pending)
            motion = self._motions.get(group)
            if motion:
                self.animation.play(motion["group"], motion["index"], duration_scale=2)
                self._auto_motion, self._motion_until = True, now + 9
            else:
                self._gesture = {"happy": "nod", "wave": "nod", "cry": "sad", "shy": "sad", "tired": "sad",
                                 "worried": "thinking", "question": "thinking", "annoyed": "shake"}.get(pending, pending)
                self._gesture_started = now

    def after_update(self) -> None:
        if not self._can_apply or self.model is None:
            return
        if self._expression is None:
            for name, amount in FACE.get(self._emotion, {}).items():
                if name in self._params:
                    rest, low, high = self._params[name]
                    self.model.SetParamById(name, rest + amount * (high - rest if amount >= 0 else rest - low))
            if self._emotion == "tired":
                for name in ("ParamEyeLOpen", "ParamEyeROpen"):
                    if name in self._names:
                        self.model.SetParamById(name, self.model.GetParamValueById(name) * .65)
        t = (self.clock() - self._gesture_started) / GESTURE_SECONDS
        if self._gesture and 0 <= t <= 1:
            axis, value = {
                "nod": ("ParamAngleY", math.sin(t * math.tau) * 4),
                "shake": ("ParamAngleX", math.sin(t * math.tau * 2) * 4),
                "sad": ("ParamAngleY", -math.sin(t * math.pi) * 4),
                "thinking": ("ParamAngleZ", math.sin(t * math.pi) * 3),
                "surprised": ("ParamAngleY", math.sin(t * math.pi) * 4),
                "smile": ("ParamAngleY", math.sin(t * math.pi) * 3),
            }.get(self._gesture, ("ParamAngleY", 0))
            self.model.AddParamById(axis, value)

    def status(self) -> dict:
        return {"reactionEmotion": self._emotion, "reactionLabel": LABELS[self._emotion],
                "reactionMode": self._mode, "reactionExpression": self._expression,
                "reactionMotion": self._auto_motion or bool(self._gesture and self.clock() < self._gesture_started + GESTURE_SECONDS)}
