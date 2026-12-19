import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from app.companion import learning
from app.life.migrate import ensure_progression_schema
from app.life.threads import recent_materials
from app.life.transitions import sync


@pytest.mark.parametrize("interrupt", [False, True])
async def test_phase_reading_then_practice_then_optional_material(db, monkeypatch, interrupt):
    now = datetime(2026, 11, 20, 15, 10, tzinfo=ZoneInfo("Asia/Shanghai"))
    clock = SimpleNamespace(now=lambda: now, moment=lambda *args: SimpleNamespace(is_sleeping=False))
    phase = {
        "phase_id": "afternoon",
        "start": "15:00",
        "end": "16:00",
        "event": "练琴",
        "location": "琴房",
        "is_free": True,
        "custom_outcome": True,
        "result_text": "换弦处依然有点乱。",
    }
    plan = {"date": "2026-11-20", "template_id": "rest", "phases": [phase]}
    role = SimpleNamespace(
        key="afternoon", phase=phase, plan=plan, character=SimpleNamespace(sub_mood="好奇")
    )
    stack = SimpleNamespace(
        db=db,
        world_id="default",
        clock=clock,
        role_snapshot=lambda _: role,
        settings=SimpleNamespace(
            companion_enabled=True,
            life_schedule_enabled=True,
            schedule_reading_enabled=False,
            life_autonomous_outcomes=True,
            resource_game_mode=False,
            timezone="Asia/Shanghai",
        ),
        consolidator=SimpleNamespace(models=SimpleNamespace(is_available=lambda _: True, usage=None)),
    )
    ensure_progression_schema(db, now=now)
    decisions = iter(
        [{"query": "吉他换弦慢练"}, {"action": "把换弦的两拍单独慢练", "quote": "把两拍单独放慢"}]
    )

    async def decide(*args):
        return next(decisions)

    async def research(stack, query, url, read_at, **kwargs):
        content = {"pages": [{"urls": ["https://example.org/guitar"], "extract": "可以把两拍单独放慢练习。"}]}
        cur = db.execute(
            "INSERT INTO companion_readings(world_id,query,at,content) VALUES(?,?,?,?)",
            (stack.world_id, query, read_at.timestamp(), json.dumps(content)),
        )
        return {**content, "reading_id": cur.lastrowid}

    monkeypatch.setattr(learning, "_decide", decide)
    monkeypatch.setattr(learning, "research", research)
    stack.settings.life_autonomous_outcomes = False  # explicit template outcomes
    await learning.study(stack, now)
    assert not db.query_one("SELECT id FROM companion_readings LIMIT 1")
    stack.settings.schedule_reading_enabled = True
    await learning.study(stack, now)
    await learning.study(stack, now + timedelta(minutes=1))
    assert db.scalar("SELECT COUNT(*) FROM companion_readings") == 1
    assert db.scalar("SELECT COUNT(*) FROM life_events WHERE kind='practice_started'") == 1
    assert learning.notes(stack, "换弦")["completed_role_experiences"] == []
    assert learning.practice_in_progress(stack, role) == "把换弦的两拍单独慢练"
    assert not recent_materials(db, world_id="default", now=now)
    phase["interrupted"] = interrupt
    end = now.replace(hour=16)
    sync(stack, plan, end, resolved=True)
    sync(stack, plan, end + timedelta(minutes=1), resolved=True)
    history = learning.notes(stack, "换弦")
    assert len(history["external_readings"]) == 1
    completed = history["completed_role_experiences"]
    assert len(completed) == int(not interrupt)
    if completed:
        assert "依然有点乱" in completed[0]["note"]
        assert any(e.kind == "practice_finished" for e in recent_materials(db, world_id="default", now=end))


