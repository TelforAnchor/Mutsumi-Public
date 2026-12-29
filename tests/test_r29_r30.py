"""Phase 1 regression paths use only temporary databases, simulated time and local fakes."""
import json
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_audit_runtime import contact_runtime  # noqa: F401
from test_contact_chain import NOW, decision
from test_contact_chain import rig as chain_rig  # noqa: F401
from test_initiative import enable
from test_m3_image_gen import _ok_minimax, _service
from test_phase3_director_autonomy import (
    DAY,
    add_event,
    at,
    response,
    rig,  # noqa: F401
)
from test_pipeline import _message, _pipeline

from app.companion import autonomy, initiative, learning, state
from app.companion.moments import MomentsService
from app.companion.reading_records import save_reading
from app.config import Settings
from app.llm.budget import budgeted_slot, thinking_profile
from app.proactive import contact
from app.qq.models import ImageRef, Segment
from app.video import VideoSummary
from app.vision.recognize import VisionResult


def user(stack, text, when, key="private:1"):
    mid = stack.store.add_message(key, "user", text)
    stack.db.execute("UPDATE messages SET epoch=?,iso=? WHERE id=?", (when.timestamp(), when.isoformat(), mid))


async def test_six_images_no_price_cap(db, tmp_path):
    settings = Settings(_env_file=None, data_dir=tmp_path, image_gen_enabled=True, image_gen_api_key="fixture")
    assert settings.moments_daily_max == 3 and settings.initiative_post_checks == 6
    assert settings.image_gen_daily_max == 6 and settings.image_gen_daily_budget_cny == 0
    service = _service(settings, db, _ok_minimax)
    service.clock.now = lambda: DAY
    for index in range(6):
        assert (await service.generate(f"手边的水杯{index}", source="moments"))["ok"]
    usage = service.usage_today(DAY)
    assert usage["estimatedCostTodayCny"] > 0 and not usage["canAutoGenerate"]
    assert usage["countToday"] == 6 and "张数" in usage["blockReason"]
    settings.image_gen_daily_max = 7
    assert service.usage_today(DAY)["canAutoGenerate"]
    settings.image_gen_daily_budget_cny = .01
    assert "预算" in service.usage_today(DAY)["blockReason"]


def test_short_task_budget_is_scoped():
    settings = Settings(_env_file=None, llm_summarize_model="qwen-plus")
    slot = settings.llm_slot("summarize").model_copy(update={"enable_thinking": True, "thinking_budget": 12000})
    with thinking_profile("short"):
        short = budgeted_slot(slot, "summarize", settings)
        assert not short.enable_thinking and short.thinking_budget is None
    assert budgeted_slot(slot, "summarize", settings).thinking_budget == 12000


async def interrupt_picture(ctx):
    enable(ctx)
    eid = add_event(ctx, "personal_moment", "墙边一只纸船", DAY, location="公寓", photo_worthy=True)
    valid = True

    async def generate(*args, **kwargs):
        nonlocal valid
        valid = False
        ctx.gateway.busy = True
        return {"ok": True, "picture_key": "paper"}

    ctx.models.chat.side_effect = [response(action="text", id=eid), response(text="还站着。", show_location=True)]
    ctx.image_gen = SimpleNamespace(usage_today=lambda _: {"canAutoGenerate": True}, generate=AsyncMock(side_effect=generate))
    ticket = SimpleNamespace(valid=lambda: valid, reason="正在对话")
    assert (await initiative.share(ctx, DAY, ticket))[0] == "已存草稿"
    assert not ctx.moments.list_posts()
    ctx.gateway.busy = False
    ctx.moments = MomentsService(ctx)
    return eid


