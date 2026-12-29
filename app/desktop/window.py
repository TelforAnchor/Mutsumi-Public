"""Qt 桌宠入口：透明 OpenGL 窗口、服装/动作面板与托盘。"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import threading
import time
from contextlib import suppress
from pathlib import Path

import live2d
from OpenGL import GL
from PySide6.QtCore import QLockFile, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QCursor, QIcon, QPainter, QPixmap, QSurfaceFormat
from PySide6.QtOpenGLWidgets import QOpenGLWidget
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSlider,
    QSystemTrayIcon,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app.desktop.animation import Animation
from app.desktop.assets import prepare_model
from app.desktop.catalog import catalog, load, model_root, normalize
from app.desktop.native_pass import NativePass
from app.desktop.reaction_player import ReactionPlayer
from app.desktop.sampling import ModelSampler
from app.desktop.shape import silhouette

_protocol = sys.stdout


def isolate_sdk_output() -> None:
    global _protocol
    # 保留原管道专门发送 JSON；原生 SDK 的诊断另写 stderr，避免编码/缓冲混入控制协议。
    _protocol = os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8", buffering=1)
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())


def emit(event: str, **values) -> None:
    # 父进程管道已关闭时仍须完成原生资源清理。
    with suppress(OSError, ValueError):
        print("\n" + json.dumps({"event": event, **values}, ensure_ascii=False), file=_protocol, flush=True)


class Input(QObject):
    received = Signal(dict)

    def read(self) -> None:
        try:
            for line in sys.stdin:
                try:
                    self.received.emit(json.loads(line))
                except ValueError:
                    continue
        finally:
            self.received.emit({"action": "quit"})


class Pet(QOpenGLWidget):
    def __init__(self, config: dict, data_dir: Path | None = None) -> None:
        super().__init__()
        self.config = config
        self.data_dir = data_dir or Path("var/tmp/desktop-standalone")
        self.items = catalog(model_root(config, self.data_dir))
        self.model = None
        self._quitting = False
        self.loaded_id = ""
        self.failed_id = ""
        self.drag_offset = None
        self.animation = None
        self.reactions = ReactionPlayer(emit)
        self.pending_actions = []
        self._shape = None
        self._pointer_host = self._passthrough = None
        self._was_layered = False
        self.render_pass = None
        self.sampler = None
        self.game_budget = self.fullscreen = False
        self.target_fps = config["fps"]
        self._check_placement = True
        self._sample_time = time.monotonic()
        self._sample_frames = 0
        self.frames = 0
        self.driver = ''
        self.boost_until = self.next_check = 0.
        self.last_cursor = None
        self._next_mask = 0.0
        self.controls = None
        self.setWindowTitle("小睦 Live2D 桌宠")
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool | Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setMouseTracking(True)
        self.speech = QLabel(self, Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint)
        self.speech.setTextFormat(Qt.TextFormat.PlainText)
        self.speech.setWordWrap(True)
        self.speech.setMaximumWidth(320)
        self.speech.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.speech.setWindowFlag(Qt.WindowType.WindowTransparentForInput)
        self.speech.setStyleSheet("QLabel { background: #fffdf5; color: #293d33; border: 1px solid #839883;"
                                  " border-radius: 12px; padding: 10px 14px; font-size: 15px; }")
        self.speech_timer = QTimer(self, singleShot=True)
        self.speech_timer.timeout.connect(self.speech.hide)
        self.save_timer = QTimer(self)
        self.save_timer.setSingleShot(True)
        self.save_timer.timeout.connect(self.persist_geometry)
        self.frame = QTimer(self)
        self.frame.setTimerType(Qt.TimerType.PreciseTimer)
        self.frame.timeout.connect(self.tick)
        self.resize(360, 520)
        self.apply_config(config, initial=True)
        self._make_tray()
        self.telemetry = QTimer(self)
        self.telemetry.timeout.connect(self.report)
        self.telemetry.start(2000)
        # Poll independently of rendering: a click need not wait for the next game frame.
        self.pointer_timer = QTimer(self)
        self.pointer_timer.timeout.connect(self.sync_pointer)
        self.pointer_timer.start(32)
        for screen in QApplication.screens():
            screen.availableGeometryChanged.connect(self.clamp_position)
        QApplication.instance().screenAdded.connect(self.screen_added)
        QApplication.instance().screenRemoved.connect(self.clamp_position)

    def _make_tray(self) -> None:
        pixmap = QPixmap(64, 64)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor("#615479"))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(2, 2, 60, 60)
        painter.setPen(QColor("white"))
        font = painter.font()
        font.setPixelSize(36)
        painter.setFont(font)
        painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, "睦")
        painter.end()
        self.tray = QSystemTrayIcon(QIcon(pixmap), self)
        self.tray.setToolTip("小睦 Live2D · 右键角色或托盘设置")
        menu = QMenu()
        for label, callback in [("显示桌宠", self.show_pet), ("隐藏桌宠", self.hide_pet),
                                ("服装 / 动作 / 表情", self.open_controls), ("恢复默认大小和位置", self.reset),
                                ("退出桌宠（聊天继续）", self.exit_pet)]:
            action = QAction(label, menu)
            action.triggered.connect(callback)
            menu.addAction(action)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(lambda reason: self.open_controls() if reason == QSystemTrayIcon.ActivationReason.DoubleClick else None)
        self.tray.show()

    def initializeGL(self) -> None:
        try:
            live2d.glInit()
            self.render_pass = NativePass()
            self.sampler = ModelSampler(self.context())
            self.driver = (GL.glGetString(GL.GL_RENDERER) or b'').decode('ascii', 'replace')
            self.context().aboutToBeDestroyed.connect(self.release_context)
        except Exception as exc:
            self.fail(exc)

    def fail(self, exc: Exception) -> None:
        self.failed_id = self.config["model"]
        emit("error", message=f"Live2D 渲染失败：{exc}")
        print(repr(exc), file=sys.stderr, flush=True)

    def release_model(self) -> None:
        if self.model is not None:
            self.makeCurrent()
            self.reactions.unbind()
            self.model = None  # 原生对象析构必须发生在有效 OpenGL 上下文。
            self.animation = None
            self.loaded_id = ""
            self.doneCurrent()

    def release_context(self):
        self.release_model()
        if self.render_pass:
            self.makeCurrent()
            if self.sampler:
                self.sampler.close()
                self.sampler = None
            self.render_pass.close()
            self.render_pass = None
            self.doneCurrent()

    def paintGL(self) -> None:
        if not self.render_pass or self._quitting:
            return
        try:
            if self.loaded_id != self.config["model"] and self.failed_id != self.config["model"]:
                self.reactions.unbind()
                self.animation = None
                self.model = None
                item = next(item for item in self.items if item["id"] == self.config["model"])
                model = live2d.Model()
                model.LoadModelJson(str(prepare_model(item, self.data_dir)))
                self.model = model
                self.loaded_id = item["id"]
                self.animation = Animation(model, item, emit)
                self._next_mask = 0.0
                for method in ("SetAutoBlink", "SetAutoBreath"):
                    if hasattr(model, method):
                        getattr(model, method)(True)
                model.Resize(self.width(), self.height())
                self.reactions.bind(model, item, self.animation)
                emit("status", values={"ready": True, "model": self.loaded_id, "motion": "", "motionPhase": "idle", "expression": ""})
                pending, self.pending_actions = self.pending_actions, []
                for data in pending:
                    self._play(data)
            width = max(1, round(self.width() * self.devicePixelRatioF()))
            height = max(1, round(self.height() * self.devicePixelRatioF()))
            self.render_pass.begin(width, height)
            if self.model is None:
                self.render_pass.present(self.defaultFramebufferObject(), False)
                return
            point = self.mapFromGlobal(QCursor.pos())
            self.reactions.before_update(self.config["auto_react"])
            self.animation.update(point.x(), point.y(), self.width(), self.height(), self.config["follow_mouse"])
            self.reactions.after_update()
            self.sampler.draw(self.model)
            now = time.monotonic()
            sample = now >= self._next_mask
            if sample:
                self._next_mask = now + (.18 if self.animation.manual else .48)
            mask = self.render_pass.present(self.defaultFramebufferObject(), sample)
            self.frames += 1
            if mask:
                pixels, w, h = mask
                self._shape = silhouette(pixels, w, h, self.width(), self.height())
                if self._check_placement and self._shape and not self._shape.isEmpty() and self.drag_offset is None:
                    self._check_placement = False
                    self.clamp_position(check_body=True)
                self.sync_pointer()
        except Exception as exc:
            if self.failed_id != self.config["model"]:
                self.fail(exc)
            self.animation = None
            self.reactions.unbind()
            self.model = None

    def sync_pointer(self):
        if self._quitting or not self.render_pass or not self.isVisible() or self.isMinimized():
            return
        hwnd = int(self.winId())
        if hwnd != self._pointer_host:
            self._pointer_host = hwnd
            self._was_layered = self.render_pass.lib.pet_is_layered(hwnd)
            self._passthrough = None
        point = self.mapFromGlobal(QCursor.pos())
        empty = not self.rect().contains(point) or self._shape is None or not self._shape.contains(point)
        passthrough = empty and self.drag_offset is None
        if passthrough != self._passthrough:
            self.render_pass.lib.pet_pointer_passthrough(hwnd, passthrough, self._was_layered)
            self._passthrough = passthrough

    def resizeGL(self, width: int, height: int) -> None:
        self._shape = None
        self._check_placement = True
        self._next_mask = 0.0
        if self.model:
            self.model.Resize(width, height)

    def report(self) -> None:
        eyes = {}
        if self.model:
            eyes = {name: self.model.GetParamValueById(name) for name in ("ParamEyeBallX", "ParamEyeBallY")}
        stamp = time.monotonic()
        measured = (self.frames - self._sample_frames) / max(.001, stamp-self._sample_time)
        self._sample_frames, self._sample_time = self.frames, stamp
        emit("status", values={"measuredFps": round(measured, 1), "renderer": "Cubism + native GL", "gpu": self.driver, "frames": self.frames,
                               "targetFps": self.target_fps, "gameBudget": self.game_budget or self.fullscreen,
                               "renderSize": list(self.render_pass.sizes[:2]) if self.render_pass else [],
                               "ready": self.model is not None, "model": self.loaded_id, "visible": self.isVisible(), "minimized": self.isMinimized(),
                               "frameTimerActive": self.frame.isActive(), "eyes": eyes,
                               "motionPhase": self.animation.phase if self.animation else "loading",
                               "shapeBounds": list(self._shape.boundingRect().getRect()) if self._shape else None,
                               "size": [self.width(), self.height()], "position": [self.x(), self.y()],
                               **self.reactions.status()})

    def tick(self) -> None:
        if self.isVisible() and not self.isMinimized():
            self.sync_frames()
            self.update()

    def sync_frames(self) -> None:
        if not self.isVisible() or self.isMinimized() or self._quitting:
            self.frame.stop()
            return
        now = time.monotonic()
        if self.render_pass and now >= self.next_check:
            self.fullscreen = self.render_pass.lib.pet_fullscreen()
            self.next_check = now + 1
        pos = self.mapFromGlobal(QCursor.pos())
        if self.rect().contains(pos) and self.last_cursor != pos:
            self.boost_until = now + .6
        self.last_cursor = pos
        active = now < self.boost_until or (self.animation and self.animation.manual) or self.drag_offset is not None
        budget = self.game_budget or self.fullscreen
        self.target_fps = min(self.config['fps'], 45 if budget or not active else 60)
        interval = round(1000 / self.target_fps)
        if not self.frame.isActive() or self.frame.interval() != interval:
            self.frame.start(interval)

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        from PySide6.QtCore import QEvent
        if event.type() == QEvent.Type.WindowStateChange and hasattr(self, 'frame'):
            self.sync_frames()

    def apply_config(self, values: dict, initial: bool = False) -> None:
        old_model = self.config.get("model")
        self.config = normalize(values, self.config)
        if self.config["model"] != old_model:
            self.pending_actions.clear()
            self._shape = None
            self._check_placement = True
        visible = self.config["visible"]
        if bool(self.windowFlags() & Qt.WindowType.WindowStaysOnTopHint) != self.config["topmost"]:
            self.release_model()
            self._pointer_host = None
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, self.config["topmost"])
        if initial or "x" in values or "y" in values:
            area = QApplication.primaryScreen().availableGeometry()
            x, y = self.config["x"], self.config["y"]
            self.move(max(area.left(), area.right() - round(360*self.config["scale"]) - 24) if x is None else x,
                      max(area.top(), area.bottom() - round(520*self.config["scale"]) - 24) if y is None else y)
        self.clamp_position()
        if visible:
            self.showNormal()
        else:
            self.hide()
        self.sync_frames()
        if self.controls is not None:
            self.controls.sync_config()
        self.update()

    def screen_added(self, screen):
        screen.availableGeometryChanged.connect(self.clamp_position)
        self.clamp_position()

    def clamp_position(self, *_, check_body=False):
        # At rest allow any visible part of the character, even across two monitors.
        # Never pull the window back during a drag or just because the animation moves.
        from app.desktop.framing import fit_window
        screens = QApplication.screens()
        if not screens:
            return
        requested = self.config['scale']
        current = self.geometry()
        if self.drag_offset is not None:
            return
        recover = False
        if check_body and self._shape and not self._shape.isEmpty():
            body = self._shape.translated(current.topLeft())
            recover = not any(body.intersects(screen.availableGeometry()) for screen in screens)
        elif not check_body:
            self._check_placement = True
        x, y, w, h = fit_window(current.x(), current.y(), requested,
                                [screen.availableGeometry().getRect() for screen in screens], recover=recover)
        changed = (current.x(), current.y()) != (x, y)
        self.setGeometry(x, y, w, h)
        if changed:
            self.save_timer.start(250)

    def persist_geometry(self) -> None:
        self.config.update(x=self.x(), y=self.y())
        emit("settings", values=self.config)

    def change(self, **values) -> None:
        self.apply_config(values)
        self.save_timer.start(250)

    def show_pet(self) -> None:
        self.change(visible=True)

    def hide_pet(self) -> None:
        self.speech.hide()
        self.change(visible=False)

    def reset(self) -> None:
        self.change(scale=1.0, x=None, y=None)

    def open_controls(self) -> None:
        if self.controls is None:
            self.controls = Controls(self)
        self.controls.showNormal()
        self.controls.raise_()
        self.controls.activateWindow()

    def exit_pet(self) -> None:
        self._quitting = True
        self.frame.stop()
        self.telemetry.stop()
        self.save_timer.stop()
        self.persist_geometry()
        self.release_model()
        QApplication.quit()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and not self.config["locked"]:
            self.drag_offset = event.globalPosition().toPoint() - self.pos()
        elif event.button() == Qt.MouseButton.RightButton:
            self.open_controls()

    def mouseMoveEvent(self, event) -> None:
        if self.drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self.drag_offset)

    def mouseReleaseEvent(self, event) -> None:
        self.drag_offset = None
        self.clamp_position(check_body=True)
        self.save_timer.start(250)

    def wheelEvent(self, event) -> None:
        point = self.mapFromGlobal(QCursor.pos())
        if (not event.modifiers() & Qt.KeyboardModifier.ControlModifier
                or self._shape is None or not self._shape.contains(point)):
            event.ignore()
            return
        scale = max(0.35, min(2.5, self.config["scale"] * math.pow(1.08, event.angleDelta().y() / 120)))
        self.change(scale=round(scale, 3))
        event.accept()

    def closeEvent(self, event) -> None:
        if self._quitting:
            event.accept()
            return
        event.ignore()
        self.hide_pet()

    def command(self, data: dict) -> None:
        action = data.get("action")
        try:
            if action == "quit":
                self.exit_pet()
            elif action == "configure":
                self.apply_config(data["values"])
            elif action == "show":
                self.show_pet()
            elif action == "hide":
                self.hide_pet()
            elif action == "controls":
                self.open_controls()
            elif action == "reset":
                self.reset()
            elif action == "budget":
                self.game_budget = bool(data.get("game"))
                if not self.game_budget:
                    self.speech.hide()
                self.sync_frames()
            elif action == "speech":
                self.show_speech(str(data.get("text", "")), watch=data.get("watch") is True)
            elif action == "react":
                self.reactions.receive(data.get("packet", {}))
            elif action in {"motion", "expression", "stop_motion"}:
                if self.model is None or self.loaded_id != self.config["model"]:
                    self.pending_actions = [d for d in self.pending_actions if d["action"] != action]
                    self.pending_actions.append(data)
                    return
                self.makeCurrent()
                try:
                    self._play(data)
                finally:
                    self.doneCurrent()
        except Exception as exc:
            emit("error", message=str(exc))

    def show_speech(self, text: str, *, watch=False) -> None:
        if not text.strip() or not (self.game_budget or watch) or not self.isVisible():
            return
        text = text.strip()
        caption = text[:220] + ("…" if len(text) > 220 else "")
        self.speech.setText(caption)
        self.speech.adjustSize()
        screen = self.screen().availableGeometry()
        pet = self.frameGeometry()
        x = max(screen.left(), min(pet.center().x() - self.speech.width() // 2,
                                   screen.right() - self.speech.width()))
        y = max(screen.top(), min(pet.top() - self.speech.height() + 25,
                                  screen.bottom() - self.speech.height()))
        self.speech.move(x, y)
        self.speech.show()
        self.speech_timer.start(min(20000, max(4500, len(caption) * 125)))
        if os.name == "nt":
            import winsound

            with suppress(RuntimeError):
                winsound.PlaySound("SystemNotification", winsound.SND_ALIAS | winsound.SND_ASYNC)
        else:
            QApplication.beep()

    def _play(self, data: dict) -> None:
        self.reactions.manual_override()
        if data["action"] == "motion":
            self.animation.play(data["group"], int(data.get("index", 0)))
        elif data["action"] == "expression":
            if data.get("name"):
                self.model.SetExpression(data["name"])
            else:
                self.model.ResetExpression()
            emit("status", values={"expression": data.get("name", "")})
        else:
            self.animation.stop()
            emit("status", values={"motion": "", "motionPhase": "idle"})


class Controls(QWidget):
    def __init__(self, pet: Pet) -> None:
        super().__init__(pet, Qt.WindowType.Tool)
        self.pet = pet
        self.setWindowTitle("小睦桌宠 · 服装、动作与设置")
        self.resize(820, 360)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)
        for item in pet.items:
            page = QWidget()
            form = QFormLayout(page)
            form.addRow(QLabel(f"{len(item['motions'])} 个动作 · {len(item['expressions'])} 个表情"))
            motions = QComboBox()
            for entry in item["motions"]:
                motions.addItem(entry["label"], entry)
            form.addRow("全部动作", motions)
            play = QPushButton("播放所选动作")
            play.clicked.connect(lambda _checked=False, combo=motions: pet.command({"action": "motion", **combo.currentData()}))
            form.addRow(play)
            expressions = QComboBox()
            expressions.addItem("默认表情", "")
            for name in item["expressions"]:
                expressions.addItem(name, name)
            expressions.activated.connect(lambda _index, combo=expressions: pet.command({"action": "expression", "name": combo.currentData()}))
            form.addRow("全部表情", expressions)
            self.tabs.addTab(page, item["label"])
        selected = next((index for index, item in enumerate(pet.items) if item["id"] == pet.config["model"]), 0)
        self.tabs.setCurrentIndex(selected)
        self.tabs.currentChanged.connect(lambda index: pet.change(model=pet.items[index]["id"]))
        row = QHBoxLayout()
        self.checks = {}
        for title, key in [("默认置顶", "topmost"), ("鼠标眼动", "follow_mouse"), ("锁定位置", "locked"),
                           ("聊天情绪联动", "auto_react")]:
            check = QCheckBox(title)
            check.setChecked(pet.config[key])
            check.toggled.connect(lambda checked, field=key: pet.change(**{field: checked}))
            self.checks[key] = check
            row.addWidget(check)
        fps = QComboBox()
        fps.addItems(["15 FPS", "30 FPS", "60 FPS"])
        fps.setCurrentIndex([15, 30, 60].index(pet.config["fps"]))
        fps.currentIndexChanged.connect(lambda index: pet.change(fps=[15, 30, 60][index]))
        self.fps = fps
        row.addWidget(fps)
        layout.addLayout(row)
        scale = QSlider(Qt.Orientation.Horizontal)
        scale.setRange(35, 250)
        scale.setValue(round(pet.config["scale"] * 100))
        scale.setAccessibleName("桌宠大小百分比")
        scale.valueChanged.connect(lambda value: pet.change(scale=value / 100))
        layout.addWidget(QLabel("大小：35%～250%，也可以按住 Ctrl 在角色上滚动滚轮"))
        self.scale = scale
        layout.addWidget(scale)
        buttons = QHBoxLayout()
        for title, callback in [("显示", pet.show_pet), ("隐藏", pet.hide_pet), ("恢复默认", pet.reset),
                                ("停止动作", lambda: pet.command({"action": "stop_motion"}))]:
            button = QPushButton(title)
            button.clicked.connect(callback)
            buttons.addWidget(button)
        layout.addLayout(buttons)
        layout.addWidget(QLabel("左键拖动角色 · Ctrl＋滚轮缩放 · 透明区域可点击穿透 · 右键打开此面板"))

    def sync_config(self) -> None:
        pairs = [(self.tabs, lambda: self.tabs.setCurrentIndex(next(i for i, m in enumerate(self.pet.items) if m["id"] == self.pet.config["model"]))),
                 (self.fps, lambda: self.fps.setCurrentIndex([15, 30, 60].index(self.pet.config["fps"]))),
                 (self.scale, lambda: self.scale.setValue(round(self.pet.config["scale"] * 100)))]
        for widget, setter in pairs:
            widget.blockSignals(True)
            setter()
            widget.blockSignals(False)
        for key, check in self.checks.items():
            check.blockSignals(True)
            check.setChecked(self.pet.config[key])
            check.blockSignals(False)


def main() -> None:
    isolate_sdk_output()
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", type=Path, required=True)
    args = parser.parse_args()
    args.data_dir.mkdir(parents=True, exist_ok=True)
    fmt = QSurfaceFormat()
    fmt.setAlphaBufferSize(8)
    fmt.setDepthBufferSize(24)
    fmt.setVersion(2, 1)
    QSurfaceFormat.setDefaultFormat(fmt)
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    lock = QLockFile(str(args.data_dir / "desktop_pet.lock"))
    if not lock.tryLock(0):
        emit("error", message="此数据目录的桌宠已经在运行")
        return
    live2d.init()
    pet = Pet(load(args.data_dir), args.data_dir)
    listener = Input()
    listener.received.connect(pet.command)
    threading.Thread(target=listener.read, daemon=True, name="desktop-input").start()
    try:
        app.exec()
    finally:
        pet.frame.stop()
        pet.release_context()
        live2d.dispose()
        lock.unlock()


if __name__ == "__main__":
    main()
