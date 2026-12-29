"""R38 local contracts. All model and channel responses are isolated."""
import asyncio
import json
import subprocess
import time
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import test_integration as integration
import test_phase2_state_chain as chain
import test_r35_companion_watch as watch

from app.companion import state
from app.life.locations import refine_place
from app.life.templates import current_phase, plan_revision
from app.life.timeline import settle
from app.llm.budget import current_profile
from app.llm.client import ChatResult, LLMClient
from app.llm.director import AppraisalProposal, ResidenceProposal, SceneProposal, appraise, parse_plan
from app.llm.registry import ModelRegistry

fake_llm = integration.fake_llm
rig = chain.rig
ctx = watch.ctx
CONV = "private:100"


def decision(**changes):
    plan = dict(intent="分享近况", subtext="想被理解", confidence=0.9, stakes="normal",
                thinking_level="short", scene={}, appraisal={}, avoid=["别追问", "请代写台词"])
    return ChatResult(json.dumps({**plan, **changes}, ensure_ascii=False))


def setup_models(rig, **changes):
    rig.settings.companion_memory_mode = "ondemand"
    rig.models.supports_tool_calls = True
    rig.models.chat_director = AsyncMock(return_value=decision(**changes))


def manifest(rig):
    assert not rig.pipeline.stats["errors"], rig.pipeline.snapshot()
    result = json.loads(rig.stack.db.get_meta("context:last:private:100:default"))
    assert result["outcome"] == "complete" and result["delivered_count"]
    return result


async def test_two_pass_raw_context_tools_and_appraisal(rig):
    setup_models(rig, scene=dict(presence="together", event="arrived", location="公寓门口",
                                 evidence="我到你家门口了", scene_note="在公寓门口碰面。"),
                 appraisal=dict(sub_mood="担心", intensity=0.4, tension_delta=80, unresolved_concern="淋雨"),
                 tools=[dict(name="current_life"), dict(name="look_at_screen")])
    rig.stack.store.add_message(CONV, "assistant", "带上那把蓝伞。")
    raw = "我到你家门口了，你在吗？"
    levels = []

    async def actor(*args, **kwargs):
        levels.append(current_profile())
        return ChatResult('{"text":"在。","action":"抬起头"}')

    rig.models.chat.side_effect = actor
    await chain.say(rig, raw, scene="auto")
    report = manifest(rig)
    # Director 的 short 仅用于 Pass 1，Pass 2 演员最低保底 ordinary（保持思考开启）。
    assert report["thinking_profile"] == "ordinary" and levels == ["ordinary"]
    persona = rig.pipeline.persona.load().text
    facts = rig.models.chat_director.await_args.args[0]
    assert persona not in str(facts) and raw in str(facts) and "蓝伞" in str(facts)
    assert "look_at_screen" not in json.loads(facts[1]["content"])["tools"]
    call = rig.models.chat.await_args
    assert call.args[0] == "chat" and call.kwargs == {"json_mode": True}
    messages = call.args[1]
    system = messages[0]["content"]
    assert system.startswith(persona) and system.index("情境快照") > len(persona)
    assert all(word in system[len(persona):] for word in (
        "在公寓门口碰面", "together", "淋雨", "别追问", "工具回执", "current_life", "unavailable"))
    assert "请代写台词" not in system and "蓝伞" in str(messages[1:]) and raw in str(messages[1:])
    assert not any(m["role"] == "tool" for m in messages)
    mood = rig.stack.state.get()
    assert mood.sub_mood == "担心" and mood.tension_level == 40 and mood.remaining_turns == 3
    assert mood.mood_updated_at == rig.time.now.isoformat()
    meta = json.loads(rig.stack.db.scalar("SELECT meta_json FROM messages ORDER BY id DESC LIMIT 1"))
    assert meta["scene"] == "together" and "抬起头" in meta["action"]


