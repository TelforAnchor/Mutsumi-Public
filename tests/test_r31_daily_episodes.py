"""R31 offline tests using the real director, timeline, publication and reply gates."""
import asyncio
import json
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import test_phase3_director_autonomy as base
from test_companion_agent import Models, tool
from test_phase3_director_autonomy import DAY, add_event, at, response
from test_pipeline import FakeSender, _message

from app.admin.life_templates_api import day_plan
from app.companion import autonomy, runtime, web_research
from app.life import director, episodes
from app.life.adaptive import model_view
from app.life.templates import plan_revision, update_today
from app.life.timeline import settle
from app.llm.context import daily_context
from app.llm.pipeline import DialogPipeline

rig = base.rig
DETAIL = "园艺部学妹带来一盆薄荷，旧盆底下已经钻出几条根。睦找了两个空花盆，较大的缺了托盘，先把尺寸记在标签上，明天再选。"
CUE = "窗台上两只空花盆和写着尺寸的薄荷标签"
UPDATE = dict(id="mint", title="薄荷换盆", domain="garden", premise="薄荷的根钻出盆底",
              current_beat="记下了两个盆的尺寸", open_thread="大盆缺托盘")
MUSIC = "海铃指出副歌前空了半拍。睦和海铃一起核对六线谱，发现休止符被橡皮擦掉了，先补上记号，等下次合奏再确认。"


def highlight(pid="lunch", **changes):
    return dict(phase_id=pid, highlight=True, detail=DETAIL, photo_worthy=True,
                photo_cue=CUE, episode_id="mint") | changes


def phase(plan, pid):
    return next(p for p in plan["phases"] if p["phase_id"] == pid)


@pytest.mark.parametrize("text", [
    "店员说他带来了两盒琴弦", "祥子在群里发消息临时调整排练", "和海铃一起改谱", "同学做好了便当，我们一起吃午饭", "园艺部学妹带来一盆薄荷",
    "乐队群发来消息调整排练时间", "店员递来找零，他又拿来一包琴弦", "老师回复了问题",
    "母亲美奈美寄来包裹，阿隆留了消息", "初华、祥子、若麦一起在排练室等", "其他吉他手的迷你调音器",
])
def test_npcs_are_allowed(text):
    assert not director._private_text(text, set())


@pytest.mark.parametrize("text", [
    "他送来了一盒饭", "他到了校门口来接睦", "和他见面", "他答应来送饭", "回复了他的私信", "用户到场", "男友来接我", "与你赴约", "和你同吃", "两个人一起去书店", "来找我", "一起吃饭",
    "我们俩见面", "给你发消息", "给他发了条消息", "发微信", "发QQ", "回私信", "发朋友圈", "发动态",
    "今晚兑现约定", "在琴行告白", "刚喝了罗宋汤", "乐队解散",
])
def test_private_and_pending(text):
    assert director._private_text(text, {"罗宋汤"})


async def test_seasonal_limits_and_both_ttls(rig, monkeypatch):
    rig.settings.life_seasonal_search_enabled = True
    research = AsyncMock(side_effect=[{"pages": [{"extract": "东京山茶"}]}, TimeoutError(), {}])
    monkeypatch.setattr(web_research, "research", research)
    with patch.object(asyncio, "timeout", wraps=asyncio.timeout) as timeout:
        seed = await director.seasonal_seed(rig, DAY)
        timeout.assert_called_once_with(25)
    assert director._CLAIM_TIMEOUT == 260 and research.await_args.kwargs["timeout"] == 22
    assert all(w in research.await_args.args[1] for w in ("世田谷", "花草", "便利店"))
    assert await director.seasonal_seed(rig, DAY + timedelta(hours=17, minutes=59)) == seed
    assert not await director.seasonal_seed(rig, DAY + timedelta(hours=18))
    assert not await director.seasonal_seed(rig, DAY + timedelta(hours=18, minutes=59))
    assert research.await_count == 2
    assert not await director.seasonal_seed(rig, DAY + timedelta(hours=19))
    assert research.await_count == 3


