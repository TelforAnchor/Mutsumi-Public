"""Evidence for the outstanding R92 review. No real conversations or services."""
import json
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.admin.journal_api import records
from app.companion import document_study, learning, state
from app.life.china_calendar import holiday_entry
from app.llm.client import ChatResult
from app.memory import experience
from app.memory.text import normalize
from app.qq.models import IncomingMessage
from app.shared_media import SharedMedia, render, work_title
from test_phase2_state_chain import at, rig  # noqa: F401

# ruff: noqa: F811


@pytest.mark.parametrize("year,periods,working", [
    (2026, "0101-0103 0215-0223 0404-0406 0501-0505 0619-0621 0925-0927 1001-1007",
     "0104 0214 0228 0509 0920 1010"),
    (2027, "0101-0103 0205-0213 0403-0405 0501-0505 0609-0609 0915-0915 1001-1007",
     "0131 0214 0508 0926 1009"),
])
def test_each_adjusted_day_before_school_breaks(year, periods, working):
    # State Council notices 2025 no. 7 and 2026 no. 10.
    ranges = [period.split("-") for period in periods.split()]
    day = date(year, 1, 1)
    while day.year == year:
        key = day.strftime("%m%d")
        expected = "上学日" if key in working.split() else None
        if any(start <= key <= end for start, end in ranges):
            expected = "节假日"
        assert holiday_entry(day).get("date_type") == expected, day
        day += timedelta(days=1)


async def test_wake_retains_online_origin_and_replies_in_current_scene(rig):
    now = rig.time.now = at(8, 8, 10)
    state.update(rig.stack, dict(web_override=dict(scene="together", locked=True, permanent=True,
                                                 location="家中")), source="web", now=now)
    message = IncomingMessage(600, 100, 200, "private", "醒来告诉我。", [], [], "用户",
                              int(at(8, 1, 12).timestamp()), companion_meta={"scene": "remote"})
    rig.models.chat.return_value = ChatResult(text=json.dumps({"reply_bubbles": ["醒了。"], "emotion": "calm"}))
    await rig.pipeline.handle(message, waking=True)
    assert not rig.pipeline.stats["errors"]
    assert message.companion_meta["received_scene"] == "remote"
    assert message.companion_meta["scene"] == "together"
    prompt = str(rig.models.chat.await_args.args[1])
    assert "聊天软件" in prompt and "01:12" in prompt
    meta = rig.stack.db.scalar("SELECT meta_json FROM messages WHERE role='assistant' ORDER BY id DESC LIMIT 1")
    assert json.loads(meta)["scene"] == "together"


async def test_document_clock_receipt_and_late_passage(rig):
    q = "第三次取样"
    source = ("前文。" * 2000 + q + "在薄暮进行。").encode()
    rig.models.chat.return_value = ChatResult(text="试验时间与光照有关。")
    for _ in range(2):
        await document_study.study(rig.stack, rig.models, source, "样本.txt", "receipt")
    rig.models.chat.assert_awaited_once()
    result = records(SimpleNamespace(memory=rig.stack), "readings", "样本", 0, 15)["items"]
    assert len(result) == 1
    assert result[0]["record"]["at"] == rig.time.now.isoformat()
    assert records(SimpleNamespace(memory=rig.stack), "readings", q, 0, 15)["items"] == result
    assert not records(SimpleNamespace(memory=rig.stack), "readings", "receipt", 0, 15)["items"]
    assert "document_readings" not in learning.notes(rig.stack, "receipt")
    match = learning.notes(rig.stack, q)
    line = match["document_readings"][0]["passages"][0]
    assert q in line["excerpt"] and len(line["excerpt"]) <= 1500
    assert line["understanding"] and not match["completed_role_experiences"]


async def test_length_is_measured_like_episode_storage():
    models = SimpleNamespace(chat=AsyncMock(return_value=ChatResult('{"sources":[1,2]}')))
    notes = [dict(id=8, note="有点担心。……现在安心了。")]
    summary = "他回家后把窗户关上了。晚上。"
    out = await experience.compose(models, summary, notes)
    assert out == "有点担心。"
    assert len(normalize(out)) < len(normalize(summary))
    assert not experience._bounded("……还没说。", 7)


@pytest.mark.parametrize("title", ["雨后的路（钢琴版）", "雨后的路 - Live", "雨后的路_翻唱版.flac",
                                   "雨后的路【现场】", "雨后的路 (Acoustic)"])
def test_version_clue_without_transferring_details(db, title):
    media = SharedMedia(SimpleNamespace(), db, None, "test")
    db.execute("INSERT INTO shared_media_notes VALUES (?,?,?,?,?,?)",
               ("test", "chat", 1, 0, "", json.dumps(dict(title="雨后的路", notes=[{"detail": "旧版开头有口琴"}]))))
    note = dict(title=title, kind="音频", scope="试听", notes=[dict(second=5, detail="钢琴渐强")],
                start=0, end=30, duration=30)
    assert not media.related(note, "other", "", 2, 0)
    note["related"] = media.related(note, "chat", "", 2, 0)
    lines = render(note, []).splitlines()
    assert any("钢琴渐强" in x for x in lines)
    assert [x for x in lines if "口琴" in x] == [lines[-1]]
    assert "仅作联想" in lines[-1] and "待确认" in lines[-1]


@pytest.mark.parametrize("label", ["第一乐章 Live", "Delivery", "Discover", "Part 2 Live", "第三幕 现场"])
def test_keep_movement_or_non_version_word(label):
    assert work_title(f"蓝色 ({label})") != work_title("蓝色")


async def test_only_change_location_without_renewing_lock(rig):
    from fastapi import HTTPException
    from app.admin.life_api import CompanionEdit, companion_scene

    ctx = SimpleNamespace(memory=rig.stack, clock=rig.clock)
    now = rig.time.now = at(7, 19, 0)
    def edit_place(place, policy):
        return CompanionEdit(scene="together", location=place, policy=policy, minutes=40,
                             revision=state.snapshot(rig.stack)["revision"])
    await companion_scene(ctx, edit_place("书店", "locked"))
    rig.time.now += timedelta(minutes=16, seconds=51)
    change = edit_place("家中", "keep")
    saved = await companion_scene(ctx, change)
    override = saved["web_override"]
    assert override["until"] == (now + timedelta(minutes=40)).isoformat()
    assert override["locked"] and override["co_location"] == "家中"
    with pytest.raises(HTTPException) as stale:
        await companion_scene(ctx, change)
    assert stale.value.status_code == 409
    expired = edit_place("旧地", "keep")
    rig.time.now = now + timedelta(minutes=40)
    with pytest.raises(HTTPException) as end:
        await companion_scene(ctx, expired)
    assert end.value.status_code == 409
    assert not rig.stack.role_snapshot().scene.get("locked")
    await companion_scene(ctx, edit_place("室内", "permanent"))
    assert state.snapshot(rig.stack)["web_override"]["permanent"]
    with pytest.raises(HTTPException):
        await companion_scene(ctx, edit_place("门外", "keep"))