@pytest.mark.parametrize("trigger", [{"confidence": .4}, {"stakes": "high"}, {"conflict": True}])
async def test_escalation_and_metrics(rig, trigger):
    setup_models(rig)
    rig.settings.llm_director_escalation_model = "review"
    rig.models.chat_director.side_effect = [decision(**trigger), decision()]
    await chain.say(rig, "没事的。")
    assert manifest(rig)["thinking_profile"] == "complex"
    assert [c.kwargs["escalate"] for c in rig.models.chat_director.await_args_list] == [False, True]
    stages = json.loads(rig.stack.db.scalar("SELECT stages_json FROM benchmark_logs ORDER BY id DESC LIMIT 1"))
    assert stages["llm_calls"] == 3 and stages["director_escalated"] == 1
    assert stages["director_ms"] >= 0 and stages["actor_ms"] >= 0


async def test_active_default_real_registry_http(rig, fake_llm):
    url, handler = fake_llm
    assert rig.settings.dual_pass_mode == "active"
    rig.settings.llm_chat_base_url = url
    rig.settings.llm_chat_model = "character"
    rig.settings.llm_chat_api_key = "fixture"
    handler.replies = [decision(confidence=.5).text, '{"text":"听到了。"}']
    client = LLMClient()
    try:
        registry = ModelRegistry(rig.settings, client)
        rig.pipeline.models = registry
        await chain.say(rig, "听到了吗")
        assert manifest(rig)["thinking_profile"] == "complex"
        first, second = [r["body"] for r in handler.requests]
        assert "enable_thinking" not in first
        for payload in (first, second):
            assert payload["response_format"]["type"] == "json_object" and "tools" not in payload
        usage = registry.usage.snapshot()
        assert usage["callsBySlot"] == {"director": 1, "chat": 1}
        assert (usage["promptTokens"], usage["completionTokens"]) == (200, 40)
    finally:
        await client.close()


async def test_registry_inherits_chat_and_reloads(rig):
    settings = rig.settings
    settings.llm_chat_model = "qwen-plus"
    settings.llm_chat_api_key = "fixture"
    settings.llm_chat_thinking_mode = "on"
    client = AsyncMock()
    client.chat.return_value = decision()
    registry = ModelRegistry(settings, client)
    await registry.chat_director([])
    slot = client.chat.await_args.args[0]
    assert slot.model == "qwen-plus" and slot.enable_thinking is False
    settings.llm_director_model = "qwen-flash"
    await registry.chat_director([])
    assert client.chat.await_args.args[0].model == "qwen-flash"
    settings.llm_director_escalation_model = "qwen-max"
    await registry.chat_director([], escalate=True)
    review = client.chat.await_args.args[0]
    assert review.model == "qwen-max" and review.thinking_budget == settings.thinking_complex_tokens


@pytest.mark.parametrize("case", ["exception", "timeout", "invalid", "reply", "off", "shadow"])
async def test_legacy_path(rig, case):
    setup_models(rig, appraisal=dict(tension_delta=12), tools=[dict(name="current_life")])
    if case in ("off", "shadow"):
        rig.settings.dual_pass_mode = case
    elif case == "exception":
        rig.models.chat_director.side_effect = RuntimeError()
    elif case == "timeout":
        async def slow(*args, **kwargs):
            await asyncio.sleep(2)
        rig.settings.dual_pass_timeout_seconds = .1
        rig.models.chat_director.side_effect = slow
    else:
        rig.models.chat_director.return_value = ChatResult("{" if case == "invalid" else '{"text":"嗯。"}')
    await chain.say(rig, "试试看。")
    report = manifest(rig)
    assert rig.models.chat.await_count == 1 and "tools" in rig.models.chat.await_args.kwargs
    assert rig.stack.state.get().tension_level == 25
    if case == "off":
        rig.models.chat_director.assert_not_awaited()
    elif case == "shadow":
        assert report["director"]["decision"]["intent"] == "分享近况"
    else:
        assert report["director"]["fallback"]


