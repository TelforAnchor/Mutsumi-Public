"""新版联系主链的行为验收；完全使用临时库、模拟模型与模拟发送。"""
import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from app.companion.runtime import execute
from app.config import Settings
from app.core.clock import Clock
from app.core.ratelimit import Cooldown
from app.life.templates import context_line, get_plan, save_template
from app.life.transitions import sync
from app.llm.client import ChatResult
from app.memory.stack import build
from app.proactive.contact import answered, decision_data, initialize, snapshot
from app.proactive.planner import ProactivePlanner

NOW = datetime(2026, 11, 8, 14, tzinfo=ZoneInfo("Asia/Shanghai"))


class Models:
    supports_tool_calls = False

    def __init__(self, settings):
        self.settings = settings
        self.calls = []
        self.script = []
        self.on_call = None

    def is_available(self, name):
        return name != "embedding"

    async def chat(self, name, messages, **kwargs):
        self.calls.append(messages)
        if self.on_call:
            self.on_call()
        value = self.script.pop(0)
        if isinstance(value, Exception):
            raise value
        return ChatResult(text=value)


class Sender:
    def __init__(self):
        self.sent = []
        self.delivery_status = "confirmed"

    async def send_text(self, recipient, text, **kwargs):
        self.sent.append(text)
        return self.delivery_status == "confirmed"


@pytest.fixture
def rig(tmp_path):
    settings = Settings(_env_file=None, data_dir=tmp_path, companion_enabled=True,
                         proactive_enabled=True, proactive_cooldown_min=5)
    clock = Clock(settings.timezone, settings.sleep_start, settings.sleep_end)
    clock.now = lambda: NOW
    models = Models(settings)
    stack = build(settings=settings, clock=clock, models=models)
    sender = Sender()
    planner = ProactivePlanner(settings=settings, clock=clock, memory=stack, sender=sender,
                               cooldown=Cooldown(), persona=SimpleNamespace(load=lambda: SimpleNamespace(text="完整若叶睦角色人设")))
    yield stack, models, planner, sender
    stack.db.close()


def decision(send=True, text="……琴谱，整理好了。", **kwargs):
    return json.dumps({"text": text, "emotion": "calm", "contact": {
        "send": send, "next_at": (NOW + timedelta(hours=2)).isoformat(),
        "reason": "练琴后再想起他", **kwargs}}, ensure_ascii=False)


async def test_wait_is_durable_and_local_poll_does_not_call_model_again(rig):
    stack, models, planner, sender = rig
    models.script = [decision(False, "")]
    result = await planner.run_once(conversation_id="private:1", last_user_at=None, send=True)
    assert not result.sent and not sender.sent
    row = snapshot(stack, "private:1")
    assert row["next_at"] == (NOW + timedelta(hours=2)).timestamp()
    assert row["lease"] == ""
    await planner.run_once(conversation_id="private:1", last_user_at=None, send=True)
    assert len(models.calls) == 1
    assert "所有" not in "".join(sender.sent)


async def test_persona_fields_can_be_preserved_while_internal_decision_is_repaired(rig):
    stack, models, planner, sender = rig
    models.script = ['{"text":"……琴谱，整理好了。","emotion":"calm"}', decision()]
    result = await planner.run_once(conversation_id="private:1", last_user_at=None, send=True)
    assert result.sent and sender.sent == ["……琴谱，整理好了。"]
    assert len(models.calls) == 2
    assert "完整若叶睦角色人设" in models.calls[1][0]["content"]
    assert snapshot(stack, "private:1")["next_at"] > NOW.timestamp()


async def test_material_alone_never_forces_send_or_consumption(rig):
    stack, models, planner, sender = rig
    stack.db.execute("INSERT INTO life_events(at,kind,note,shareable,created_at) VALUES(?, 'advance','黄瓜新叶展开',1,?)", (NOW.isoformat(), NOW.isoformat()))
    models.script = [decision(False, "")]
    await planner.run_once(conversation_id="private:1", last_user_at=None, send=True)
    assert "黄瓜新叶展开" in models.calls[0][0]["content"]
    assert stack.db.scalar("SELECT shared FROM life_events") == 0
    assert not sender.sent