async def test_spotlight_realization_publication_and_timeline(rig):
    stack = rig.memory
    reading_id = stack.db.execute(
        "INSERT INTO companion_readings(world_id,query,at,content) VALUES(?,?,?,?)",
        (stack.world_id, "薄荷", DAY.timestamp() - 3600, json.dumps({"mutsumi_note": "要检查根系"}))).lastrowid
    add_event(rig, "reading_found", "薄荷换盆", DAY - timedelta(hours=1), reading_id=reading_id)
    rig.models.chat.return_value = response(phases=[
        highlight("late_morning", detail="垂眸凝视，指尖轻颤，叶脉上的薄汽浮着光晕。" * 3),
        highlight(), dict(phase_id="afternoon", highlight=False, detail="下午在教室连上数学和国语课"),
        highlight("rehearsal", detail=MUSIC, episode_id="", photo_cue="铅笔补好休止符的六线谱"),
        highlight("night"),
    ], episode_updates=[UPDATE])
    plan = await director.draft_day(rig)
    facts = json.loads(rig.models.chat.await_args.args[1][1]["content"])
    assert "根系" in facts["reading_found"][0]["note"]
    assert len(director._CATEGORIES) >= 14 and "手工装订" in director.categories("装订", "手工装订")
    assert [p["phase_id"] for p in plan["phases"] if p.get("highlight")] == ["lunch", "rehearsal"]
    assert not phase(plan, "late_morning").get("director_detail")
    assert 10 <= len(phase(plan, "afternoon")["director_detail"]) <= 28
    assert not episodes.ongoing(stack, DAY)
    assert CUE not in str(model_view(plan, DAY))
    assert DETAIL not in daily_context(stack, stack.role_snapshot(DAY))
    rig.time.now = at(13, 10)
    role, _ = settle(stack, rig.time.now)
    assert DETAIL in daily_context(stack, role) and MUSIC not in daily_context(stack, role)
    [item] = episodes.ongoing(stack, rig.time.now)
    event = item["last_event_id"]
    [material] = rig.moments.autonomy_material(rig.time.now)["life"]
    assert material["highlight"] is True and material["photo_cue"] == CUE
    assert material["id"] == event and material["episode_id"] == "mint"
    assert "episode_update" not in stack.db.scalar(
        "SELECT details_json FROM life_events WHERE kind='schedule_started' AND event_key LIKE '%:lunch:started'")
    generate = AsyncMock(return_value={"ok": True, "picture_key": "test"})
    rig.image_gen = SimpleNamespace(usage_today=lambda _: {"canAutoGenerate": True}, generate=generate)
    caption = "大花盆还差一个白色托盘。"
    rig.models.chat.return_value = response(text=caption, event_id=event, image_idea="无关镜头")
    autonomy.remember_life_detail(stack, rig.time.now, "lunch", "缺的是白色托盘")
    rig.gateway.busy = True
    pending = await rig.moments.maybe_post_moment(rig.time.now, kind="life", mode="image", event_id=event)
    assert pending.get("pending") and stack.db.scalar("SELECT COUNT(*) FROM life_events WHERE kind='life_detail'") == 1
    facts = json.loads(rig.models.chat.await_args.args[1][1]["content"])
    assert facts["recent_events"][0]["expanded_details"] == ["缺的是白色托盘"]
    assert generate.await_args.args[0] == CUE and "发生时间" in generate.await_args.kwargs["scene_context"]
    rig.gateway.busy = False
    rig.time.now = at(20, 30)
    post = await rig.moments.maybe_post_moment(rig.time.now, mode="resume")
    assert post["ok"]
    view = await day_plan(rig, world="", date_text="")
    assert view["daily_episodes"][0]["current_beat"] == UPDATE["current_beat"]
    lunch = next(p for p in view["timeline"] if p["id"] == "lunch")
    assert lunch["highlight"] and lunch["photo_cue"] == CUE and lunch["episode_id"] == "mint"
    assert lunch["expanded_details"] == ["缺的是白色托盘", caption]
    assert caption in daily_context(stack, stack.role_snapshot(rig.time.now))
    assert stack.db.scalar("SELECT json_extract(details_json,'$.event_id') FROM life_events "
                           "WHERE kind='life_detail' AND json_extract(details_json,'$.source')='moment_posted'") == event


