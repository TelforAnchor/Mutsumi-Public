"""Foreground has priority. Background drafts share a snapshot and a final delivery gate."""
import sqlite3
from collections import deque
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from app.life.timeline import capture

outgoing = ContextVar("background_dispatch", default=None)


def scene_key(role):
    """Exclude timestamps and unrelated life receipts, including other jobs' heartbeats."""
    return (role.key, role.scene.get("revision"), role.scene.get("presence"),
            role.scene.get("co_location"), role.character.activity, role.character.location,
            role.availability, role.role_update, role.character.mood_baseline,
            getattr(role.character, "sub_mood", None), role.tone)


class Coordinator:
    def __init__(self, ctx):
        from app.companion.events import EventCenter
        self.events = EventCenter(self)
        self.ctx = ctx
        self.generation = 0
        self.sending = None
        self.recent = deque(maxlen=10)

    def foreground(self):
        self.generation += 1

    def state(self, ticket=None, *, control_db=None):
        ctx = self.ctx
        if ctx._stopping:
            return "服务正在停止", None
        if ctx.gateway.busy or (ctx._dialog_lock.locked() and (ticket is None or self.sending is not ticket)):
            return ("其他消息正在投递" if self.sending else "正在处理对话"), None
        channels = getattr(ctx, "channels", None)
        get_state = getattr(channels, "coordination_state", None)
        epoch = None
        if get_state:
            try:
                ready, epoch, pending = get_state(control_db)
            except sqlite3.Error:
                return "无法确认伴侣队列", None
            if not ready:
                return "等待总控交接", None
            if pending and ctx.settings.client_channel_enabled:
                return "伴侣消息正在合并或处理", None
        return "", (self.generation, epoch, ctx.settings.resource_game_mode, ctx.clock.moment().is_sleeping)

    def note(self, source, reason):
        if self.recent and (self.recent[0]["source"], self.recent[0]["reason"]) == (source, reason):
            self.recent[0]["count"] += 1
            self.recent[0]["at"] = self.ctx.clock.now().isoformat(timespec="seconds")
            return
        self.recent.appendleft(dict(at=self.ctx.clock.now().isoformat(timespec="seconds"),
                                    source=source, reason=reason, count=1))

    def blocked(self, source):
        reason, _ = self.state()
        if reason:
            self.note(source, reason)
        return reason

    def plan(self, source, stack, conversation, role):
        from app.proactive.contact import expression_stamp
        reason, version = self.state()
        draft = Draft(self, source, stack, conversation, scene_key(role), version,
                      expression_stamp(stack, conversation))
        draft.event = self.events.current()
        if draft.event and draft.event.scene is None:
            draft.event.scene = draft.scene
        if reason:
            draft.cancel(reason)
        return draft

    def status(self):
        return {"waiting": self.state()[0], "sending": self.sending.source if self.sending else "",
                "recent": list(self.recent)}


@dataclass
class Draft:
    coordinator: Coordinator
    source: str
    stack: object
    conversation: str
    scene: tuple
    version: tuple | None
    expression: tuple
    reason: str = ""
    event: object = None

    def cancel(self, reason):
        if not self.reason:
            self.reason = reason
            self.coordinator.note(self.source, reason)
            if self.event and not self.event.committed:
                self.event.result = "放弃旧草稿"
        return False

    def valid(self, *, control_db=None):
        from app.proactive.contact import expression_stamp
        if self.reason:
            return False
        if self.event and self.event.interrupted:
            self.reason = self.event.interrupted
            return False
        reason, version = self.coordinator.state(self, control_db=control_db)
        if reason:
            return self.cancel(reason)
        if version != self.version:
            return self.cancel("输入、总控或运行模式已变化")
        if expression_stamp(self.stack, self.conversation) != self.expression:
            return self.cancel("已有新消息")
        # role_snapshot() can be bound to the original decision even after a long await.
        current = capture(self.stack, self.coordinator.ctx.clock.now())
        if scene_key(current) != self.scene:
            return self.cancel("日程、场景或角色状态已变化")
        return True


@asynccontextmanager
async def dispatch(ticket):
    if ticket is None:
        yield True
        return
    if not ticket.valid():
        yield False
        return
    coordinator = ticket.coordinator
    async with coordinator.ctx._dialog_lock:
        marker = outgoing.set(ticket)
        coordinator.sending = ticket
        try:
            yield ticket.valid()
        finally:
            outgoing.reset(marker)
            coordinator.sending = None