async def test_character_decides_content_and_only_used_material_is_consumed(rig):
    stack, models, planner, sender = rig
    for note in ("琴谱整理好了", "开始照料黄瓜"):
        stack.db.execute("INSERT INTO life_events(at,kind,note,shareable,created_at) VALUES(?, 'advance',?,1,?)", (NOW.isoformat(), note, NOW.isoformat()))
    ids = [row["id"] for row in stack.db.query("SELECT id FROM life_events ORDER BY id")]
    models.script = [decision(material_ids=[ids[0]])]
    result = await planner.run_once(conversation_id="private:1", last_user_at=None, send=True)
    assert result.sent and sender.sent == ["……琴谱，整理好了。"]
    assert "contact" not in sender.sent[0]
    assert [row["shared"] for row in stack.db.query("SELECT shared FROM life_events WHERE kind='advance' ORDER BY id")] == [1, 0]


async def test_new_inbox_input_cancels_stale_generation(rig):
    stack, models, planner, sender = rig
    models.script = [decision()]
    models.on_call = lambda: stack.db.execute("INSERT INTO inbox(receipt_id,world_id,conversation_id,raw_text,received_at) VALUES('new','default','private:1','新消息',?)", (NOW.isoformat(),))
    result = await planner.run_once(conversation_id="private:1", last_user_at=None, send=True)
    assert not result.sent and not sender.sent
    assert "新输入" in result.blocked_reason


async def test_error_and_unknown_delivery_never_replay_old_text(rig):
    stack, models, planner, sender = rig
    models.script = [OSError("离线")]
    await planner.run_once(conversation_id="private:1", last_user_at=None, send=True)
    assert not sender.sent and snapshot(stack, "private:1")["next_at"] > NOW.timestamp()
    stack.db.execute("UPDATE contact_chain SET next_at=0")
    models.script = [decision()]
    sender.delivery_status = "unknown"
    await planner.run_once(conversation_id="private:1", last_user_at=None, send=True)
    await planner.run_once(conversation_id="private:1", last_user_at=None, send=True, scheduled=True)
    assert len(sender.sent) == 1
    assert snapshot(stack, "private:1")["last_sent"] == NOW.timestamp()


async def test_preview_leaves_production_business_state_identical(rig):
    stack, models, planner, sender = rig
    initialize(stack, "private:1", NOW, 300)
    before = list(stack.db._conn.iterdump())
    stats = dict(planner.stats)
    models.script = [decision()]
    result = await planner.run_once(conversation_id="private:1", last_user_at=None, send=False)
    after = list(stack.db._conn.iterdump())
    assert result.text and before == after and not sender.sent and planner.stats == stats


def test_invalid_decision_cannot_send_and_no_reply_does_not_permanently_stop(rig):
    stack, _, _, _ = rig
    assert not decision_data('{"text":"裸素材"}', NOW, 300, 100)["send"]
    assert not decision_data('{"contact":{"send":true,"next_at":"bad"}}', NOW, 300, 100)["valid"]
    assert decision_data("NO_REPLY", NOW, 300, 100)["valid"]
    assert decision_data("NO_REPLY", NOW, 300, 100)["next_at"] > NOW.timestamp()
    initialize(stack, "private:1", NOW, 300)
    stack.db.execute("UPDATE contact_chain SET unanswered=100")
    answered(stack, "private:1", NOW, 300)
    row = snapshot(stack, "private:1")
    assert row["unanswered"] == 0 and row["next_at"] > NOW.timestamp()


