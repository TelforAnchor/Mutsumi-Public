from datetime import datetime
from types import SimpleNamespace

from test_companion_agent import Models, stack_for, tool

from app.companion.recollection import date_range, recollect
from app.companion.runtime import chat, execute
from app.llm.client import ChatResult
from app.memory.archive import write_raw_archive
from app.memory.retrieval import Retriever
from app.memory.stack import MemoryStack

NOW = datetime.fromisoformat("2026-12-10T16:00:00+08:00")
CONVERSATION = "private:1"


def memory(db, store, profile, state):
    stack = stack_for(db)
    stack.settings = SimpleNamespace(companion_memory_mode="hybrid")
    stack.store = store
    stack.retriever = Retriever(store, profile, state)
    stack.recall = MemoryStack.recall.__get__(stack)
    return stack


def episode(store, **kwargs):
    return store.add_episode(time_of_day="中午" if "午饭" in kwargs["title"] else "", **kwargs)


def test_calendar_resolves_specific_dates():
    assert tuple(map(str, date_range("上周三", NOW.date()))) == ("2026-12-02", "2026-12-02")
    assert tuple(map(str, date_range("上周六", NOW.date()))) == ("2026-12-05", "2026-12-05")
    assert tuple(map(str, date_range("上个月", NOW.date()))) == ("2026-11-01", "2026-11-30")
    assert date_range("2026-11-31", NOW.date()) is None


async def test_dates_preserve_the_event_and_ordinary_old_meals_can_fade(db, store, profile, state):
    stack = memory(db, store, profile, state)
    yesterday = episode(store, day="2026-12-09", title="午饭吃了荞麦面", summary="午饭吃了荞麦面，结账花了37元。")
    episode(store, day="2026-12-02", title="吃午饭", summary="中午吃了盖饭。", importance=.35)
    kfc = episode(store, day="2026-12-03", title="疯狂星期四", summary="午饭我们一起吃了肯德基的鸡翅。")
    episode(store, day="2026-12-04", title="计划下次疯狂星期四", summary="准备下次一起吃午饭。", importance=.9)
    pinned = episode(store, day="2026-11-29", title="吃南瓜", summary="午饭吃了南瓜", importance=.95)
    db.execute("UPDATE episodes SET pinned=1 WHERE id=?", (pinned,))

    async def find(text):
        return await recollect(stack, text, now=NOW, conversation=CONVERSATION)

    found = await find("昨天午饭吃了什么？")
    assert found.anchor_ids == [yesterday]
    assert "荞麦面" in found.prompt() and "37" not in found.prompt()
    assert (await find("上周三午饭吃了什么？")).refs == []
    assert (await find("上周四午饭吃了什么？")).anchor_ids == [kfc]
    assert (await find("上周五午饭吃了什么？")).refs == []
    assert not (await find("今天午饭吃什么？")).entries
    assert db.scalar("SELECT pinned FROM episodes WHERE id=?", (pinned,)) == 1


async def test_followup_uses_previous_event_and_opens_only_requested_depth(db, store, profile, state):
    stack = memory(db, store, profile, state)
    original = [SimpleNamespace(role="user", content="原票价格是148元。", id=1, iso=NOW.isoformat())]
    ref = write_raw_archive(db.path.parent, store.world_id, original, now=NOW)
    eid = episode(store, day="2026-12-05", title="音乐会", summary="听到第二首时灯光暗了下来。",
                  raw_archive_ref=ref, sensory="大提琴渐弱，窗上映出水光。")
    other = episode(store, day="2026-12-06", title="音乐节", summary="买了190元的票。")
    db.execute("INSERT INTO messages(world_id,conversation_id,role,content,iso,epoch,meta_json) VALUES(?,?,?,?,?,?,?)",
               (store.world_id, CONVERSATION, "assistant", "记得上周六的音乐会。",
                NOW.isoformat(), NOW.timestamp(), f'{{"memory_anchor_ids":[{eid}]}}'))
    found = await recollect(stack, "那场花了多少钱？", now=NOW, conversation=CONVERSATION)
    assert found.anchor_ids == [eid] and "190" not in found.prompt() and "148" not in found.prompt()
    assert other not in found.anchor_ids

    refs = {("episode", eid)}
    opts = dict(stack=stack, conversation=CONVERSATION, now=NOW, source="test", source_text="翻一下小票", memory_refs=refs)
    detail = await execute("read_memory", {"kind": "episode", "id": eid}, **opts)
    assert detail["sensory"] and "original_messages" not in detail
    casual = await execute("read_memory", {"kind": "episode", "id": eid, "original": True},
                           **{**opts, "source_text": "那场花了多少钱？"})
    assert casual["original_status"] == "explicit_request_required" and "original_messages" not in casual
    exact = await execute("read_memory", {"kind": "episode", "id": eid, "original": True}, **opts)
    assert exact["original_messages"][0]["content"] == original[0].content
    assert exact["detail_source"] == "original_record"

    models = Models([tool("read_memory", {"kind": "episode", "id": eid}), ChatResult(text="[PASS]")])
    diagnostics = found.diagnostic()
    await chat(models, [{"role": "system", "content": found.prompt()}], stack=stack,
               conversation=CONVERSATION, now=NOW, source_text="然后呢？",
               memory_diagnostics=diagnostics, memory_anchor_ids=found.anchor_ids)
    assert diagnostics["reads"] == [{"kind": "episode", "id": eid, "original": False, "original_rows": 0}]
    exact_models = Models([ChatResult(text="[PASS]")])
    exact_diagnostics = found.diagnostic()
    await chat(exact_models, [{"role": "system", "content": found.prompt()}], stack=stack,
               conversation=CONVERSATION, now=NOW, source_text="请翻一下小票。",
               memory_diagnostics=exact_diagnostics, memory_anchor_ids=found.anchor_ids)
    assert "148元" in exact_models.calls[0][0]["content"]
    assert exact_diagnostics["reads"][0]["original_rows"] == 1