async def test_persistent_draft_cross_phase_reuses_exact_picture(rig):  # noqa: F811
    eid = await interrupt_picture(rig)
    draft = rig.moments.pending_draft(DAY)
    assert draft["occurrence"] == {"at": DAY.isoformat(), "location": "公寓", "event_id": eid}
    assert draft["picture"] == "paper"
    assert not await initiative.tick(rig, DAY, SimpleNamespace(availability="sleeping"))
    rig.settings.initiative_read_checks = rig.settings.initiative_post_checks = 0
    rig.time.now = at(12, 15)
    role = rig.memory.role_snapshot()
    assert role.availability in ("free", "break")
    assert "图文" in await initiative.tick(rig, rig.time.now, role)
    [post] = rig.moments.list_posts()
    assert (post["location"], post["images"], post["text"]) == ("公寓", ["paper"], "还站着。")
    assert not rig.moments.pending_draft(rig.time.now)
    assert not await initiative.tick(rig, rig.time.now, role)
    assert rig.models.chat.await_count == 2 and rig.image_gen.generate.await_count == 1


@pytest.mark.parametrize("invalid", ["expired", "owner", "disabled", "deleted", "world", "published"])
async def test_draft_invalidation(rig, invalid):  # noqa: F811
    eid = await interrupt_picture(rig)
    now = DAY
    if invalid == "expired":
        now += timedelta(hours=25)
    elif invalid == "owner":
        rig.access = SimpleNamespace(owner=lambda: SimpleNamespace(key="private:5"))
    elif invalid == "world":
        rig.memory = rig.memory.for_world("other")
    elif invalid == "disabled":
        rig.settings.moments_enabled = False
    elif invalid == "published":
        add_event(rig, "moment_posted", "已发布", DAY, occurrence={"event_id": eid})
    else:
        rig.memory.db.execute("DELETE FROM life_events WHERE id=?", (eid,))
    assert rig.moments.pending_draft(now) is None
    assert not rig.moments.db.get_meta(rig.moments._draft_key)


@pytest.mark.parametrize("review", [True, False])
async def test_feed_tone_and_photo_flag(rig, review):  # noqa: F811
    rig.settings.moments_caption_review = review
    enable(rig)
    first = add_event(rig, "personal_moment", "收了琴谱", DAY)
    second = add_event(rig, "personal_moment", "听见雨声", DAY, photo_worthy=False)
    choices = {row["id"]: row for row in rig.moments.autonomy_material(DAY)["life"]}
    assert "photo_worthy" not in choices[first] and choices[second]["photo_worthy"] is False
    caption = "今早把旧琴谱一张一张放回了原来的夹子里。" * 4 + "\n才发现少了一页。"
    rig.models.chat.side_effect = [response(action="text", id=first), response(text=caption),
                                   response(keep=[1, 2, 3, 4, 5])]
    assert (await initiative.share(rig, DAY, None))[0] == "已发文字"
    assert rig.moments.list_posts()[0]["text"] == caption
    requests = [call.args[1] for call in rig.models.chat.await_args_list]
    prompt, = (messages[0]["content"] for messages in requests if "写一条朋友圈动态" in messages[0]["content"])
    assert sum("独立校对一条朋友圈动态" in messages[0]["content"] for messages in requests) == int(review)
    assert all(t in prompt for t in ("朋友圈", "催回复", "收件人", "纯景物", "局部实拍"))
    assert "只写一行" not in prompt


@pytest.mark.parametrize("text", ["你吃了吗？", "睡了吗？", "在干嘛", "记得回复我", "#今日生活"])
async def test_feed_rejects_private_calls(rig, text):  # noqa: F811
    rig.models.chat.return_value = response(text=text)
    assert not (await rig.moments.maybe_post_moment(DAY, mode="normal"))["ok"]
    assert not rig.moments.list_posts()


async def article(ctx, when, origin, query="杯壁导热"):
    return await save_reading(ctx.memory, {"query": query, "original_text": "一段正文。", "at": when.isoformat()},
                              when, origin=origin, summarize=False)


async def test_origins_isolated_and_reading_gets_snapshot(rig, monkeypatch):  # noqa: F811
    enable(rig)
    for origin in ("user_request", "contact_assist", "manual"):
        await article(rig, DAY, origin)
    assert learning.reading_activity(rig.memory, DAY) == (0, None)
    assert not learning._recent_queries(rig.memory)
    assert not rig.moments.autonomy_material(DAY)["reading"]
    rec = await article(rig, DAY, "autonomous")
    monkeypatch.setattr("app.companion.moments.render_reading_snapshot", lambda *args: "snapshot")
    rig.models.chat.side_effect = [response(action="reading", id=rec["reading_id"]), response(text="翻了两页。\n又读了一遍。")]
    assert (await initiative.share(rig, DAY, None))[0] == "已发图文"
    assert rig.moments.list_posts()[0]["images"] == ["snapshot"]


