"""Arbitrate live decisions. Domain queues remain authoritative across restarts."""
import asyncio
from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from itertools import count

PRIORITY = {"对话": 100, "醒后留言": 95, "上线问候": 95, "准时提醒": 90, "到期提醒": 85,
            "指定联系": 80, "睡前晚安": 75, "定时会话": 70, "游戏陪伴": 50, "实时陪伴": 50,
            "自主活动": 30, "主动联系": 30, "实践回顾": 20}
_current = ContextVar("companion_event", default=None)


@dataclass
class Event:
    number: int
    kind: str
    priority: int
    key: tuple
    task: object
    parent: int = 0
    resumed: int = 0
    interrupted: str = ""
    result: str = ""
    committed: bool = False
    scene: tuple | None = None


class EventCenter:
    def __init__(self, coordinator):
        self.owner = coordinator
        self.sequence = count(1)
        self.active = {}
        self.history = deque(maxlen=32)
        self.deferred = {}
        self.scene = None

    def observe(self, snapshot):
        """Publish effective life changes without storing scene text in the dashboard history."""
        from app.companion.coordination import scene_key
        state = scene_key(snapshot)
        previous, self.scene = self.scene, state
        if previous is None or state == previous:
            return
        kind = "时段切换" if previous[0] != state[0] else "现场变化"
        cause = Event(next(self.sequence), kind, 0, (), None)
        self.record(cause, "已更新")
        for event in self.active.values():
            if event.scene is not None and event.scene != state:
                self.interrupt(event, cause)

    def current(self):
        event = _current.get()
        if event and event.task is asyncio.current_task() and self.active.get(event.number) is event:
            return event

    def record(self, event, status, by=0):
        self.history.appendleft(dict(id=event.number, source=event.kind, status=status, by=by,
            parent=event.parent, resumed=event.resumed, priority=event.priority,
            at=self.owner.ctx.clock.now().isoformat(timespec="seconds")))

    def interrupt(self, event, cause):
        if event.committed or event.interrupted:
            return
        event.interrupted = ("优先处理" + cause.kind) if cause.priority else cause.kind
        self.owner.note(event.kind, event.interrupted)
        self.record(event, "暂缓", cause.number)
        if event.kind not in ("对话", "上线问候"):
            self.deferred[event.key] = event.number
            if len(self.deferred)>64:
                self.deferred.pop(next(iter(self.deferred)))

    @contextmanager
    def open(self, kind, identity=""):
        parent = self.current()
        key = (kind, identity)
        event = Event(next(self.sequence), kind, max(PRIORITY[kind], parent.priority if parent else 0),
                      key, asyncio.current_task(), parent.number if parent else 0)
        others = [x for x in self.active.values() if x.task is not event.task and not x.interrupted]
        leader = max(others, key=lambda x:x.priority, default=None)
        if parent and parent.interrupted:
            event.interrupted = parent.interrupted
        elif leader and leader.priority >= event.priority and kind != "对话":
            self.interrupt(event, leader)
        else:
            for previous in others:
                if previous.priority < event.priority:
                    self.interrupt(previous, event)
            event.resumed = self.deferred.pop(key, 0)
            self.record(event, "重新判断" if event.resumed else "开始")
        self.active[event.number] = event
        token = _current.set(event)
        try:
            yield event
        except asyncio.CancelledError:
            event.result = "已中止"
            raise
        except Exception:
            event.result = "执行异常"
            raise
        finally:
            _current.reset(token)
            self.active.pop(event.number, None)
            if not event.interrupted or event.committed:
                self.record(event, event.result or "已结束")

    def checkpoint(self, outcome):
        event = self.current()
        if event:
            event.result = outcome
            if outcome in {"已投递", "部分送达", "待核对"}:
                for item in self.active.values():
                    if item.task is event.task:
                        item.committed = True

    def status(self):
        return {"active":[{"source": e.kind, "priority": e.priority, "id": e.number}
                          for e in self.active.values() if not e.interrupted],
                "history":list(self.history), "priority":PRIORITY}