async def test_tool_recalls_dated_zoo_without_the_pinned_old_photo(db, store, profile, state):
    stack = memory(db, store, profile, state)
    visit = episode(store, day="2026-11-21", title="一起逛动物园", summary="我们在动物园看了斑马。")
    photo = episode(store, day="2026-12-05", title="森林动物园的旧照", summary="他发来一张鸟停在树上的照片。")
    db.execute("UPDATE episodes SET pinned=1 WHERE id=?", (photo,))
    result = await execute("recall", {"query": "动物园 斑马"}, stack=stack, conversation=CONVERSATION,
                           now=NOW, source="test", source_text="上个月去动物园看到的那只斑马", read_only=True)
    assert result["refs"] == [{"kind": "episode", "id": visit}]


async def test_life_and_hybrid_share_a_calendar(db, store, profile, state):
    from app.companion.learning import _insert
    from app.life.director import recall_experiences

    stack = memory(db, store, profile, state)
    assert str(date_range("去年12月5日", NOW.date())[0]) == "2025-12-05"
    assert str(date_range("2024年2月29日", NOW.date())[0]) == "2024-02-29"
    assert tuple(map(str, date_range("上周末", NOW.date()))) == ("2026-12-05", "2026-12-06")
    for day, slot, note in [(9, "午餐", "午饭一块蛋糕，27元"), (9, "晚餐", "晚饭吃了米饭"), (8, "午餐", "午餐南瓜")]:
        _insert(db, f"meal:{stack.world_id}:2026-12-0{day}:{slot}", "meal_detail",
                NOW.replace(day=day, hour=12), note, {"world_id": stack.world_id})
    query = "昨天午饭吃了什么"
    assert recall_experiences(stack, NOW, query) == []
    assert recall_experiences(stack, NOW, "上周三午饭吃了什么") == []
    found = await recollect(stack, query, now=NOW, conversation=CONVERSATION)
    assert "一块蛋糕" in found.prompt()
    assert not any(x in found.prompt() for x in ("27", "米饭", "萝卜"))
    stack.settings.companion_memory_mode = "legacy"
    life = recall_experiences(stack, NOW, query)
    assert len(life) == 1 and "一块蛋糕" in life[0] and "27" not in life[0]


async def test_short_cues_keep_one_real_episode_without_generic_meal_bias(db, store, profile, state):
    stack = memory(db, store, profile, state)
    deer = episode(store, day="2026-11-28", title="在森林一起拍照", summary="森林的小鸟落在树上。", importance=.85)
    episode(store, day="2026-12-01", title="南瓜炖菜", summary="一起吃午饭，南瓜很甜。", importance=.95)
    result = await recollect(stack, "森林的小鸟", now=NOW, conversation=CONVERSATION)
    assert result.anchor_ids == [deer]
    assert not (await recollect(stack, "森林的小鸟", now=NOW, conversation=CONVERSATION, recent_ids=[deer])).entries
    assert not (await recollect(stack, "午饭呢", now=NOW, conversation=CONVERSATION)).entries
    assert tuple(map(str, date_range("去年十月三十一日", NOW.date()))) == ("2025-10-31",) * 2
    assert date_range("那年十月三十一日", NOW.date()) is None


async def test_discourse_marker_does_not_force_old_subject(db, store, profile, state):
    stack = memory(db, store, profile, state)
    photo = episode(store, day="2026-12-03", title="老照片", summary="一只小鸟靠近了。")
    concert = episode(store, day="2026-12-05", title="音乐会", summary="乐团多演了一曲。")
    async def ask(text):
        return await recollect(stack, text, now=NOW, conversation=CONVERSATION, anchors=[photo])
    assert (await ask("后来呢")).anchor_ids == [photo]
    assert (await ask("后来那场音乐会呢")).anchor_ids == [concert]
    assert not (await ask("后来中午吃什么")).entries


async def test_recent_secondary_anchor_and_preview_are_read_only(db, store, profile, state):
    from app.admin.memory_api import debug_recall
    from app.companion.autonomy import recent_associations
    stack = memory(db, store, profile, state)
    eid = episode(store, day="2026-12-05", title="看小鸟", summary="在森林的小鸟停在枝头。")
    db.execute("INSERT INTO messages(world_id,conversation_id,role,content,iso,epoch,meta_json) VALUES(?,?,?,?,?,?,?)",
               (store.world_id, CONVERSATION, "assistant", "记得。", NOW.isoformat(), NOW.timestamp(),
                f'{{"association_id":999,"memory_anchor_ids":[999,{eid}]}}'))
    assert recent_associations(stack, CONVERSATION)[0] == {999, eid}
    ctx = SimpleNamespace(memory=stack, settings=stack.settings, clock=SimpleNamespace(now=lambda: NOW),
                          access=SimpleNamespace(owner=lambda: SimpleNamespace(key=CONVERSATION)))
    before = dict(db.query_one("SELECT * FROM episodes WHERE id=?", (eid,)))
    for mode in ("hybrid", "deliberate"):
        result = await debug_recall(ctx, {"query": "森林的小鸟", "mode": mode}, "")
        assert bool(result["debug"]["refs"]) == (mode == "deliberate")
    assert before == dict(db.query_one("SELECT * FROM episodes WHERE id=?", (eid,)))
