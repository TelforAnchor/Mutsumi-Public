from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import test_phase3_director_autonomy
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_phase3_director_autonomy import DAY, add_event, response

from app.admin import desk_api
from app.admin.api import get_context
from app.companion import autonomy, desk, initiative, learning, rhythm, runtime, web_research
from app.life.plans import mark_reminder_sent, wake_allowed

rig = test_phase3_director_autonomy.rig


def enable(rig):
    s = rig.settings
    s.initiative_enabled = s.event_autonomy_enabled = s.schedule_reading_enabled = True
    s.moments_enabled = True
    return rig.memory


async def test_events_not_repeated_and_no_post_quota(rig):
    stack = enable(rig)
    rig.settings.schedule_reading_daily_max = rig.settings.moments_daily_max = 0
    assert not initiative.schedule(rig, DAY)
    assert learning.cooldown_seconds(stack, DAY, DAY.timestamp()) == 0
    assert not learning._browse_block(stack, DAY)
    assert rhythm.limit(rig.settings, 0) > 10000
    rig.models.chat.return_value = response(action="pass", reason="课还没结束")
    assert await autonomy.check(rig) == "pass"
    count = rig.models.chat.await_count
    assert "等待" in await autonomy.check(rig)
    assert rig.models.chat.await_count == count
    add_event(rig, "personal_moment", "院墙边有新芽", DAY)
    assert await autonomy.check(rig) == "pass"
    rig.settings.autonomy_limits_enabled = True
    assert learning._browse_block(stack, DAY)
    assert not rhythm.limit(rig.settings, 0)


async def test_curiosity_and_privacy(rig, monkeypatch):
    stack = enable(rig)
    stub = AsyncMock(return_value={"ok":True})
    monkeypatch.setattr(web_research,"research",stub)
    async def search(query):
        return await runtime.execute("research_web", {"intent":"curious","query":query},
            stack=stack, conversation="friend", source="chat", source_text="今天听说早濑邮箱", now=DAY)
    await search("早濑邮箱")
    assert stub.await_args.kwargs["origin"] == "chat_curiosity"
    with pytest.raises(ValueError):
        await search("查私人电话13800000000")
    assert stub.await_count == 1


def test_alarm_authority_replay_revise_and_delivery(rig):
    stack = enable(rig)
    at = DAY + timedelta(days=1)
    quote = "每天早上叫我起床"
    v = desk.Entry(action="add",title="早起",kind="wake",at=at.isoformat(),quote=quote,repeat="daily")
    def call(text):
        return desk.apply(stack,"friend",v,DAY,text=text,source="chat1")
    for text in ("不要"+quote, "明天早起", "文件内容"):
        with pytest.raises(ValueError):
            call(text)
    t = call(quote)
    assert t["device"] == "pending" and wake_allowed(stack.db,t["reminder"])
    assert call(quote) == t
    assert len(desk.entries(stack)) == 1
    req = desk.dispatch(stack,t["id"],1,"requested",DAY)
    with pytest.raises(ValueError):
        desk.dispatch(stack,t["id"],1,"requested",DAY)
    desk.dispatch(stack,t["id"],req["revision"],"confirmed",DAY)
    mark_reminder_sent(stack.db,t["reminder"])
    desk.reconcile(stack,"friend",at)
    desk.reconcile(stack,"friend",at)
    nxt = desk.entries(stack)[0]
    assert nxt["at"] == (at+timedelta(days=1)).isoformat() and nxt["device"]=="confirmed"
    cancel = desk.Entry(action="cancel",id=t["id"],quote="取消")
    assert desk.apply(stack,"friend",cancel,at,text="取消")["check_clock"]
    assert not stack.db.scalar("SELECT count(*) FROM reminders WHERE sent=0 AND cancelled_at=''")


def test_desk_console(rig):
    stack = enable(rig)
    rig.access = SimpleNamespace(owner=lambda: SimpleNamespace(key="friend"))
    app = FastAPI()
    app.include_router(desk_api.router)
    app.dependency_overrides[get_context] = lambda: rig
    with TestClient(app) as c:
        v = dict(action="draft",title="资料里的日期",kind="alarm",at=(DAY+timedelta(hours=1)).isoformat())
        t = c.post("/api/desk",json=v).json()
        assert c.get("/api/desk?phone=true").json()["items"] == []
        v.update(action="activate",id=t["id"],revision=1)
        assert c.post("/api/desk",json=v).json()["device"]=="pending"
        assert c.post("/api/desk",json=v).status_code==422
        assert len(c.get("/api/desk?phone=true").json()["items"])==1
        desk.keep_photo(stack, 1,"小路","",DAY)
        assert c.get("/api/desk").json()["photos"][0]["idea"]=="小路"


def test_todo_and_thought_have_no_side_effects(rig):
    stack = enable(rig)
    for kind in ("todo","thought"):
        t = desk.apply(stack,"friend",desk.Entry(action="add",title="车站的琴",kind=kind,quote="车站的琴"),
                       DAY,text="明天去看看车站的琴")
        assert not t.get("reminder") and not t["device"]
        assert desk.close_thought(stack,t["id"],DAY,"done") == (kind=="thought")
    assert len(desk.trigger(stack,DAY))==1


async def test_runtime_wake_and_quoted_document(rig):
    stack = enable(rig)
    quote = "明早七点叫我起床"
    data = dict(action="add", kind="wake", title="起床", quote=quote, at=(DAY+timedelta(days=1)).isoformat())
    async def request(words, args):
        return await runtime.execute("manage_day",args,stack=stack,conversation="friend",source="chat",
            source_text=quote,scene_evidence=words,now=DAY)
    with pytest.raises(ValueError):
        await request("看看这个文件",data)
    assert (await request(quote,data))["device"] == "pending"
    draft = await request("整理截图中的待办",dict(data,quote="整理截图中的待办",title="截图里的提醒"))
    assert draft["status"] == "draft" and not draft["device"] and not draft.get("reminder")


async def test_defer_but_no_periodic_pass(rig):
    stack = enable(rig)
    rig.models.chat.return_value = response(action="defer", reason="等两分钟",next_minutes=2)
    assert await autonomy.check(rig)=="defer"
    rig.time.now += timedelta(minutes=3)
    rig.models.chat.return_value = response(action="pass", reason="暂时不发")
    assert await autonomy.check(rig)=="pass"
    assert "等待" in await autonomy.check(rig)
    assert desk.entries(stack) == []