async def test_free_reading_and_topic_overlap(rig):  # noqa: F811
    now = at(12, 25)
    rig.settings.schedule_reading_cooldown_hours = 8
    assert rig.settings.schedule_reading_daily_max == 4
    await article(rig, now - timedelta(minutes=17), "autonomous")
    assert not learning._browse_block(rig.memory, now)
    assert learning._browse_block(rig.memory, now - timedelta(minutes=3))
    assert learning.repeated_topic(rig.memory, "杯壁 手感", now)
    assert learning.repeated_topic(rig.memory, "杯壁导热", now + timedelta(hours=45))
    assert not learning.repeated_topic(rig.memory, "杯壁导热", now + timedelta(hours=49))
    assert not learning.repeated_topic(rig.memory, "花盆底部积水", now)


async def test_article_precedes_slow_note(rig, monkeypatch):  # noqa: F811
    async def research(stack, topic, url, now, **kwargs):
        assert kwargs["summarize"] is False and kwargs["origin"] == "autonomous"
        return await article(rig, now, kwargs["origin"], topic)

    async def note(*args, **kwargs):
        assert rig.memory.db.scalar("SELECT COUNT(*) FROM life_events WHERE kind='reading_found'") == 1
        assert kwargs["timeout"] >= 30
        raise TimeoutError

    monkeypatch.setattr(learning, "research", research)
    rig.models.chat.side_effect = note
    result = await learning.autonomous_read(rig.memory, rig.memory.role_snapshot(), "陶瓷杯", glance=False)
    assert result["ok"] and result["reading"]["original_text"]
    assert learning.reading_activity(rig.memory, DAY)[0] == 1
    assert rig.models.chat.await_count == 1


async def test_privacy_only_at_local_gate(rig, monkeypatch):  # noqa: F811
    query = "那家书店靠窗的座位要留给我"
    user(rig.memory, query, DAY)
    browse = AsyncMock()
    monkeypatch.setattr(learning, "autonomous_read", browse)
    rig.models.chat.return_value = response(action="full", query=query)
    status, _ = await initiative.explore(rig, DAY, rig.memory.role_snapshot(), None)
    assert status == "略过" and not browse.await_count
    assert query not in str(rig.models.chat.await_args)


async def test_window_backoff_and_effect_fence(rig, monkeypatch):  # noqa: F811
    enable(rig)
    slot = dict(key="window", kind="read", start=DAY.timestamp(), end=DAY.timestamp() + 3600)
    monkeypatch.setattr(initiative, "schedule", lambda *_: [slot])
    role = SimpleNamespace(availability="free")

    async def explore(*args):
        if explore_mock.await_count == 2:
            initiative.mark_effect()
        return "失败", "模拟错误"

    explore_mock = AsyncMock(side_effect=explore)
    monkeypatch.setattr(initiative, "explore", explore_mock)
    for offset in (0, 1, 6, 20, 35):
        await initiative.tick(rig, DAY + timedelta(minutes=offset), role)
    saved = initiative._load(rig.memory)
    assert explore_mock.await_count == 2
    assert "window" in saved["effects"] and "window" in saved["done"] and not saved["claimed"]


async def test_single_scheduler_and_reading_does_not_reset_cooldown(rig, monkeypatch):  # noqa: F811
    enable(rig)
    monkeypatch.setattr(initiative, "schedule", lambda *_: [])
    add_event(rig, "personal_moment", "一片叶子", DAY)
    rig.models.chat.return_value = response(action="pass", next_minutes=1)
    assert await autonomy.check(rig) == "pass"
    options = json.loads(rig.models.chat.await_args.args[1][1]["content"])["options"]
    assert not any(action.startswith(("read_", "post_")) for action in options)
    add_event(rig, "reading_found", "读完了", DAY)
    assert await autonomy.check(rig, now=DAY + timedelta(minutes=2)) == "等待下次自主检定"
    rig.settings.schedule_free_moment_enabled = False
    await autonomy.check(rig, now=DAY + timedelta(minutes=18))
    assert rig.models.chat.await_count == 1