async def test_implicit_free_phase_can_browse_and_offer_a_reading(db, monkeypatch):
    now = datetime(2026, 12, 3, 20, 10, tzinfo=ZoneInfo("Asia/Shanghai"))
    clock = SimpleNamespace(now=lambda: now, moment=lambda *args: SimpleNamespace(is_sleeping=False))
    phase = {"phase_id": "night", "start": "18:30", "end": "23:00",
             "event": "给种植记录补上昨天漏画的一片叶子", "location": "家中"}
    plan = {"date": "2026-12-03", "template_id": "school_busy", "phases": [phase]}
    role = SimpleNamespace(key="night", phase=phase, plan=plan, character=SimpleNamespace(sub_mood="轻快"))
    stack = SimpleNamespace(db=db, world_id="default", clock=clock, role_snapshot=lambda _: role,
                            settings=SimpleNamespace(companion_enabled=True, life_schedule_enabled=True,
                                                     schedule_reading_enabled=True, companion_memory_mode="hybrid",
                                                      schedule_reading_cooldown_hours=0,
                                                     resource_game_mode=False, timezone="Asia/Shanghai"),
                            consolidator=SimpleNamespace(models=SimpleNamespace(is_available=lambda _: True, usage=None)))
    ensure_progression_schema(db, now=now)
    searches = []

    async def decide(*args):
        return {"query": "植物叶脉的形状"}

    async def research(*args, **kwargs):
        query = args[1]
        searches.append(query)
        result = {"pages": [{"urls": ["https://example.org/leaves"], "extract": "叶脉的分布形状"}]}
        row = db.execute("INSERT INTO companion_readings(world_id,query,at,content) VALUES(?,?,?,?)",
                         (stack.world_id, query, now.timestamp(), json.dumps(result, ensure_ascii=False)))
        return {**result, "reading_id": row.lastrowid}

    monkeypatch.setattr(learning, "_decide", decide)
    monkeypatch.setattr(learning, "research", research)
    await learning.study(stack, now)
    assert searches == ["植物叶脉的形状"]
    events = recent_materials(db, world_id="default", now=now)
    assert [(event.kind, event.details["reading_id"]) for event in events] == [("reading_found", 1)]
    phase["phase_id"] = "later"
    role.key = "later"
    await learning.study(stack, now)
    assert searches == ["植物叶脉的形状"]


@pytest.mark.parametrize("case", ["full", "glance", "no_quote", "interrupted", "too_late"])
async def test_autonomy_practice(db, monkeypatch, case):
    now = datetime(2026, 11, 20, 15, 10, tzinfo=ZoneInfo("Asia/Shanghai"))
    clock = SimpleNamespace(now=lambda: now, moment=lambda *args: SimpleNamespace(is_sleeping=False))
    phase = {
        "phase_id": "afternoon",
        "start": "15:00",
        "end": "16:00",
        "event": "练琴",
        "location": "琴房",
        "is_free": True,
        "custom_outcome": True,
        "result_text": "换弦处依然有点乱。",
    }
    plan = {"date": "2026-11-20", "template_id": "rest", "phases": [phase]}
    role = SimpleNamespace(
        key="afternoon", phase=phase, plan=plan, character=SimpleNamespace(sub_mood="好奇", activity="练琴", location="琴房")
    )
    stack = SimpleNamespace(
        db=db,
        world_id="default",
        clock=clock,
        role_snapshot=lambda _: role,
        settings=SimpleNamespace(
            companion_enabled=True,
            life_schedule_enabled=True,
            schedule_reading_enabled=False,
            life_autonomous_outcomes=True,
            resource_game_mode=False,
            timezone="Asia/Shanghai",
        ),
        consolidator=SimpleNamespace(models=SimpleNamespace(is_available=lambda _: True, usage=None)),
    )
    ensure_progression_schema(db, now=now)
    decisions = iter(
        [{"action": "把换弦的两拍单独慢练", "quote": "把两拍单独放慢"}]
    )

    async def decide(*args):
        return {} if case == "no_quote" else next(decisions)

    async def research(stack, query, url, read_at, **kwargs):
        content = {"pages": [{"urls": ["https://example.org/guitar"], "extract": "可以把两拍单独放慢练习。"}]}
        cur = db.execute(
            "INSERT INTO companion_readings(world_id,query,at,content) VALUES(?,?,?,?)",
            (stack.world_id, query, read_at.timestamp(), json.dumps(content)),
        )
        return {**content, "reading_id": cur.lastrowid}

    monkeypatch.setattr(learning, "_decide", decide)
    monkeypatch.setattr(learning, "research", research)
    stack.settings.schedule_reading_enabled = True
    stack.settings.companion_memory_mode = "hybrid"
    if case == "too_late":
        now = now.replace(minute=58)
    result = await learning.autonomous_read(stack, role, "吉他换弦慢练", glance=case == "glance")
    assert result["ok"]
    assert db.scalar("SELECT COUNT(*) FROM life_events WHERE kind='reading_found'") == 1
    started = case in {"full", "interrupted"}
    assert bool(learning.practice_in_progress(stack, role)) == started
    assert not learning.notes(stack, "换弦")["completed_role_experiences"]
    phase["interrupted"] = case == "interrupted"
    for _ in range(2):
        sync(stack, plan, now.replace(hour=16), resolved=True)
    async def reflect(models, instruction, facts, **kwargs):
        assert facts["minutes"] == 50 and facts["location"] == "琴房"
        return {"state": "unchanged", "experience": "放慢后能接上，原速还不行。", "next": "分开练"}
    monkeypatch.setattr("app.life.director.ask", reflect)
    for _ in range(2):
        await learning.reflect_practice(stack, now.replace(hour=16))
    completed = learning.notes(stack, "换弦")["completed_role_experiences"]
    assert len(completed) == int(case == "full")
    if completed:
        assert "放慢后能接上" in completed[0]["note"]
