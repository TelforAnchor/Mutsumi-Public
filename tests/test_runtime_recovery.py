"""恢复、分区维护与停机顺序的接缝验证，全部使用临时库。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app.config import Settings
from app.core.scheduler import JobSpec, Scheduler
from app.services import build


def context(tmp_path):
    return build(Settings(_env_file=None, data_dir=tmp_path, log_level="WARNING"))


async def test_production_build_wires_chat_and_proactive_to_same_desktop_bridge(tmp_path):
    ctx = context(tmp_path)
    try:
        assert ctx.desktop_bridge.pet is ctx.desktop
        assert ctx.pipeline.on_reply.__self__ is ctx.desktop_bridge
        assert ctx.proactive.on_reply.__self__ is ctx.desktop_bridge
    finally:
        await ctx.stop()


async def test_stopping_keeps_dependencies_until_conversation_drained(tmp_path, monkeypatch):
    ctx = context(tmp_path)
    order = []

    def quiesce():
        assert ctx._stopping
        order.append("quiesce")

    def step(name):
        async def run(*_args, **_kwargs):
            order.append(name)
        return run

    monkeypatch.setattr(ctx.gateway, "quiesce", quiesce)
    monkeypatch.setattr(ctx.gateway, "drain", step("gateway"))
    monkeypatch.setattr(ctx.pipeline, "drain", step("pipeline"))
    monkeypatch.setattr(ctx.memory, "drain", step("memory"))
    monkeypatch.setattr(ctx.client, "drain_events", step("events"))
    monkeypatch.setattr(ctx.client, "stop", step("onebot"))
    monkeypatch.setattr(ctx.tts, "shutdown", step("tts"))
    monkeypatch.setattr(ctx.asr, "shutdown", step("asr"))
    monkeypatch.setattr(ctx.audio_tags, "shutdown", step("tags"))
    monkeypatch.setattr(ctx.llm_client, "close", step("llm"))

    async def close():
        order.append("close-db")
        ctx.memory.db.close()

    monkeypatch.setattr(ctx.memory, "stop", close)
    await ctx.stop()
    await ctx.stop()
    assert order.index("quiesce") < order.index("gateway") < order.index("tts")
    assert order.index("pipeline") < order.index("asr")
    assert order.index("events") < order.index("onebot") < order.index("close-db")
    assert order.count("close-db") == 1


async def test_memory_stop_waits_for_other_world_consolidation(tmp_path):
    ctx = context(tmp_path)
    other = ctx.memory.for_world("other")

    async def writer():
        await asyncio.sleep(0.01)
        other.db.set_meta("writer_finished", "yes")

    other._consolidate_task = asyncio.create_task(writer())
    await ctx.memory.drain(timeout=1)
    assert ctx.memory.db.get_meta("writer_finished") == "yes"
    await ctx.memory.stop()
    await ctx.llm_client.close()


async def test_backup_failure_prevents_any_maintenance(tmp_path, monkeypatch):
    ctx = context(tmp_path)
    called = []

    def fail(**_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(ctx.memory.backup, "backup", fail)
    monkeypatch.setattr(ctx.memory.maintenance, "run_daily", lambda: called.append("prune"))
    with pytest.raises(OSError, match="disk full"):
        await ctx.memory._job_maintenance()
    assert called == []
    assert "disk full" in ctx.memory.db.get_meta("job:backup:error")
    assert ctx.memory.db.get_meta("job:maintenance:default:success") is None
    await ctx.memory.stop()
    await ctx.llm_client.close()


async def test_daily_maintenance_only_visits_bound_owner(tmp_path, monkeypatch):
    ctx = build(Settings(_env_file=None, data_dir=tmp_path, log_level="WARNING", allowed_users=[17]))
    legacy = ctx.contacts.add(kind="private", peer_id=123)
    calls = []

    def maintain():
        calls.append(ctx.memory.world_id)
        return SimpleNamespace(summary_line=lambda: "ok")

    monkeypatch.setattr(ctx.memory.maintenance, "run_daily", maintain)
    try:
        await ctx.memory._job_maintenance()
        await ctx.memory._job_maintenance()
        assert calls == [ctx.access.owner().world_id]
        assert ctx.memory.db.get_meta(f"job:maintenance:{ctx.memory.world_id}:success")
        assert ctx.memory.db.get_meta(f"job:maintenance:{legacy.world_id}:success") is None
    finally:
        await ctx.memory.stop()
        await ctx.llm_client.close()


async def test_scheduler_cannot_restart_work_after_stop():
    scheduler = Scheduler()

    async def work():
        return "ok"

    scheduler.add(JobSpec("work", "work", work, interval_seconds=3600))
    await scheduler.start()
    await scheduler.stop()
    with pytest.raises(RuntimeError, match="停机"):
        await scheduler.trigger("work")


async def test_proactive_check_does_not_run_expensive_sensors(tmp_path, monkeypatch):
    ctx = context(tmp_path)

    async def forbidden():
        raise AssertionError("proactive must use cached observations")

    monkeypatch.setattr(ctx.screen, "observe", forbidden)
    monkeypatch.setattr(ctx.media, "observe", forbidden)
    assert await ctx._run_proactive(scheduled=False) == "没有允许主动打扰的对象"
    await ctx.memory.stop()
    await ctx.llm_client.close()


def test_screen_watch_switch_is_persistable(tmp_path):
    from app.config import CONFIG_SECTIONS
    ctx = context(tmp_path)
    keys = [field.key for section in CONFIG_SECTIONS for field in section.fields]
    assert "screen_watch_enabled" in keys and "screen_watch_interval_minutes" not in keys
    applied, rejected = ctx.settings.apply_config({"screen_watch_enabled": True})
    assert applied == ["screen_watch_enabled"] and not rejected
    ctx.config_store.save({"screen_watch_enabled": True})
    assert ctx.config_store.load()["screen_watch_enabled"] is True
    ctx.memory.db.close()
