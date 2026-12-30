"""Shared watching is supported by evidence, never by an enabled switch."""
from datetime import timedelta
from types import SimpleNamespace
import json

import pytest
import test_phase3_director_autonomy as life
from app.companion.viewing_history import replay
from app.admin.watch_api import viewing_history

rig = life.rig
NOW = life.DAY.replace(hour=22,minute=10,second=0)
KEY = "private:1"


def plan(stack, age, day_type="上学日"):
    day = (NOW-timedelta(days=age)).date().isoformat()
    stack.db.execute("INSERT OR REPLACE INTO life_day_plans(world_id,date,template_id,seed,plan_json,created_at,updated_at)"
                     " VALUES('default',?,'test','',?,'','')",
                     (day,json.dumps({"conditions":{"date_type":day_type}})))
    return NOW.replace(hour=20, minute=0)-timedelta(days=age)


def sample(stack, when, words="", conv=KEY, **meta):
    delivery = dict(source="companion_watch",activity="video",delivery_status="confirmed",observed_at=when.isoformat())
    mid = stack.record_message(conv, "user" if words else "assistant", words or "嗯。",meta={} if words else delivery|meta)
    stack.db.execute("UPDATE messages SET epoch=? WHERE id=?",(when.timestamp(),mid))


def history(stack):
    for age in (1,3,6):
        when = plan(stack, age)
        sample(stack,when)
        sample(stack,when+timedelta(minutes=1))
    sample(stack,plan(stack, 7, "休息日"))
    sample(stack,plan(stack, 8),delivery_status="unknown")
    sample(stack,plan(stack, 9),partial=True)
    sample(stack,plan(stack,10),conv="private:2")
    sample(stack,plan(stack,11),activity="game")
    sample(stack,plan(stack,12),observed_at=NOW.isoformat())
    return plan(stack,0)


@pytest.mark.parametrize("words,changed", [
    ("今晚不一起看视频了",True),("今晚不一起看视频了，要加班",False),
    ("今晚不一起看视频了，明天吧",False),("今晚不看视频吗？",False),
    ("要是今晚不看视频",False),("今晚一起看视频",False)])
def test_watch_versus_unknown(rig, words, changed):
    s = rig.memory
    when = history(s)
    assert replay(s,KEY,NOW)["status"].startswith("今晚情况未知")
    sample(s,when,words)
    result = replay(s,KEY,NOW)
    assert result["seen"] == result["comparable"] == 3
    assert result["time"] == "20:00" and result["difference"] == changed
    assert not replay(s,KEY,when)["difference"]
    sample(s,when+timedelta(minutes=10),"今晚还是一起看吧")
    assert not replay(s,KEY,NOW)["difference"]
    sample(s,when+timedelta(minutes=11))
    assert "已有" in replay(s,KEY,NOW)["status"]


async def test_only_reading_no_writes(rig):
    s = rig.memory
    history(s)
    rig.time.now = NOW
    rig.access=SimpleNamespace(owner=lambda:SimpleNamespace(world_id=s.world_id,key=KEY))
    count = s.db.scalar("SELECT total_changes()")
    one = await viewing_history(rig)
    assert one == await viewing_history(rig)
    assert s.db.scalar("SELECT total_changes()") == count


def test_quiet_digest_requires_more_than_a_single_frame(rig):
    s = rig.memory
    for age in (1,2):
        when=plan(s,age)
        s.store.add_episode(day=when.date().isoformat(), time_of_day="20:30", source="companion_watch",
                            title="一起看视频", summary="安静观看", event_elements={"observations":age,"conversation_id":KEY})
    plan(s,0)
    result=replay(s,KEY,NOW)
    assert result["seen"] == 1 and not result["time"]



@pytest.mark.parametrize("follow_up", ["临时要加班", "明天再一起看吧", "还是一起看吧", "今天太累了"])
def test_cancel_then_explain_in_a_separate_message(rig, follow_up):
    s = rig.memory
    when = history(s)
    sample(s, when, "今晚不一起看视频了")
    sample(s, when + timedelta(minutes=1), follow_up)
    assert not replay(s, KEY, NOW)["difference"]
