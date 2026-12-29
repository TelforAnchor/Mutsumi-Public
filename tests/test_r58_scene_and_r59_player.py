import asyncio
import hashlib
import sys
from datetime import timedelta
from types import SimpleNamespace as NS

import pytest
import test_belongings
import test_r35_companion_watch
from fastapi import HTTPException
from test_belongings import T, say
from test_r35_companion_watch import audio

from app.admin.watch_api import PlayCommand, PlayerReport, control_player, player_report
from app.companion import watch_audio
from app.companion.delivery import _watch_parts
from app.life import belongings as b
from app.llm.client import ChatResult

room = test_belongings.room
ctx = test_r35_companion_watch.ctx


def add(room, key, name, detail, spot, alias=""):
    return b.observe(room, room.role_snapshot(T), T,
                     b.Observation(name=name, detail=detail, spot=spot, alias=alias), key, origin="后台")


def test_disambiguation_and_same_visit(room):
    role = room.role_snapshot(T)
    add(room, "one", "白杯", "装着热水", "窗台", "小白")
    add(room, "two", "白杯", "温牛奶", "床头")
    add(room, "three", "钢笔", "", "桌上")
    assert not b.guard(room, role, "端起白杯", T, "main")
    assert all(x["ambiguous"] for x in b.relevant(room, role, "那个白杯", T))
    assert b.relevant(room, role, "装着热水的那个", T)[0]["spot"] == "窗台"
    assert b.relevant(room, role, "小白在哪", T)[0]["spot"] == "窗台"
    assert len(b.relevant(room, role, "床头那个杯子", T)) == 1
    role.key = "lunch"
    assert b.guard(room, role, "端起窗台上的白杯", T, "main")
    role.scene["binding"]["started_at"] = (T + timedelta(minutes=2)).isoformat()
    assert not b.guard(room, role, "端起窗台上的白杯", T + timedelta(minutes=3), "main")


def test_move_only_unambiguous_and_never_create_pronoun(room):
    say(room,"蓝杯放在桌上了")
    role = room.role_snapshot(T)
    change = dict(id=1, revision=1, name="蓝杯", quote="我把它放到窗边了", spot="窗边")
    now = T + timedelta(seconds=4)
    offered = b.relevant(room,role,change["quote"],now)
    change.update(id=offered[0]["id"], revision=offered[0]["revision"])
    b.accept(room,role,now,[change],offered,"m2",change["quote"],now)
    assert list(b.recent(room))[0]["spot"] == "窗边"
    add(room,"two","红杯","","柜里")
    assert all(x["ambiguous"] for x in b.relevant(room,role,change["quote"],now))
    b.after_reply(room,role,"把它放在桌上",now,"reply")
    assert len(list(b.recent(room))) == 2


def test_image_is_a_cue_not_an_object(room):
    role = room.role_snapshot(T)
    b.remember_scene(room,role,T,"我坐在窗边","桌上有一个红苹果",T,"main")
    assert not list(b.recent(room))
    assert "红苹果" in b.surroundings(room,role,T,"那张照片呢","main")
    assert "红苹果" not in b.surroundings(room,role,T,"今天怎样","main")
    assert "photo" not in b.view(room,T+timedelta(minutes=6))["situation"]
    assert "seat" in b.view(room,T+timedelta(minutes=6))["situation"]
    b.remember_scene(room,role,T,"我起身了","",T,"main")
    assert "seat" not in b.view(room,T)["situation"]
    role.scene["co_location"] = "月之森教室"
    assert not b.view(room,T)["situation"]
    assert not b.guard(room,role,"起身看灶上的小锅",T,"main")
    assert b.guard(room,role,"拿起笔",T,"main")


async def test_pause_control_waits_for_same_segment_ack(ctx):
    state = dict(id="c"*24,position=500,duration=3000,paused=False,volume=100)
    await player_report(ctx, PlayerReport(state=state))
    with pytest.raises(HTTPException):
        await control_player(ctx, PlayCommand(id="d"*24,op="pause"))
    task = asyncio.create_task(control_player(ctx,PlayCommand(id=state["id"],op="pause")))
    await asyncio.sleep(0)
    response = await player_report(ctx,PlayerReport(state=state))
    assert response["command"]["op"] == "pause"
    await player_report(ctx,PlayerReport(state=state,ack="unrelated",accepted=True))
    assert not task.done()
    await player_report(ctx,PlayerReport(state=dict(state,paused=True),ack=response["nonce"],accepted=True))
    assert (await task)["playback"]["paused"]
    ctx.watch.player_seen -= 10
    assert not ctx.watch.playback()


async def test_transfer_closes_device_and_revokes_queue(monkeypatch):
    player = watch_audio.VideoPlayer()
    ready = asyncio.Event()
    loop = asyncio.get_running_loop()
    def write(data, track, onset):
        track.position = 456
        track.duration = 900
        loop.call_soon_threadsafe(ready.set)
        assert track.wait(2)
    monkeypatch.setattr(watch_audio, "_write", write)
    player.enqueue(b"one")
    player.enqueue(b"two")
    await asyncio.wait_for(ready.wait(), 2)
    key = player.status()["id"]
    assert not player.command("expired","pause")
    assert player.command(key,"pause") and player.status()["paused"]
    assert player.command(key,"volume",35)
    assert player.command(key,"resume")
    assert await player.transfer(key,player.stop) == [
        dict(key=hashlib.sha256(b"one").hexdigest(),position=456),
        dict(key=hashlib.sha256(b"two").hexdigest(),position=0)]
    assert not await player.transfer(key,player.stop)
    assert not player.active


async def test_pcm_volume_and_timing(monkeypatch):
    chunks, first = [], []
    stream = NS(write=chunks.append,close=lambda:None)
    api = NS(open=lambda **opts:stream,terminate=lambda:None)
    monkeypatch.setitem(sys.modules,"pyaudiowpatch",NS(PyAudio=lambda:api,paInt16=8))
    player = watch_audio.VideoPlayer()
    player.volume = 50
    player.enqueue(audio(),first.append)
    await asyncio.gather(*player._tasks)
    assert not player.error and len(first) == 1
    assert int.from_bytes(chunks[0][:2],"little") == 2048
    assert len(b"".join(chunks)) == 32000
    assert len(_watch_parts("窗边有一只猫。它的尾巴在窗帘后面轻轻晃着。")) == 2
    assert len(_watch_parts("如果明天不下雨。那我们就一起去看看这个展览吧。")) == 1


async def test_quiet_reaction_no_message(ctx):
    ctx.settings.companion_watch_activity = "video"
    ctx.models.chat.return_value = ChatResult('{"should_speak":false,"silent_reaction":"surprised"}')
    await ctx.watch.tick(force=True)
    assert ctx.watch.reaction()["emotion"] == "surprised"
    assert ctx.watch.status()["observations"][0]["decision"] == "quiet"
    ctx.watch.clear()
    assert not ctx.watch.reaction()
