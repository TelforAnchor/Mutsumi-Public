"""轻量定时任务。

刻意不用 APScheduler：这个项目只需要「每隔 N 秒/每天某时刻跑一次」，
一个 asyncio 循环就够了，还少一个依赖、少一层调试难度。
每个任务独立成 task，互不阻塞，异常被吞掉并记录下来（定时任务绝不能
因为一次失败就把整条调度链断掉）。
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from datetime import time as dt_time
from typing import Any

from app.core.logging import get_logger, perspective

log = get_logger("scheduler")

JobFunc = Callable[[], Awaitable[Any]]


@dataclass
class JobSpec:
    name: str
    title: str
    run: JobFunc
    interval_seconds: float = 0.0
    daily_at: dt_time | None = None
    run_on_start: bool = False
    initial_delay: float = 10.0
    fixed_rate: bool = False

    def next_delay(self, interval: float, elapsed: float) -> float:
        if not self.fixed_rate or self.daily_at is not None:
            return interval
        # Skip missed ticks, including during system suspend. Never queue catch-up jobs.
        return interval - max(0.0, elapsed) % interval


@dataclass
class JobState:
    name: str
    title: str
    runs: int = 0
    failures: int = 0
    last_started: str = ""
    last_finished: str = ""
    last_error: str = ""
    last_result: str = ""
    next_run: str = ""
    running: bool = False
    _task: asyncio.Task[None] | None = field(default=None, repr=False)


class Scheduler:
    def __init__(self, *, timezone_now: Callable[[], datetime] | None = None) -> None:
        self._jobs: dict[str, JobState] = {}
        self._specs: dict[str, JobSpec] = {}
        self._stopped = True
        self._closing = False
        self._executions: set[asyncio.Task[Any]] = set()
        self._now = timezone_now or datetime.now

    # ------------------------------------------------------------------ 注册
    def add(self, spec: JobSpec) -> None:
        """登记一个任务。**必须在 `start()` 之前调用。**

        为什么要在启动后直接报错：`start()` 给每个已登记的规格创建循环 task，
        之后再 `add` 只会多一份规格、**不会有任何循环**——任务出现在后台列表里
        （因为 `status()` 读的是规格表），看起来一切正常，却永远不会跑。

        这个坑真踩过：`proactive` 与 `life_advance` 是在 `memory.start()` 之后登记的，
        于是主动消息整个上午四小时一次都没触发、生活状态也从不自动推进，
        而定时任务列表里两个任务都赫然在列、没有任何报错。静默失效最难查，
        所以宁可在这里抛出来。
        """
        if not self._stopped:
            raise RuntimeError(
                f"调度器已启动，不能再登记任务「{spec.name}」："
                "后登记的任务不会有循环，只会安静地永远不跑。请在 start() 之前登记。"
            )
        if spec.name in self._specs:
            raise ValueError(f"任务重名: {spec.name}")
        self._specs[spec.name] = spec
        self._jobs[spec.name] = JobState(name=spec.name, title=spec.title)

    def names(self) -> list[str]:
        """已登记的规格名（不依赖调度器是否已启动）。"""
        return list(self._specs)

    def update_interval(self, name: str, seconds: float) -> bool:
        """热更新一个间隔型任务的周期。返回是否真的改到了。

        **下一轮生效**：循环此刻正睡在旧周期上，叫醒它没有意义（会让任务立即跑一次，
        那不是用户想要的）。等这一次睡醒，`_seconds_until_next` 就会用新值。
        每日固定时刻的任务（`daily_at`）不走这条路。
        """
        spec = self._specs.get(name)
        if spec is None or spec.daily_at is not None:
            return False
        new_value = max(1.0, float(seconds))
        if new_value == spec.interval_seconds:
            return True
        spec.interval_seconds = new_value
        log.info("定时任务 %s 的周期改为 %ss（下一轮生效）", name, int(new_value))
        return True

    # ------------------------------------------------------------- 生命周期
    async def start(self) -> None:
        if not self._stopped:
            return
        self._stopped = False
        self._closing = False
        for name, spec in self._specs.items():
            state = self._jobs[name]
            state._task = asyncio.create_task(self._loop(spec, state), name=f"job-{name}")  # noqa: SLF001
        log.info("定时任务已启动: %s", "、".join(self._specs) or "（无）")

    async def stop(self) -> None:
        self._stopped = True
        self._closing = True
        for state in self._jobs.values():
            if state._task is not None:  # noqa: SLF001
                state._task.cancel()  # noqa: SLF001
        for state in self._jobs.values():
            if state._task is not None:  # noqa: SLF001
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await state._task  # noqa: SLF001
                state._task = None  # noqa: SLF001
        executions = self._executions - {asyncio.current_task()}
        if executions:
            _, pending = await asyncio.wait(executions, timeout=10)
            for task in pending:
                task.cancel()
            await asyncio.gather(*executions, return_exceptions=True)

    # ------------------------------------------------------------------ 循环
    async def _loop(self, spec: JobSpec, state: JobState) -> None:
        if spec.initial_delay > 0:
            await asyncio.sleep(spec.initial_delay)

        started = None
        if spec.run_on_start:
            started = time.monotonic()
            await self._execute(spec, state)

        while not self._stopped:
            delay = self._seconds_until_next(spec)
            if started is not None:
                delay = spec.next_delay(delay, time.monotonic() - started)
            state.next_run = (self._now() + timedelta(seconds=delay)).isoformat(timespec="seconds")
            try:
                await asyncio.sleep(delay)
            except asyncio.CancelledError:
                raise
            if self._stopped:
                return
            started = time.monotonic()
            await self._execute(spec, state)

    def _seconds_until_next(self, spec: JobSpec) -> float:
        if spec.daily_at is None:
            return max(1.0, spec.interval_seconds)
        now = self._now()
        target = now.replace(
            hour=spec.daily_at.hour,
            minute=spec.daily_at.minute,
            second=spec.daily_at.second,
            microsecond=0,
        )
        if target <= now:
            target += timedelta(days=1)
        return max(1.0, (target - now).total_seconds())

    async def _execute(self, spec: JobSpec, state: JobState) -> None:
        if state.running:
            log.debug("任务 %s 上一轮还没结束，跳过本轮", spec.name)
            return
        authority=getattr(self,"authority",None)
        if authority is not None and not authority.acquire():
            return
        task = asyncio.current_task()
        if task is not None:
            self._executions.add(task)
        state.running = True
        state.runs += 1
        state.last_started = self._now().isoformat(timespec="seconds")
        started = time.perf_counter()
        try:
            result = await spec.run()
            state.last_result = _short(result)
            state.last_error = ""
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            state.failures += 1
            state.last_error = f"{type(exc).__name__}: {exc}"
            log.exception("定时任务 %s 失败", spec.name)
            perspective().record("定时任务失败", body=f"任务: {spec.title}", 错误=state.last_error)
        finally:
            if authority is not None:
                authority.release()
            if task is not None:
                self._executions.discard(task)
            state.running = False
            state.last_finished = self._now().isoformat(timespec="seconds")
            log.debug("任务 %s 用时 %.0fms", spec.name, (time.perf_counter() - started) * 1000)

    # ------------------------------------------------------------- 手动触发
    async def trigger(self, name: str) -> JobState:
        if self._closing:
            raise RuntimeError("调度器正在停机，不能再触发任务")
        spec = self._specs.get(name)
        state = self._jobs.get(name)
        if spec is None or state is None:
            raise KeyError(f"未知任务: {name}")
        await self._execute(spec, state)
        return state

    # ------------------------------------------------------------------ 状态
    def status(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for name, state in self._jobs.items():
            spec = self._specs[name]
            task = state._task  # noqa: SLF001 - 同一类里的内部字段
            # 「有没有真的在跑循环」。`running` 只表示"此刻正在执行"，
            # 而一个只登记了规格、没有循环的任务两者都是安静的 False ——
            # 那正是主动消息静默停摆四小时时的样子。分开报出来。
            scheduled = task is not None and not task.done()
            out.append(
                {
                    "name": name,
                    "title": state.title,
                    "runs": state.runs,
                    "failures": state.failures,
                    "running": state.running,
                    "scheduled": scheduled,
                    "lastStarted": state.last_started,
                    "lastFinished": state.last_finished,
                    "lastError": state.last_error,
                    "lastResult": state.last_result,
                    "nextRun": state.next_run,
                    "schedule": (
                        f"每天 {spec.daily_at.strftime('%H:%M')}"
                        if spec.daily_at
                        else f"每 {int(spec.interval_seconds)} 秒"
                    ),
                }
            )
        return out


def _short(value: Any, limit: int = 200) -> str:
    if value is None:
        return ""
    text = str(value).replace("\n", " ")
    return text[:limit]