async def test_oneoff_followup_requires_user_evidence_and_can_close_early(rig):
    stack, _, _, _ = rig
    args = {"at": (NOW + timedelta(hours=1)).isoformat(), "reason": "问问现场是否顺利", "quote": "同学去跑现场"}
    kwargs = dict(stack=stack, conversation="private:1", now=NOW, source="message:1")
    with pytest.raises(ValueError):
        await execute("remember_followup", args, source_text="", **kwargs)
    first = await execute("remember_followup", args, source_text="一会同学去跑现场", **kwargs)
    second = await execute("remember_followup", args, source_text="一会同学去跑现场", **kwargs)
    assert first["id"] == second["id"]
    await execute("close_followup", {"id": first["id"], "quote": "跑完现场了"}, source_text="已经跑完现场了", **kwargs)
    assert stack.db.scalar("SELECT status FROM contact_followups") == "closed"


def test_schedule_draft_does_not_affect_active_selection_and_custom_result_runs(rig):
    stack, _, _, _ = rig
    stack.settings.life_autonomous_outcomes = False
    db = stack.db
    from app.life.templates import ensure_seeded, publish_template
    ensure_seeded(db)
    db.execute("UPDATE life_templates SET enabled=0")
    payload = {"id": "custom", "name": "练琴", "days": [], "weight": 64,
               "phases": [{"id": "one", "start": "14:00", "end": "15:00", "events": ["练习旧曲"],
                           "outcomes": [{"text": "终于弹顺了", "moods": ["quiet_happy"], "mood_label": "轻轻松口气"}]}]}
    save_template(db, "custom", payload, draft=False)
    changed = {**payload, "weight": 3, "days": ["mon"]}
    save_template(db, "custom", changed, draft=True)
    row = db.query_one("SELECT weight,days_json FROM life_templates WHERE id='custom'")
    assert row["weight"] == 64 and row["days_json"] == "[]"
    plan = get_plan(db, stack.world_id, NOW.date())
    assert plan["phases"][0]["result_text"] == "终于弹顺了"
    assert "轻轻松口气" not in context_line(db, stack.world_id, NOW)
    sync(stack, plan, NOW.replace(tzinfo=None))
    assert db.scalar("SELECT COUNT(*) FROM life_events WHERE kind='schedule_ended'") == 0
    later = (NOW + timedelta(hours=1)).replace(tzinfo=None)
    sync(stack, plan, later)
    sync(stack, plan, later)
    assert db.scalar("SELECT COUNT(*) FROM life_events WHERE kind='schedule_ended'") == 1
    assert stack.state.get().sub_mood == "轻轻松口气"
    assert publish_template(db, "custom")
    assert db.scalar("SELECT weight FROM life_templates WHERE id='custom'") == 3
    assert get_plan(db, stack.world_id, NOW.date()) == plan


async def test_expression_uses_full_persona_and_never_synthesizes_reminder_on_error(rig):
    from app.companion.expression import express

    stack, models, planner, _ = rig
    models.script = ['{"text":"……该出门了。","emotion":"calm"}']
    reply = await express(persona=planner.persona, stack=stack, conversation="private:1", now=NOW, material="答应提醒开会，已到时间")
    assert reply.text == "……该出门了。"
    assert "完整若叶睦角色人设" in models.calls[0][0]["content"]
    models.script = [OSError("断网")]
    with pytest.raises(OSError):
        await express(persona=planner.persona, stack=stack, conversation="private:1", now=NOW, material="开会")


async def test_silence_does_not_force_a_new_action(rig):
    from app.companion.expression import checked_reply

    _, models, _, _ = rig
    models.script = ['{"text":"……","action":"（把手机握紧了一点）"}']
    reply = await checked_reply(models, [{"role": "system", "content": "完整人设与此刻场景"}], '{"text":"……"}')
    assert reply.text == "……" and reply.action == ""
    assert not models.calls


