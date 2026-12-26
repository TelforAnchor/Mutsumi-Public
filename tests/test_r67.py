from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_phase3_director_autonomy import DAY, response, rig  # noqa: F401

from app.companion import album, continuity, learning, reading_records
from app.life import interests

# ruff: noqa: F811

QUOTE = "在八分休止符前标注换气的位置"


async def source(ctx, now, topic="谱面换气记号的位置", origin="autonomous", **kw):
    ctx.settings.event_autonomy_enabled = ctx.settings.schedule_reading_enabled = True
    return await reading_records.save_reading(ctx.memory, dict(
        query=topic, pages=[dict(url="https://example.org/music", extract=QUOTE + "。")], **kw),
        now, origin=origin, summarize=False)


async def test_short_lived_attention_preserves_sources(rig):
    s = rig.memory
    await source(rig, DAY - timedelta(days=8), "纸飞机折叠")
    await source(rig, DAY - timedelta(days=6), "换气记号前后")
    result = await source(rig, DAY, question="休止时间怎样影响断句")
    await source(rig, DAY, "不应出现", origin="user_request")
    rows = continuity.sparks(s, DAY)
    assert len(rows) == 1 and rows[0]["visits"] == 2 and rows[0]["id"] == result["reading_id"]
    assert not interests.snapshot(s)
    assert continuity.sparks(s, DAY + timedelta(days=10))[0]["question"]
    assert not continuity.sparks(s, DAY + timedelta(days=14))
    assert s.db.scalar("SELECT count(*) FROM companion_readings") == 4
    rig.settings.autonomy_curiosity_traces = False
    assert not continuity.sparks(s, DAY)


async def test_chat_curiosity_private_and_later_interest(rig):
    s = rig.memory
    rig.settings.event_autonomy_enabled = rig.settings.schedule_reading_enabled = True
    r = await reading_records.save_reading(s, dict(origin="chat_curiosity", query="谱面换气记号的位置",
        pages=[dict(url="https://example.org/music", extract=QUOTE)], question="气息怎么留"), DAY, summarize=False)
    rig.moments._ensure_schema()
    assert not rig.moments._recent_reading(DAY)
    assert not continuity.prompt_sparks(s, DAY, planning=True)
    choices = continuity.prompt_sparks(s, DAY)
    goal = dict(op="start", title="比较乐谱中的呼吸停顿", reading_id=r["reading_id"],
                why="想听不同的断句", next="听同一小节的两种录音")
    assert not continuity.start_from_trace(s, DAY, goal, [])
    assert not continuity.start_from_trace(s, DAY, dict(goal, why=""), choices)
    assert continuity.start_from_trace(s, DAY, goal, choices)
    assert not continuity.start_from_trace(s, DAY, goal, choices)
    assert len(interests.snapshot(s)) == 1
    assert not s.db.scalar("SELECT count(*) FROM life_events WHERE kind='practice_finished'")


@pytest.mark.parametrize("supported", [True, False])
async def test_glance_short_note(rig, supported):
    r = await source(rig, DAY)
    rig.models.chat.return_value = response(quote=QUOTE if supported else "杜撰的句子", mutsumi_note="标在前面",
                                            mutsumi_feeling="想听一听", question="停多长合适")
    await reading_records.add_note(rig.memory, r, glance=True)
    [trace] = continuity.sparks(rig.memory, DAY)
    assert bool(trace["note"]) is supported
    assert bool(trace["question"]) is supported
    assert trace["excerpt"] == QUOTE + "。"


async def test_read_again_needs_specific_question(rig, monkeypatch):
    await source(rig, DAY)
    request = AsyncMock(return_value={})
    monkeypatch.setattr(learning, "research", request)
    s = rig.memory
    for q in ("音乐", "谱面换气记号的位置？"):
        assert not (await learning.autonomous_read(s, s.role_snapshot(DAY), q, glance=True))["ok"]
    request.assert_not_called()
    await learning.autonomous_read(s, s.role_snapshot(DAY), "谱面换气记号与弦乐分弓有何区别", glance=True)
    request.assert_awaited_once()


async def test_private_photo_respects_budget_and_frame(rig):
    rig.settings.moments_auto_image = False
    rig.settings.autonomy_album_enabled = True
    camera = SimpleNamespace(usage_today=lambda: dict(canAutoGenerate=True),
                             generate=AsyncMock(return_value={"ok": True, "picture_key": "f"*64}))
    rig.image_gen = camera
    args = (rig, rig.memory.role_snapshot(DAY), dict(location="家中", at=DAY.isoformat(), note="窗前"),
            "玻璃上的树影", "reflection", None)
    assert await album.private_picture(*args) == "f"*64
    assert camera.generate.await_args.kwargs["source"] == "private_album"
    assert "反光" in camera.generate.await_args.args[0]
    camera.usage_today = lambda: dict(canAutoGenerate=False)
    assert not await album.private_picture(*args)
    camera.generate.assert_awaited_once()
