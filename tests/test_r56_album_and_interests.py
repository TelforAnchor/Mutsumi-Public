import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
import test_phase3_director_autonomy
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_phase3_director_autonomy import DAY, add_event, at, response

from app.admin import desk_api
from app.admin.api import get_context
from app.admin.life_api import InterestChange, edit_interest
from app.companion import album, autonomy, desk
from app.life import interests
from app.life.director import history

rig = test_phase3_director_autonomy.rig


def picture(stack, when=DAY, world=None, **meta):
    return stack.db.execute("""INSERT INTO messages(world_id,conversation_id,role,iso,epoch,content,meta_json)
                   VALUES (?, 'test', 'user', ?, ?, '桥边看到了雪', ?)""",
                   (world or stack.world_id, when.isoformat(), when.timestamp(),
                    json.dumps({"picture": "a"*64, **meta}))).lastrowid


def test_month_sources_and_marks(rig):
    s = rig.memory
    mid = picture(s, original="b"*64)
    picture(s, world="other")
    picture(s, visual={"type": "sticker"})
    picture(s, picture="../wrong")
    picture(s, DAY.replace(month=11))
    desk.keep_photo(s, 35, "一盏灯", "", DAY)
    rid = s.db.execute("""INSERT INTO episodes(world_id,day,title,summary,thoughts,created_at)
                     VALUES (?,?,'雪','看雪','有些意外',?)""",
                     (s.world_id, DAY.date().isoformat(), DAY.isoformat())).lastrowid
    s.db.execute("""INSERT INTO consolidation_batches(batch_id,world_id,source_ids,input_hash,episode_id,status)
                 VALUES ('batch',?,?,'hash',?,'complete')""", (s.world_id, json.dumps([mid]), rid))
    view = album.calendar(s, DAY)
    assert len(view["items"]) == 3
    photo = next(i for i in view["items"] if i["id"] == f"m{mid}")
    assert photo["memory"] == "雪" and photo["favorite"] and photo["kind"] == "合照"
    assert "b"*64 not in str(view)
    change = desk_api.AlbumChange(op="group", month="2026-12", id=photo["id"], group="冬游")
    album.annotate(s, DAY, change)
    with pytest.raises(ValueError):
        album.annotate(s, DAY, change)
    nov = album.calendar(s, DAY, "2026-11")["items"][0]
    album.annotate(s, DAY, desk_api.AlbumChange(op="group", month="2026-11", id=nov["id"], group="冬游"))
    assert album.calendar(s, DAY)["groups"]["冬游"] == ["2026-11", "2026-12"]
    assert s.db.scalar("SELECT summary FROM episodes WHERE id=?", (rid,)) == "看雪"


def test_calendar_api_and_private_reflection(rig):
    stack = rig.memory
    mid = picture(stack)
    app = FastAPI()
    app.include_router(desk_api.router)
    app.dependency_overrides[get_context] = lambda: rig
    c = TestClient(app)
    assert c.get("/api/desk/calendar?month=2026-13").status_code == 422
    assert c.get("/api/desk/calendar").json()["items"][0]["id"] == f"m{mid}"
    assert not album.options(stack, DAY+timedelta(minutes=5), "stranger")
    cue = album.options(stack, DAY+timedelta(minutes=5), "test")[0]
    assert cue["op"] == "album_keep" and "picture" not in cue
    assert album.remember(stack, DAY+timedelta(minutes=5), "test", cue, "很想再去")
    assert not album.options(stack, DAY+timedelta(days=3), "test")
    later = DAY + timedelta(days=10)
    recall = album.options(stack, later, "test")[0]
    assert recall["op"] == "album_recall" and "很想再去" not in str(recall)
    body = dict(op="hidden", id=cue["id"], enabled=True, month="2026-12", revision=1)
    assert c.put("/api/desk/calendar", json=body).status_code == 200
    assert c.put("/api/desk/calendar", json=body).status_code == 409
    assert not album.remember(stack, later, "test", recall, "旧内容")
    assert c.put("/api/desk/calendar", json=dict(op="enabled",enabled=False)).status_code == 200
    assert not c.get("/api/desk/calendar").json()["enabled"]


def test_audio_impression_never_returns_digest(rig):
    s = rig.memory
    s.db.execute("CREATE TABLE IF NOT EXISTS shared_media_notes(world,conversation,message_id,item,page,content)")
    note = dict(digest="secret", observed_at=DAY.timestamp(), title="小曲", notes=[dict(detail="末尾渐弱")])
    s.db.execute("INSERT INTO shared_media_notes VALUES(?, 'test', 1, 0, '', ?)", (s.world_id,json.dumps(note)))
    item = album.calendar(s, DAY)["items"][0]
    assert item["text"] == "末尾渐弱" and "secret" not in str(item)


