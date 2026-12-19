"""定时任务调度器。

这个模块出过一次**静默失效**，代价很大：主动消息整个上午四小时一次都没触发，
而定时任务列表里 `proactive` 任务赫然在列、没有任何报错。

原因：`Scheduler.add()` 在调度器启动之后调用。`start()` 只给**已登记**的规格
创建循环 task，后登记的规格只进了规格表 —— `status()` 读规格表，所以看起来一切正常，
但那条任务永远不会有循环。所以这里的用例大多是围绕「任务到底有没有在跑」。
"""

from __future__ import annotations

import asyncio
from datetime import time

import pytest

from app.core.scheduler import JobSpec, Scheduler


def _spec(name: str = "job", *, interval: float = 3600.0, delay: float = 0.0) -> JobSpec:
    async def run() -> str:
        return "ok"

    return JobSpec(
        name=name,
        title=name,
        run=run,
        interval_seconds=interval,
        initial_delay=delay,
    )


class TestRegistrationOrder:
    def test_add_after_start_raises(self) -> None:
        """启动后再登记必须**报错**，不能安静地什么都不做。

        这是那个 bug 的护栏：当时 `proactive` 就是在 `memory.start()` 之后
        `add` 进去的，没有报错、没有警告，任务就是不跑。
        """
        scheduler = Scheduler()
        scheduler.add(_spec("early"))

        started = scheduler.start()

        async def scenario() -> None:
            await started
            with pytest.raises(RuntimeError, match="不能再登记任务"):
                scheduler.add(_spec("late"))

        asyncio.run(scenario())

    def test_specs_registered_before_start_all_get_a_loop(self) -> None:
        """登记过的每个任务都必须真的跑起来（`scheduled` 为真）。"""
        scheduler = Scheduler()
        scheduler.add(_spec("a", delay=0.0))
        scheduler.add(_spec("b", delay=0.0))

        async def scenario() -> None:
            await scheduler.start()
            try:
                # 创建 task 是同步发生的，不必等 initial_delay 走完
                rows = scheduler.status()
                assert {row["name"] for row in rows} == {"a", "b"}
                assert all(row["scheduled"] for row in rows), rows
            finally:
                await scheduler.stop()

        asyncio.run(scenario())

    def test_not_started_means_no_loop(self) -> None:
        """没启动时：规格在、循环不在 —— 这就是当时"看起来完全正常"的假象。

        `status()` 的 `scheduled` 字段就是为了把这种状态显式暴露出来。
        """
        scheduler = Scheduler()
        scheduler.add(_spec("never-started"))
        rows = scheduler.status()
        assert [row["name"] for row in rows] == ["never-started"]
        assert rows[0]["scheduled"] is False


class TestJobExecution:
    def test_interval_job_runs_and_records_result(self) -> None:
        calls: list[int] = []

        async def run() -> str:
            calls.append(1)
            return "done"

        scheduler = Scheduler()
        scheduler.add(
            JobSpec(name="tick", title="tick", run=run, interval_seconds=1.0, initial_delay=0.0)
        )

        async def scenario() -> None:
            await scheduler.start()
            try:
                await asyncio.sleep(0.05)
                # 手动触发一次，验证执行与记账
                state = await scheduler.trigger("tick")
                assert state.last_result == "done"
                assert state.runs >= 1
                assert state.last_error == ""
            finally:
                await scheduler.stop()

        asyncio.run(scenario())
        assert calls

    def test_failure_is_contained(self) -> None:
        """一次失败绝不能把整条调度链断掉。"""

        async def boom() -> str:
            raise RuntimeError("上游挂了")

        scheduler = Scheduler()
        scheduler.add(
            JobSpec(name="bad", title="bad", run=boom, interval_seconds=3600.0, initial_delay=0.0)
        )

        async def scenario() -> None:
            await scheduler.start()
            try:
                state = await scheduler.trigger("bad")
                assert state.failures == 1
                assert "上游挂了" in state.last_error
                assert state._task is not None  # noqa: SLF001 - 循环还在
            finally:
                await scheduler.stop()

        asyncio.run(scenario())

    def test_daily_job_schedules_into_the_future(self) -> None:
        scheduler = Scheduler()
        scheduler.add(
            JobSpec(
                name="daily",
                title="daily",
                run=_spec().run,
                daily_at=time(3, 0),
                initial_delay=0.0,
            )
        )
        spec = scheduler._specs["daily"]  # noqa: SLF001
        assert scheduler._seconds_until_next(spec) > 0  # noqa: SLF001
