"""动画优先级与真实播放回调；眼、头和身体即时跟随，避免双重平滑延迟。"""
from __future__ import annotations

import time
import weakref
from collections.abc import Callable

SWAY_PARAMETERS = {
    "ParamAngleX", "ParamAngleY", "ParamAngleZ", "ParamBodyAngleX", "ParamBodyAngleY", "ParamBodyAngleZ",
    "ParamBodyAngleY2", "ParamBodyAngleupdown", "ParamBodyPositionX", "ParamBodyPositionY", "ParamBreath",
}


class Animation:
    def __init__(self, model, item: dict, report: Callable) -> None:
        self.model = model
        self.report = report
        self.idle = next((m["group"] for m in item["motions"] if "idle" in m["group"].lower()
                          and (m["group"].endswith("_C") or m["group"].endswith("_01"))), "")
        self.manual = False
        self.phase = "idle"
        self._generation = 0
        self._deadline = 0.0
        self._duration_scale = 1.0
        self._last_frame = time.monotonic()
        self._rest_pose = {name: model.GetParamDefaultById(name) for name in model.GetParamIds()
                           if name in SWAY_PARAMETERS}

    def play(self, group: str, index: int, *, duration_scale: float = 1.0) -> None:
        self.stop()
        self._duration_scale = max(1.0, duration_scale)
        self.manual = True
        self.phase = "starting"
        self._deadline = time.monotonic() + 2
        generation = self._generation
        player_ref = weakref.ref(self)

        def started(*_args):
            player = player_ref()
            if player is not None and generation == player._generation:
                player.phase = "playing"
                player.report("status", values={"motion": group, "motionPhase": player.phase})

        def finished(*_args):
            player = player_ref()
            if player is not None and generation == player._generation:
                player.manual = False
                player.phase = "idle"
                player.report("status", values={"motion": "", "motionPhase": player.phase})

        self.model.StartMotion(group, index, 3, onStart=started, onFinish=finished)
        self.report("status", values={"motion": group, "motionPhase": self.phase})

    def stop(self) -> None:
        self._generation += 1
        self.model.StopAllMotions()
        self.manual = False
        self.phase = "idle"
        self._duration_scale = 1.0

    def update(self, x: float, y: float, width: int, height: int, follow: bool) -> None:
        # SDK 自带拖动平滑保持居中；在动作更新后叠加即时跟随，手动动作优先。
        self.model.Drag(width / 2, height / 2)
        if self.idle and not self.manual and self.model.IsMotionFinished():
            self.model.StartMotion(self.idle, 0, 1)
        now = time.monotonic()
        delta = max(0.0, min(.25, now - self._last_frame))
        self._last_frame = now
        self.model.Update(delta / self._duration_scale if self.manual else delta)
        if self.phase == "starting" and time.monotonic() > self._deadline:
            self.stop()
            self.report("error", message="动作未开始播放，请检查桌宠日志")
        if not self.manual:
            # 待机动作和呼吸产生的晃动减至三分之一；不缩小手动动作、眼动或表情。
            for name, rest in self._rest_pose.items():
                value = self.model.GetParamValueById(name)
                self.model.SetParamById(name, rest + (value - rest) / 3)
        if not self.manual and follow:
            gaze_x = max(-1.0, min(1.0, (x - width / 2) / (width / 2)))
            gaze_y = max(-1.0, min(1.0, (height / 2 - y) / (height / 2)))
            self.model.SetParamById("ParamEyeBallX", gaze_x)
            self.model.SetParamById("ParamEyeBallY", gaze_y)
            # 头部跟随在上轮基础上再减半；身体跟随和眼动保持不变。
            self.model.AddParamById("ParamAngleX", gaze_x * 7.5)
            self.model.AddParamById("ParamAngleY", gaze_y * 7.5)
            self.model.AddParamById("ParamAngleZ", gaze_x * gaze_y * -7.5)
            self.model.AddParamById("ParamBodyAngleX", gaze_x * 5)