async def test_feel_life_wins(rig):
    plan = rig.stack.role_snapshot().plan
    args = {"phase_id": current_phase(plan, rig.time.now)["phase_id"], "expected_revision": plan_revision(plan),
            "feeling": "有点紧张", "reason": "明天要演出"}
    setup_models(rig, tools=[dict(name="feel_life", args=args)],
                 appraisal=dict(sub_mood="担心", intensity=.5))
    await chain.say(rig, "明天演出吗？")
    manifest(rig)
    assert rig.stack.state.get().sub_mood == args["feeling"]


@pytest.mark.parametrize("text,ok", [("我到你家门口了，你在吗？", True), ("我到你家门口了，明天再说", True),
                                      ("如果我到你家门口了", False), ("我明天到你家门口了", False),
                                      ("我还没到你家门口", False), ("到你家门口了吗", False)])
def test_clauses(rig, text, ok):
    role, _ = settle(rig.stack, rig.time.now)
    result = state.user_evidence(rig.stack, role, text=text, conversation=CONV, source="test")
    assert bool(result) == ok
    if ok:
        assert state.user_evidence(rig.stack, rig.stack.role_snapshot(), text="我回家了，晚上见",
                                   conversation=CONV, source="test")["presence"] == "remote"


def test_scene_verification_and_schedule(rig):
    now = rig.time.now
    stack = rig.stack

    def propose(text, event, place, conversation=CONV, **extra):
        role, _ = settle(stack, rig.time.now)
        proposal = SceneProposal("together", event, place, "在" + place, text, **extra)
        return state.apply_director_scene(stack, role, proposal, text=text, conversation=conversation,
                                          source="test", received_at=role.now, now=role.now)

    assert not propose("我到你家门口了", "arrived", "家门口", hypothetical=True)
    assert propose("我到你家了", "arrived", "家中")
    assert not propose("我们走到玄关了", "co_moved", "玄关", "private:200")
    for place in ("玄关", "沙发旁"):
        assert propose(f"我们走到{place}了", "co_moved", place)["co_location"] == place
    assert not propose("我们走到校门口了", "co_moved", "校门口")
    appraise(stack, AppraisalProposal(unresolved_concern="雨还没停", tension_delta=-50), now, CONV)
    assert stack.state.get().tension_level == 13
    assert stack.role_snapshot().scene["scene_note"] == "在沙发旁"
    rig.time.now = chain.at(8, 9, 30)
    role, _ = settle(stack, rig.time.now)
    assert role.scene["unresolved_concern"] == "雨还没停" and "线上" in role.scene["scene_note"]
    assert not propose("我到你家门口了", "arrived", "公寓门口")
    assert not refine_place("月之森教室", "沙发旁")
    appraise(stack, AppraisalProposal(unresolved_concern=""), rig.time.now, CONV)
    assert state.snapshot(stack)["unresolved_concern"] == ""


@pytest.mark.parametrize("scene", ["remote", "together"])
async def test_auto_journal_and_batch(ctx, scene):
    now = ctx.clock.now()
    if scene == "together":
        state.update(ctx.memory, dict(scene=scene, location="客厅", scene_confirmed_at=now.isoformat()),
                     source="test", now=now)
    async with watch.web_client(watch.application(ctx)) as client:
        body = dict(id=str(uuid4()), text="听到了吗", scene="auto", source="companion_ptt", at=int(time.time()))
        response = await client.post("/api/clients/input", json=body)
        assert response.status_code == 200, response.text
        event = (await client.get("/api/clients/events")).json()["events"][-1]["body"]
        assert event["scene"] == scene and event["scene_mode"] == "auto"
    ctx.channels.handle = AsyncMock()
    await ctx.channels.process_batch(ctx.channels.link.control.claim_batch())
    msg, actual = ctx.channels.handle.await_args.args
    assert actual == scene and msg.companion_meta["scene_mode"] == "auto"