def test_today_edit_preserves_past_and_checks_revision(rig):
    from app.life.templates import plan_revision, update_today

    stack, _, _, _ = rig
    save_template(stack.db, "only", {"name": "当天", "weight": 1, "days": [], "phases": [
        {"id": "old", "start": "12:00", "end": "13:00", "events": ["吃午饭"]},
        {"id": "future", "start": "15:00", "end": "16:00", "events": ["练琴"]}]}, draft=False)
    stack.db.execute("UPDATE life_templates SET enabled=(id='only')")
    plan = get_plan(stack.db, stack.world_id, NOW.date())
    phases = json.loads(json.dumps(plan["phases"]))
    phases[1]["event"] = "照料黄瓜"
    changed = update_today(stack.db, phases, plan_revision(plan), NOW)
    assert changed["phases"][0] == plan["phases"][0]
    assert stack.db.scalar("SELECT COUNT(*) FROM life_day_plan_versions") == 1
    with pytest.raises(ValueError):
        update_today(stack.db, phases, plan_revision(plan), NOW)
    phases[0]["event"] = "改写午饭"
    with pytest.raises(ValueError):
        update_today(stack.db, phases, plan_revision(changed), NOW)


async def test_sender_rechecks_after_typing_and_before_every_bubble(tmp_path):
    from app.core.ratelimit import DailyBudget
    from app.qq.sender import Recipient
    from app.qq.sender import Sender as RealSender

    settings = Settings(_env_file=None, data_dir=tmp_path)
    sender = RealSender(SimpleNamespace(), settings, DailyBudget(tmp_path / "budget.json", 100))
    sender._typing_delay = lambda text: 0
    calls = []

    async def deliver(*args, **kwargs):
        calls.append(args)
        return True

    sender._deliver_segments = deliver
    delivered = []
    assert not await sender.send_bubbles(Recipient(1), ["第一句", "第二句"], delivered=delivered, preflight=lambda: not calls)
    assert delivered == ["第一句"] and len(calls) == 1
    assert sender.delivery_status == "cancelled"


async def test_crash_marker_blocks_replay_without_shared_memory(rig):
    stack, models, planner, sender = rig
    initialize(stack, "private:1", NOW, 300)
    stack.db.execute("INSERT INTO contact_attempts VALUES('old','default','private:1',?,?,'pending')", (NOW.timestamp()-3600, "……琴谱，整理好了。"))
    models.script = [decision()]
    result = await planner.run_once(conversation_id="private:1", last_user_at=None, send=True)
    assert not result.sent and not sender.sent
    assert "太像" in result.blocked_reason


async def test_due_followup_can_wait_once_without_permanent_stop(rig):
    stack, models, planner, sender = rig
    initialize(stack, "private:1", NOW, 300)
    stack.db.execute("UPDATE contact_chain SET next_at=?", ((NOW+timedelta(hours=4)).timestamp(),))
    stack.db.execute("INSERT INTO contact_followups(world_id,conversation_id,operation_id,topic,quote,at,created_at) VALUES('default','private:1','once','现场顺利吗','跑现场',?,?)", (NOW.timestamp()-1, NOW.isoformat()))
    models.script = [decision(False, "")]
    await planner.run_once(conversation_id="private:1", last_user_at=None, send=True)
    assert len(models.calls) == 1 and not sender.sent
    assert stack.db.scalar("SELECT status FROM contact_followups") == "considered"
    assert snapshot(stack, "private:1")["next_at"] > NOW.timestamp()


def test_schedule_form_api_publishes_custom_result_and_preserves_extensions(rig):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.admin.api import get_context
    from app.admin.life_templates_api import router

    stack, _, _, _ = rig
    context = SimpleNamespace(memory=stack, clock=stack.clock, settings=stack.settings)
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_context] = lambda: context
    payload = {"id": "form", "name": "新的练琴安排", "weight": 64, "days": [], "extra": {"preserve": True},
               "phases": [{"id": "phase", "start": "15:00", "end": "16:00", "events": ["练琴"],
                           "outcomes": [{"id": "result", "text": "指法终于顺了", "moods": ["quiet_happy"]}]}]}
    with TestClient(app) as client:
        assert client.post("/api/life/templates", json={"payload": payload}).status_code == 200
        payload["weight"] = 32
        assert client.put("/api/life/templates/form/draft", json={"payload": payload}).status_code == 200
        detail = client.get("/api/life/templates/form").json()
        assert detail["weight"] == 64 and detail["draft"]["weight"] == 32
        assert client.post("/api/life/templates/form/publish").status_code == 200
        assert client.get("/api/life/templates/form").json()["published"]["extra"] == {"preserve": True}
        assert client.get("/api/life/templates/form/versions").json()["items"]
        payload["phases"][0]["end"] = "14:00"
        assert client.put("/api/life/templates/form/draft", json={"payload": payload}).status_code == 400