async def test_idle_evaluation_backoff_and_reset(chain_rig):  # noqa: F811
    stack, models, planner, _ = chain_rig
    now = NOW
    for count, minutes in enumerate((15, 30, 60, 90), 1):
        planner.clock.now = lambda current=now: current
        models.script.append(decision(False, "", next_at=now.isoformat()))
        await contact.run(planner, stack, "private:1", send=True)
        row = contact.snapshot(stack, "private:1")
        assert row["next_at"] == now.timestamp()
        now += timedelta(minutes=minutes)
        assert row["next_evaluation_at"] == now.timestamp()
        await contact.run(planner, stack, "private:1", send=True)
        assert len(models.calls) == count
    contact.answered(stack, "private:1", now, 0)
    assert contact.snapshot(stack, "private:1")["idle_checks"] == 0


async def test_care_four_spaced_rounds_and_reply(chain_rig):  # noqa: F811
    stack, models, planner, sender = chain_rig
    key = "private:1"
    now = NOW
    stack.db.set_meta(f"care-policy:{stack.world_id}", "extended")
    user(stack, "我今天压力好大，真的很难过", now)
    contact.answered(stack, key, now, 0)
    for count, (minutes, line) in enumerate(zip((30, 45, 60, 90), (
            "要是累了，先歇会儿。", "小苗今天冒了片叶子。", "不想说话也行。我在。", "晚饭记得吃一点。"), strict=True), 1):
        now += timedelta(minutes=minutes)
        planner.clock.now = lambda current=now: current - timedelta(seconds=1)
        assert not (await contact.run(planner, stack, key, send=True, force=True, source="window")).sent
        planner.clock.now = lambda current=now: current
        models.script.append(decision(text=line, next_at=(now + timedelta(hours=3)).isoformat()))
        assert (await contact.run(planner, stack, key, send=True)).sent
        assert contact.snapshot(stack, key)["low_mood_care_count"] == count
    assert "不机械重复" in models.calls[0][0]["content"]
    # 4 轮加速关心后不再永久程序阻断，交还自然联系节奏（至少间隔 2 小时后按模型 next_at 继续）
    planner.clock.now = lambda: now + timedelta(hours=2)
    assert not (await contact.run(planner, stack, key, send=True)).sent
    planner.clock.now = lambda: now + timedelta(hours=3)
    models.script.append(decision(text="睡前喝点温水吧。", next_at=(now + timedelta(hours=6)).isoformat()))
    assert (await contact.run(planner, stack, key, send=True)).sent
    assert len(sender.sent) == 5
    user(stack, "好多了", now + timedelta(hours=3, minutes=5))
    contact.answered(stack, key, now + timedelta(hours=3, minutes=5), 0)
    assert contact.snapshot(stack, key)["low_mood_care_count"] == 0
    assert contact.care_state(stack, key, {}, now + timedelta(hours=3, minutes=5)) == (False, "")


@pytest.mark.parametrize("stop", ["我想一个人静静", "先别发了", "别打扰我", "不要再联系我"])
async def test_refusal_cools_down_then_returns_gently(chain_rig, stop):  # noqa: F811
    stack, models, planner, sender = chain_rig
    key = "private:1"
    said_at = NOW - timedelta(hours=2)
    user(stack, "我很难过，" + stop, said_at)
    # 明确拒绝后先给足平复时间（前 3 小时不打扰自动联系）
    for source in ("", "window", "scheduled"):
        assert not (await contact.run(planner, stack, key, send=True, force=True, source=source)).sent
    assert not sender.sent and not models.calls
    # 超过 3 小时平复期后，允许她像真人一样轻手轻脚再来看看（如果她觉得还太早，也可自己决定再等等）
    after_cooling = said_at + timedelta(hours=3, minutes=5)
    planner.clock.now = lambda: after_cooling
    models.script.append(decision(False, "", next_at=(after_cooling + timedelta(hours=2)).isoformat()))
    assert not (await contact.run(planner, stack, key, send=True)).sent
    assert "平复心情" not in models.calls[-1][0]["content"]
    assert "想一个人静静" in models.calls[-1][0]["content"]
    # 自己决定再等 2 小时时，中途不提前打扰
    planner.clock.now = lambda: after_cooling + timedelta(minutes=30)
    assert not (await contact.run(planner, stack, key, send=True)).sent
    assert len(models.calls) == 1
    # 到点后自然轻声关心
    later = after_cooling + timedelta(hours=2)
    planner.clock.now = lambda: later
    models.script.append(decision(text="……好一点了吗。不想说也没关系。", next_at=(later + timedelta(hours=4)).isoformat()))
    assert (await contact.run(planner, stack, key, send=True)).sent
    assert len(sender.sent) == 1