def test_timeline_behavior():
    html = Path("app/admin/companion.html").read_text(encoding="utf8")
    assert 'filterMode = "all"' in html and "targetScene = inputScene()" in html
    assert ".scene-divider" in html and "current?.scene_note" in html
    js = html[html.index("let lastDate"):html.index("function renderScene(")]
    js += next(line for line in html.splitlines() if line.startswith("const inputScene ="))
    harness = """
const assert = require("node:assert/strict");
let scene="remote", filterMode="all", out=[], day="a";
const fragment={append: x=>out.push(x)}, visibleRows=new Map(), recordedScene=b=>b.scene,
eventDate=()=>new Date(), dateKey=()=>day, dateLabel=()=>day, node=(t,c)=>c,
message=e=>({line:e.id}), markMatches=()=>{};
"""
    checks = """
function add(id,scene){appendMessage(fragment,{id,body:{scene}})}
assert.equal(inputScene(),"auto");
add(1,"remote");add(2,"together");add(3,"together");add(4,"remote");
day="b";add(5,"remote");
assert.deepEqual(out,["date-divider","scene-divider",1,"scene-divider",2,3,"scene-divider",4,
"date-divider","scene-divider",5]);
filterMode="remote";add(6,"together");assert.equal(out.at(-1),5);assert.equal(inputScene(),"remote");
"""
    subprocess.run(["node", "-"], input=harness+js+checks, check=True, text=True, encoding="utf8")


def test_config_hot_reload(rig):
    values = dict(dual_pass_mode="shadow", llm_director_model="fast",
                  llm_director_escalation_model="deep", dual_pass_timeout_seconds=1.25)
    applied, rejected = rig.settings.apply_config(values)
    assert set(applied) == set(values) and not rejected
    assert all(getattr(rig.settings, k) == v for k, v in values.items())
    assert not set(values).intersection(rig.settings.restart_required_keys)


def test_school_gate_and_walking_home(rig):
    now = chain.at(8, 12, 5)
    rig.time.now = now

    def apply(proposal):
        role, _ = settle(rig.stack, now)
        return state.apply_director_scene(rig.stack, role, proposal, text=proposal.evidence,
                                          conversation=CONV, source="test", received_at=now, now=now)

    assert not apply(SceneProposal("together", "arrived", "家门口", evidence="我到你家门口了"))
    assert apply(SceneProposal("together", "arrived", "校门口", evidence="我到校门口了"))
    assert not apply(SceneProposal("together", "co_moved", "回家路上", evidence="我们要一起走回家了"))
    assert apply(SceneProposal("together", "co_moved", "回家路上",
                               evidence="我们已经在回家路上了"))["co_location"] == "回家路上"


async def test_supplemental_queries_are_capped(rig):
    setup_models(rig, memory_queries=["蓝伞", "车站", "第三条"])
    await chain.say(rig, "还记得吗")
    report = manifest(rig)
    assert len(report["recall"]["searches"]) == 2
    assert report["director"]["decision"]["memory_queries"] == ["蓝伞", "车站"]
    assert "工具回执" in rig.models.chat.await_args.args[1][0]["content"]


def test_director_parse_plan_fences_quotes_and_scripting_guard():
    fenced = '```json\n{"intent":"用户提到“肖斯塔科维奇”并表示累","subtext":"隐含「想被安慰」","confidence":1,"stakes":"normal","thinking_level":"ordinary","scene":{},"appraisal":{"mood_delta":0.0,"tension_delta":2.0,"sub_mood":"心疼/担心","intensity":0},"avoid":["别给技术方案","别说“好的”"]}\n```'
    plan = parse_plan(fenced)
    assert "肖斯塔科维奇" in plan.intent and "想被安慰" in plan.subtext
    assert plan.appraisal.mood_delta == 0 and plan.appraisal.tension_delta == 2
    assert plan.appraisal.sub_mood == "心疼"
    assert plan.avoid == ["别给技术方案"]
    with pytest.raises(ValueError):
        parse_plan('{"intent":"回复：我没事","confidence":0.8,"stakes":"low","thinking_level":"short","scene":{},"appraisal":{}}')