def test_legacy_mismatched_result_never_becomes_new_experience(rig):
    from app.life.templates import result_applicable

    stack, _, _, _ = rig
    stack.settings.life_autonomous_outcomes = False
    phase = {"phase_id": "reading", "start": "13:00", "end": "14:00", "event": "看书", "family": "RF07",
             "result_text": "黄瓜叶子有点黄", "mood_label": "不安", "mood_text": "叶子怎么了"}
    assert not result_applicable(phase)
    sync(stack, {"date": NOW.date().isoformat(), "template_id": "legacy", "phases": [phase]}, NOW.replace(tzinfo=None))
    notes = [row["note"] for row in stack.db.query("SELECT note FROM life_events")]
    assert not any("黄瓜叶子有点黄" in note for note in notes)
    assert stack.state.get().sub_mood != "不安"
    assert any("未确认" in note for note in notes)


async def test_reminder_generation_failure_is_one_notice_and_keeps_agreement(tmp_path, monkeypatch):
    from app.companion import expression
    from app.life.plans import add_reminder
    from app.services import build as build_context

    context = build_context(Settings(_env_file=None, data_dir=tmp_path, log_level="WARNING", allowed_users=[1]))
    context.clock.now = lambda: NOW
    context.sender = Sender()
    reminder_id = add_reminder(context.memory.db, context.memory.world_id, "private:1", NOW - timedelta(minutes=1), "开会", now=NOW)

    async def fail(**kwargs):
        raise OSError("合成的断网")

    monkeypatch.setattr(expression, "express", fail)
    try:
        await context._job_reminders()
        await context._job_reminders()
        assert context.sender.sent == ["（沉默）......"]
        assert context.memory.db.scalar("SELECT sent FROM reminders WHERE id=?", (reminder_id,)) == 0
        assert not context.memory.store.recent_messages("private:1")
    finally:
        await context.llm_client.close()
        context.memory.db.close()


async def test_active_contact_log_and_recent_role_materials_use_real_sources(rig):
    from app.admin.proactive_api import log as contact_log
    from app.life.threads import recent_materials
    from app.memory.contacts import ContactStore

    stack, _, _, _ = rig
    contacts = ContactStore(stack.db)
    contact = contacts.add(kind="private", peer_id=1)
    own = stack.for_world(contact.world_id)
    stack.store.log_proactive(trigger="old", intent="", decision="sent", text="旧默认分区记录")
    own.store.log_proactive(trigger="new", intent="", decision="pass", text="真实联系记录")
    result = await contact_log(SimpleNamespace(access=SimpleNamespace(owner=lambda: contact), memory=stack), limit=20, conversationId="")
    assert [row["text"] for row in result["items"]] == ["真实联系记录"]
    for kind, note, stamp in [("advance", "旧经历", NOW-timedelta(days=3)), ("advance", "琴谱整理好了", NOW), *[("observation", "屏幕变化", NOW)]*20]:
        stack.db.execute("INSERT INTO life_events(at,kind,note,shareable,created_at) VALUES(?,?,?,1,?)", (stamp.isoformat(), kind, note, stamp.isoformat()))
    assert [event.note for event in recent_materials(stack.db, world_id="default", now=NOW)] == ["琴谱整理好了"]