async def test_real_decision_route_with_fake_model(rig):
    rig.settings.event_autonomy_enabled = rig.settings.initiative_enabled = True
    rig.settings.autonomy_album_enabled = True
    rig.time.now = next(at(h, 15) for h in (12, 18, 20, 21) if rig.memory.role_snapshot(at(h, 15)).availability == "free")
    mid = picture(rig.memory)
    rig.access = SimpleNamespace(owner=lambda: SimpleNamespace(key="test"))
    rig.models.chat.return_value = response(action="album_keep", album_id=f"m{mid}", reflection="想留住那点雪")
    assert await autonomy.check(rig) == "album_keep"
    assert album.annotations(rig.memory)[f"m{mid}"]["kept"]
    assert not rig.memory.db.scalar("SELECT count(*) FROM moments_posts")


async def test_study_is_not_progress_and_pause_wins(rig):
    s = rig.memory
    title = "窗边的薄荷"
    assert interests.apply(s, DAY, dict(op="start", title=title, why="想看它发芽"))
    now = DAY + timedelta(minutes=5)
    offered = interests.brief(s)
    rev = offered[0]["revision"]
    eid = add_event(rig, "reading_found", "窗边的薄荷怎么修剪", now, reading_id=1)
    assert interests.apply(s, now, dict(op="study", revision=rev, evidence_id=eid), offered=offered)
    g = interests.snapshot(s)[0]
    assert not g["result"] and "修剪" in g["research"] and g["motive"]
    assert "暂无结果" in interests.relevant(s, "窗边的薄荷呢")
    assert not interests.apply(s, now, dict(op="finished", revision=g["revision"], evidence_id=eid), offered=interests.brief(s))
    await edit_interest(rig, InterestChange(op="disable"), "")
    assert not interests.brief(s, planning=True)
    assert not interests.apply(s, now, dict(op="pause",revision=g["revision"]),offered=[g])
    await edit_interest(rig, InterestChange(op="enable"), "")
    await edit_interest(rig, InterestChange(op="pause",revision=g["revision"]), "")
    assert not interests.brief(s, history(s, now)[0])


def test_repeated_stalls_and_new_method(rig):
    s = rig.memory
    title = "纸船折法"
    assert interests.apply(s, DAY, dict(op="start",title=title))
    for i in range(2):
        now = DAY + timedelta(minutes=i+1)
        eid = add_event(rig, "practice_finished", "纸船折法还没弄懂", now, outcome="unchanged")
        assert interests.link_practice(s, now, eid, title, "unchanged", "用彩纸试试")
    assert not interests.brief(s, planning=True)
    offered = interests.brief(s)
    assert offered[0]["method_hint"]
    r = dict(op="redirect",revision=offered[0]["revision"],next="用彩纸试试")
    assert not interests.apply(s, now, r, offered=offered)
    assert interests.apply(s, now, dict(r,next="先用大张的方纸"),offered=offered)
    assert interests.brief(s, planning=True)[0]["stalls"] == 0
    assert len(interests.snapshot(s)[0]["history"]) == 4


def test_pause_needs_a_new_spark(rig):
    s = rig.memory
    assert interests.apply(s, DAY, dict(op="start",title="玻璃彩绘"))
    goals = interests.brief(s)
    assert interests.apply(s, DAY, dict(op="pause",revision=goals[0]["revision"]),offered=goals)
    now = DAY+timedelta(minutes=10)
    eid = add_event(rig, "reading_found", "玻璃彩绘配色", now, reading_id=2)
    offered = interests.brief(s, history(s,now)[0])
    resume = dict(op="resume",revision=offered[0]["revision"])
    assert not interests.apply(s, now, resume,offered=offered)
    assert interests.apply(s, now,dict(resume,evidence_id=eid),offered=offered)
    assert not interests.snapshot(s)[0]["result"]


def test_older_favorite_and_local_month_boundary(rig):
    s = rig.memory
    boundary = DAY.replace(day=1, hour=0, minute=3)
    mid = picture(s, boundary)
    album.annotate(s, DAY, desk_api.AlbumChange(op="favorite", id=f"m{mid}", enabled=True, month="2026-12"))
    for i in range(102):
        picture(s, DAY - timedelta(minutes=i))
    assert any(c["id"] == f"m{mid}" and c["op"] == "album_recall" for c in album.options(s, DAY, "test"))
    assert not album.calendar(s, DAY, "2026-11")["items"]