async def test_cross_day_influence_and_fade(rig):
    stack = rig.memory
    rig.models.chat.return_value = response(phases=[highlight()], episode_updates=[UPDATE])
    await director.draft_day(rig)
    settle(stack, at(14))
    msg = stack.store.add_message("private:100", "user", "薄荷换盆建议用大一号的盆，私人备注不外传")
    stack.db.execute("UPDATE messages SET epoch=? WHERE id=?", (at(20).timestamp(), msg))
    rig.time.now = DAY + timedelta(days=1)
    progress = "找到了大盆配套的托盘"
    rig.models.chat.return_value = response(
        phases=[highlight(detail="学妹在器材柜里找到了大盆配套的托盘，边沿有一道裂纹。睦先倒水试了十分钟，没有漏，决定换到大盆里。"),
                highlight("evening", detail=MUSIC, episode_id="bar")],
        episode_updates=[dict(id="mint", current_beat=progress, open_thread="准备换盆"),
                         dict(id="bar", domain="music", title="副歌的空拍", premise="谱面少了记号")])
    await director.draft_day(rig)
    facts = json.loads(rig.models.chat.await_args.args[1][1]["content"])
    [before] = facts["daily_episodes"]
    assert before["days_active"] == 2 and "大一号" in before["user_influence"]
    assert before["current_beat"] == UPDATE["current_beat"] and "私人备注" not in str(facts)
    assert episodes.ongoing(stack, rig.time.now) == [before]
    settle(stack, rig.time.now.replace(hour=22))
    mint, bar = episodes.ongoing(stack, rig.time.now)
    assert mint["current_beat"] == progress and bar["domain"] == "music"
    assert mint["last_event_id"] != before["last_event_id"]
    assert [r["id"] for r in episodes.sync_user_influence(stack, DAY + timedelta(days=5))] == ["bar"]
    assert any(r["status"] == "faded" for r in json.loads(stack.db.get_meta(f"life:daily_episodes:{stack.world_id}")))


async def test_interruption_never_advances_and_pending_object_in_cue_is_rejected(rig):
    stack = rig.memory
    mid = stack.store.add_message("private:100", "user", "今晚给你做罗宋汤。")
    stack.db.execute("UPDATE messages SET epoch=? WHERE id=?", (DAY.timestamp(), mid))
    rig.models.chat.return_value = response(
        phases=[highlight(), highlight("night", photo_cue="桌上一碗刚做好了的罗宋汤")], episode_updates=[UPDATE])
    plan = await director.draft_day(rig)
    assert not phase(plan, "night").get("director_detail")
    lunch = phase(plan, "lunch")
    assert lunch["episode_update"]
    assert not director.realize(stack, "schedule:2026-12-08:test:lunch", lunch, at(13), DAY)
    assert not director.realize(stack, "schedule:2026-12-08:test:lunch", dict(lunch, interrupted=True), at(13), at(14))
    assert not episodes.ongoing(stack, at(14))


async def test_receipt_dates_dedup_and_context(rig):
    stack = rig.memory
    settle(stack, DAY)
    detail = "老师把练习题换成了第七页"
    receipt = autonomy.remember_life_detail(stack, DAY, "first", detail)
    assert autonomy.remember_life_detail(stack, DAY, "first", detail + "。") == receipt
    for pid, body in [("night", detail), ("nonexistent", detail), ("first", "和你一起吃饭"),
                      ("2026-11-11/first", detail), ("2026-12-09/first", detail)]:
        with pytest.raises(ValueError):
            autonomy.remember_life_detail(stack, DAY, pid, body)
    assert detail in daily_context(stack, stack.role_snapshot(DAY))
    rig.time.now = DAY + timedelta(days=1)
    autonomy.remember_life_detail(stack, rig.time.now, "2026-12-08/first", "只做了第一题")
    assert "2026-12-08/first" in daily_context(stack, stack.role_snapshot(rig.time.now))
    view = await day_plan(rig, world="", date_text="2026-12-08")
    assert next(p for p in view["timeline"] if p["id"] == "first")["expanded_details"] == [detail, "只做了第一题"]
    assert all(not p["expanded_details"] for p in (await day_plan(rig, world="", date_text=""))["timeline"])