def test_new_action_cannot_hide_repeated_proactive_words():
    from app.proactive.silence import is_duplicate

    assert is_duplicate("（抬头看看窗外）先忙吧，我慢慢做。", ["（把杯子放下）先忙吧，我慢慢做。"])[0]
    assert not is_duplicate("（抬头看看窗外）黄瓜又长了一片新叶。", ["（把杯子放下）先忙吧，我慢慢做。"])[0]


async def test_short_llm_contact_is_not_delayed_or_replayed(rig):
    stack, models, planner, sender = rig
    stack.settings.proactive_cooldown_min = 90
    stack.settings.companion_memory_mode = "hybrid"
    at = NOW + timedelta(seconds=45)
    stack.db.execute("INSERT INTO life_events(at,kind,note,shareable,created_at) VALUES(?, 'advance','书页里有一枚干叶',1,?)", (NOW.isoformat(), NOW.isoformat()))
    models.script = [decision(next_at=at.isoformat()), decision(False, "")]
    await planner.run_once(conversation_id="private:1", last_user_at=None, send=True)
    assert models.calls[0][0]["content"].count("书页里有一枚干叶") == 1
    assert snapshot(stack, "private:1")["next_at"] == at.timestamp()
    planner.clock.now = lambda: at
    for _ in range(2):
        await planner.run_once(conversation_id="private:1", last_user_at=None, send=True)
    assert len(models.calls) == 2 and len(sender.sent) == 1


async def test_sleeping_reminders_use_awake_scene_and_allow_only_explicit_interrupt(tmp_path, monkeypatch):
    from types import SimpleNamespace as N

    from app.companion import delivery, expression, state
    from app.life.plans import add_reminder, explicit_wakeup
    from app.services import build

    assert explicit_wakeup("凌晨三点准时叫醒我")
    assert not explicit_wakeup("不用准时，等你睡醒再提醒我")
    assert not explicit_wakeup("凌晨三点提醒我喝水")
    ctx = build(Settings(_env_file=None, data_dir=tmp_path, log_level="WARNING", allowed_users=[1]))
    now = NOW.replace(hour=3, minute=5)
    ctx.clock.now = lambda: now
    ctx.sender = Sender()
    db = ctx.memory.db
    sent = []
    async def write(**kw):
        assert not kw["commit"]
        return N(is_pass=False, state_update={}, outgoing_bubbles=lambda: ["好了"])
    async def deliver(**kw):
        assert kw["preflight"]()
        sent.append(kw["scene"])
        return N(status="confirmed", delivered=["好了"], metadata=lambda: {"scene": kw["scene"]})
    monkeypatch.setattr(expression, "express", write)
    monkeypatch.setattr(delivery, "send", deliver)
    monkeypatch.setattr(state, "contact_scene", lambda *_: "remote" if now.hour == 3 else "together")
    try:
        for wake in (False, True):
            add_reminder(db, ctx.memory.world_id, "private:1", now - timedelta(minutes=5),
                         "叫醒我" if wake else "喝水", now=now, wake=wake)
        await ctx._job_reminders()
        assert sent == ["remote"]
        now = now.replace(hour=10)
        await ctx._job_reminders()
        await ctx._job_reminders()
        assert sent == ["remote", "together"]
        assert db.scalar("SELECT COUNT(*) FROM reminders WHERE sent=1") == 2
    finally:
        await ctx.llm_client.close()
        db.close()


async def test_wake_request_without_remind_verb_has_matching_tool_and_fallback(rig):
    from app.companion.runtime import execute
    from app.life.plans import parse_reminder, wake_allowed
    stack, _, _, _ = rig
    text = "明天凌晨三点准时叫醒我"
    when, content = parse_reminder(text, now=NOW)
    assert when.hour == 3 and content == "叫醒他"
    assert parse_reminder("明天凌晨三点不要叫醒我", now=NOW) is None
    result = await execute("remember_reminder", {"quote":text, "at":when.isoformat(), "text":content},
                           stack=stack, conversation="private:1", now=NOW, source="wake-test",
                           source_text=text, read_only=False)
    assert wake_allowed(stack.db, result["id"])