def test_dynamic_residence_and_dorm_departure(rig):
    from app.life.world_ledger import ledger
    from app.llm.output import parse_reply
    from app.persona.expression import issues

    now = rig.time.now
    stack = rig.stack
    # 1. Web override together 允许同区 co_moved 与回宿舍离场
    state.update(
        stack,
        {"web_override": {"scene": "together", "presence": "together", "location": "家中",
                          "co_location": "家中", "until": chain.at(8, 3, 0).isoformat(),
                          "binding": {"active": True, "location": "家中", "started_at": now.isoformat(),
                                      "phase": None, "source": "web_override", "evidence": ""}}},
        source="web", now=now,
    )
    role, _ = settle(stack, now)
    moved = state.apply_director_scene(
        stack, role, SceneProposal("together", "co_moved", "沙发旁", "在沙发旁坐下", "我们走到沙发旁了"),
        text="我们走到沙发旁了", conversation=CONV, source="test", received_at=now, now=now,
    )
    assert moved and moved["web_override"]["co_location"] == "沙发旁"
    role, _ = settle(stack, now)
    left = state.apply_director_scene(
        stack, role, SceneProposal("remote", "departed", "", "分开回宿舍", "我回宿舍了"),
        text="我回宿舍了，晚点再聊", conversation=CONV, source="test", received_at=now, now=now,
    )
    assert left and left["presence"] == "remote" and left["user_position"]["location"] == "用户宿舍"

    # 2. 动态住处更新：假设拒绝，临时/永久写入并同步至 residence_context 与 world_ledger
    assert not state.apply_residence_update(
        stack, ResidenceProposal("temporary", "过年回老家", "过年可能回老家"),
        text="过年可能回老家几天", source="test", now=now,
    )
    temp = state.apply_residence_update(
        stack, ResidenceProposal("temporary", "华已回老家过年", "我回老家过年了"),
        text="我回老家过年了，刚下高铁", source="test", now=now,
    )
    assert temp and "回老家过年" in state.residence_context(stack)
    perm = state.apply_residence_update(
        stack, ResidenceProposal("permanent", "若叶睦住自己公寓，华搬到市中心新住处", "我搬到市中心新住处了"),
        text="我搬到市中心新住处了，宿舍已经退了", source="test", now=now,
    )
    assert perm and "市中心新住处" in state.residence_context(stack)
    assert any(e["title"] == "双方居住设定" and "市中心新住处" in e["detail"] for e in ledger(stack)["entries"])
    assert state.snapshot(stack)["user_residence_temp"] is None

    # 3. 反 AI 心理咨询师套话守卫
    ai_like = parse_reply('{"reply_bubbles":["早上那点事，想捡起来说也行，不捡也行。我不催。"]}')
    assert any("套话" in msg for msg in issues(ai_like))
    natural = parse_reply('{"reply_bubbles":["先坐。","早上那件事，想说再说。"]}')
    assert not issues(natural)


async def test_director_shortlist_and_joint_proposal_do_not_call_another_model(rig):
    from datetime import timedelta

    from test_adaptation import _payload

    from app.life import journey
    from app.memory.adaptation import AdaptationStore

    store = AdaptationStore(rig.stack.db, rig.stack.world_id)
    item = store.create_manual({**_payload([]), "trigger": "一起出门", "behavior": "先问清时间"}, activate=True)
    raw = "明天晚上六点我们一起出门旅行"
    start = (rig.time.now + timedelta(days=1)).replace(hour=18,minute=0,second=0)
    setup_models(rig, habit_ids=[1], journey_change=dict(action="propose", revision=0, quote=raw, start=start.isoformat()))
    await chain.say(rig, raw, message_id=707)
    report = manifest(rig)
    assert report["selected_habit_ids"] == [item["id"]]
    assert journey.view(rig.stack.db, rig.time.now)["state"] == "待商量"
    assert rig.models.chat.await_count == 1
    assert "先问清时间" in str(rig.models.chat.await_args)