@pytest.mark.parametrize(("allow", "spoken", "count"), [
    (True, "换成了第七页。", 1), (False, "换成了第七页。", 0), (True, "还在上课。", 0), (True, "[PASS]", 0),
])
async def test_pipeline_confirms_only_delivered_tool_quotes(rig, allow, spoken, count):
    args = {"phase_id": "first", "detail": "换成了第七页"}
    models = Models([tool("remember_life_detail", args), response(text=spoken)])
    models.is_available = lambda slot: slot == 'chat'
    rig.settings.companion_memory_mode = "ondemand"
    pipeline = DialogPipeline(settings=rig.settings, clock=rig.clock, persona=rig.persona,
                              models=models, sender=FakeSender(allow=allow), memory=rig.memory)
    await pipeline.handle(_message("练习题换成哪页了？"))
    assert len(models.calls) == 2 and "pending_delivery" in models.calls[1][-1]["content"]
    assert "日常纲要" in models.calls[0][0]["content"]
    assert rig.memory.db.scalar("SELECT COUNT(*) FROM life_events WHERE kind='life_detail'") == count


async def test_read_only_and_cancelled_tools(rig):
    args = {"phase_id": "first", "detail": "换成了第七页"}
    options = dict(stack=rig.memory, now=DAY, source_text="哪页", conversation="private:100", pending_details=[])
    with pytest.raises(ValueError, match="只读"):
        await runtime.execute("remember_life_detail", args, **options, source="test", read_only=True)
    models = Models([])
    models.chat = AsyncMock(side_effect=[tool("remember_life_detail", args), asyncio.CancelledError()])
    with pytest.raises(asyncio.CancelledError):
        await runtime.chat(models, [{"role": "system", "content": "测试"}], **options)
    assert options["pending_details"]
    assert not rig.memory.db.scalar("SELECT 1 FROM life_events WHERE kind='life_detail'")


async def test_manual_replacement_discards_old_outcome(rig):
    rig.models.chat.return_value = response(phases=[highlight()], episode_updates=[UPDATE])
    plan = await director.draft_day(rig)
    changed = [dict(p, event="午休在图书馆还书") if p["phase_id"] == "lunch" else p for p in plan["phases"]]
    updated = update_today(rig.memory.db, changed, plan_revision(plan), DAY)
    lunch = phase(updated, "lunch")
    assert not {"episode_update", "photo_cue", "director_detail"} & lunch.keys()
    settle(rig.memory, at(14))
    assert not episodes.ongoing(rig.memory, at(14))
    assert not rig.moments.life_candidates(at(14))


async def test_one_new_thread_per_day_and_only_settled_closure(rig):
    music = dict(id="bar", domain="music", title="副歌的空拍", premise="休止符被擦掉")
    rig.models.chat.return_value = response(
        phases=[highlight(), highlight("rehearsal", detail=MUSIC, episode_id="bar")],
        episode_updates=[UPDATE, music])
    first = await director.draft_day(rig)
    assert not phase(first, "rehearsal")["episode_id"]
    settle(rig.memory, at(22))
    [mint] = episodes.ongoing(rig.memory, at(22))
    assert mint["id"] == "mint"
    rig.time.now += timedelta(days=1)
    rig.models.chat.return_value = response(
        phases=[highlight(), highlight("evening", detail=MUSIC, episode_id="bar")],
        episode_updates=[dict(id="mint", status="done", current_beat="换好新盆"), music])
    await director.draft_day(rig)
    assert episodes.ongoing(rig.memory, rig.time.now)[0]["id"] == "mint"
    settle(rig.memory, rig.time.now.replace(hour=22))
    [bar] = episodes.ongoing(rig.memory, rig.time.now.replace(hour=22))
    assert bar["id"] == "bar"
    assert any(row["status"] == "done" for row in json.loads(
        rig.memory.db.get_meta(f"life:daily_episodes:{rig.memory.world_id}")))