async def test_care_sleep_and_repetition(chain_rig):  # noqa: F811
    stack, models, planner, sender = chain_rig
    stack.db.set_meta(f"care-policy:{stack.world_id}", "extended")
    user(stack, "我好难过", NOW - timedelta(hours=1))
    models.script.extend([decision(text="你还好吗？"), decision(text="今天好些了吗？")])
    assert (await contact.run(planner, stack, "private:1", send=True)).sent
    planner.clock.now = lambda: NOW + timedelta(minutes=46)
    assert not (await contact.run(planner, stack, "private:1", send=True)).sent
    planner.clock.now = lambda: NOW + timedelta(hours=11)
    assert not (await contact.run(planner, stack, "private:1", send=True, force=True)).sent
    assert len(sender.sent) == 1 and len(models.calls) == 2


async def test_together_contact_app_only_then_departure(contact_runtime):  # noqa: F811
    ctx, _, model, time, due, link = contact_runtime
    time.now = due
    stack = ctx.memory
    state.update(stack, {"scene": "together", "location": "公寓", "scene_confirmed_at": due.isoformat(),
                         "scene_phase": stack.role_snapshot().key}, source="fixture", now=due)
    assert (await initiative.connect(ctx, due))[0] == "已联系"
    assert "当面说" in model.await_args.args[1][0]["content"]
    assert link.control.feed()[-1]["body"]["scene"] == "together"
    ctx.client.send_private_msg.assert_not_awaited()
    time.now = due + timedelta(hours=15, minutes=30)
    role = stack.role_snapshot()
    assert "月之森" in role.character.location and state.contact_scene(role, "private:100") == "remote"
    model.return_value = response(text="今天纸页有点潮。", contact=dict(send=True, next_at=(time.now + timedelta(hours=1)).isoformat()))
    assert (await initiative.connect(ctx, time.now))[0] == "已联系"
    assert link.control.feed()[-1]["body"]["scene"] == "remote"
    ctx.client.send_private_msg.assert_awaited_once()


@pytest.mark.parametrize("scene", ["together", "remote"])
@pytest.mark.parametrize("ok", [True, False])
async def test_media_context_is_sensory_and_failures_stay_grounded(tmp_path, scene, ok):
    pipe, _, sender = _pipeline(tmp_path, [])
    sender.client = object()
    pipe.settings.omni_shares_enabled = False
    pipe.asr = SimpleNamespace(transcribe_voice=AsyncMock(return_value=SimpleNamespace(ok=ok, text="蓝色的杯子")))
    pipe.vision = SimpleNamespace(describe_message=AsyncMock(return_value=[VisionResult(description="窗台" if ok else "")]))
    pipe.videos = SimpleNamespace(fetch_qq_video=AsyncMock(return_value="clip" if ok else None),
                                  summarize=AsyncMock(return_value=VideoSummary(ok=True, description="雨声")))
    msg = _message("[语音][视频]", images=[ImageRef(file="a")])
    msg.segments = [Segment("voice", {}), Segment("video", {})]
    msg.companion_meta["scene"] = scene
    text = await pipe._compose_user_content(msg)
    if scene == "together":
        assert all(word in text for word in ("当面", "现场听到", "一起看", "眼前"))
        assert "发来" not in text and "手机" not in text
    else:
        assert text.count("聊天软件") >= 3 and "语音消息" in text
    assert ("蓝色的杯子" in text) is ok and ("窗台" in text) is ok


async def test_free_continuation_once_even_without_regular_slot(rig, monkeypatch):  # noqa: F811
    enable(rig)
    monkeypatch.setattr(initiative, "schedule", lambda *_: [])
    explore = AsyncMock(return_value=("略过", "休息"))
    monkeypatch.setattr(initiative, "explore", explore)
    await article(rig, at(12), "autonomous")
    for minute in (14, 16, 20):
        rig.time.now = at(12, minute)
        await initiative.tick(rig, rig.time.now, rig.memory.role_snapshot())
    explore.assert_awaited_once()
    assert explore.await_args.args[1] == at(12, 16)


async def test_retry_ceiling_for_invalid_choices(rig, monkeypatch):  # noqa: F811
    enable(rig)
    slot = dict(key="invalid", kind="read", start=DAY.timestamp(), end=DAY.timestamp() + 3600)
    monkeypatch.setattr(initiative, "schedule", lambda *_: [slot])
    rig.models.chat.side_effect = [TimeoutError(), response(action="bad"), response(action="bad")]
    role = SimpleNamespace(availability="free", phase={}, character=rig.memory.role_snapshot().character)
    for minutes in (0, 2, 5, 11, 15, 30):
        await initiative.tick(rig, DAY + timedelta(minutes=minutes), role)
    assert rig.models.chat.await_count == 3
    saved = initiative._load(rig.memory)
    assert "invalid" in saved["done"] and not saved["effects"] and not saved["retry"]


async def test_pending_survives_quota_and_busy_phase(rig):  # noqa: F811
    await interrupt_picture(rig)
    service = rig.moments
    assert (await service.maybe_post_moment(DAY))["pending"]
    rig.settings.moments_daily_max = 1
    service._insert_post(DAY, "assistant", "一页。", [], "", source_kind="life")
    rig.time.now = at(12, 15)
    assert (await service.maybe_post_moment(rig.time.now))["pending"]
    assert service.pending_draft(rig.time.now)["picture"] == "paper"
    assert rig.image_gen.generate.await_count == 1


def test_no_mood_from_absence_or_third_person(chain_rig):  # noqa: F811
    stack, _, _, _ = chain_rig
    assert contact.care_state(stack, "private:1", {}, NOW) == (False, "")
    for text in ("我出门了", "我朋友很难过", "我不难过了"):
        user(stack, text, NOW - timedelta(hours=1))
        assert contact.care_state(stack, "private:1", {}, NOW) == (False, "")


async def test_contact_and_user_research_have_distinct_origins(rig, monkeypatch):  # noqa: F811
    from app.companion.runtime import execute

    research = AsyncMock(return_value={})
    monkeypatch.setattr("app.companion.web_research.research", research)
    for text, expected in (("", "contact_assist"), ("能查一下吗", "user_request")):
        await execute("research_web", {"query": "植物叶脉", "url": ""}, stack=rig.memory,
                      conversation="private:1", now=DAY, source="test", source_text=text)
        assert research.await_args.kwargs["origin"] == expected


@pytest.mark.parametrize("prior_effect", [True, False])
async def test_cancelled_delivery_preserves_only_prior_effects(rig, monkeypatch, prior_effect):  # noqa: F811
    enable(rig)
    slot = dict(key="cancel", kind="contact", start=DAY.timestamp(), end=DAY.timestamp() + 3600)
    monkeypatch.setattr(initiative, "schedule", lambda *_: [slot])

    async def connect(*args):
        if prior_effect:
            initiative.mark_effect()
        fence = initiative.mark_effect(tentative=True)
        initiative.cancel_unstarted(fence)
        return "改期", "对话抢占"

    monkeypatch.setattr(initiative, "connect", connect)
    await initiative.tick(rig, DAY, SimpleNamespace(availability="free"))
    saved = initiative._load(rig.memory)
    assert ("cancel" in saved["retry"]) is not prior_effect
    assert ("cancel" in saved["done"]) is prior_effect
