"""Synthetic local-clock and delivery regressions."""

from datetime import datetime, time, timedelta, timezone
from types import SimpleNamespace as N
from zoneinfo import ZoneInfo

import pytest
from test_companion_multidevice_sync import web_client
from test_r35_companion_watch import application, latest
from test_r35_companion_watch import ctx as watch_context

from app.core.time_awareness import correct, facts, guard, guidance
from app.llm.client import ChatResult
from app.llm.finalize import voice_script
from app.llm.output import CharacterReply

ZONE = ZoneInfo("Asia/Shanghai")
AT = datetime(2026, 12, 14, 23, 1, 28, tzinfo=ZONE)
CLOCK = N(tz=ZONE, live_sleep_start=time(0), live_sleep_end=time(8))


@pytest.mark.parametrize(
    "hh,mm,claim,expected",
    [
        (22, 44, "还在看。快十二点了。", "还在看。十点四十四分了。"),
        (23, 1, "……十二点了。", "……十一点零一分了。"),
        (23, 23, "快十二点了。", "十一点二十三分了。"),
        (23, 48, "快十二点了。", "快十二点了。"),
        (23, 1, "十一点了。", "十一点了。"),
        (23, 1, "现在是00:01。", "现在23:01。"),
        (0, 0, "现在晚上十一点了。", "现在十二点了。"),
        (12, 0, "现在十二点了。", "现在十二点了。"),
        (13, 39, "现在一点半。", "现在一点三十九分。"),
        (23, 1, "十一点零一分了。", "十一点零一分了。"),
    ],
)
def test_local_claim(hh, mm, claim, expected):
    now = AT.replace(hour=hh, minute=mm)
    assert correct(claim, now) == expected
    assert correct(expected, now) == expected


@pytest.mark.parametrize(
    "line",
    [
        "明天十二点见。",
        "约好十二点了。",
        "昨晚快十二点了。",
        "她说，十二点了。",
        "字幕里是“十二点了。”",
        "快十二点了？",
        "看到 12:00 了。",
        "电影里已经十二点了。",
        "到家都十二点了。",
        "东京现在十二点了。",
        "好一点了。",
        "十二点之前睡吧。",
        "我记得那天，十二点了。",
        "到 12:00 就暂停。",
        "还差一点了。",
    ],
)
def test_preserve_source(line):
    assert correct(line, AT) == line


def test_guard_one_script():
    reply = CharacterReply(text="十二点了。", bubbles=["十二点了。"], text_ja="old", memory_note="old")
    guard(reply, AT, N(clock_report_guard=False))
    assert reply.text == "十二点了。"
    guard(reply, AT, N(clock_report_guard=True))
    assert voice_script(reply, full=True) == reply.text == reply.bubbles[0] == "十一点零一分了。"
    assert not reply.memory_note and not reply.text_ja
    assert reply.warnings == ["clock_report_corrected"]
    quoted = CharacterReply(text="他说。\n十二点了。", bubbles=["他说。", "十二点了。"])
    guard(quoted, AT, N())
    assert quoted.bubbles[-1] == "十二点了。"


def test_local_clock_and_relative_time_across_midnight():
    role = N(
        pace={"elapsed": 15},
        scene={
            "proximity": "暂时离开视野",
            "user_position": {"at": (AT - timedelta(minutes=7)).isoformat()},
            "shared": {"duty": {"event": "出门", "at": (AT + timedelta(minutes=77)).isoformat()}},
        },
    )
    data = facts(CLOCK, AT.astimezone(timezone.utc), role=role, since=AT.timestamp() - 1200)
    assert data["at"] == AT.isoformat()
    assert (
        data["toBed"],
        data["toDuty"],
        data["phaseMinutes"],
        data["watchMinutes"],
        data["awayMinutes"],
    ) == (59, 77, 15, 20, 7)
    assert facts(CLOCK, AT + timedelta(hours=1))["toBed"] == -1
    assert "北京时间" in guidance(CLOCK, AT)
    assert "toBed" not in facts(N(tz=ZONE, live_sleep_start=time(), live_sleep_end=time()), AT)


def test_question_context():
    reply = CharacterReply(text="十二点了。", bubbles=["十二点了。"])
    guard(reply, AT, N(), user_text="那时候几点了？")
    assert reply.text == "十二点了。"
    reply = CharacterReply(text="十二点。", bubbles=["十二点。"])
    guard(reply, AT, N(), user_text="现在几点？")
    assert reply.text == "十一点零一分。"


rig = watch_context


async def test_watch_clock_and_delivery(rig):
    ctx = rig
    ctx.clock.now = lambda: AT
    ctx.models.chat.return_value = ChatResult(
        '{"should_speak":true,"reason":"时间","reply_bubbles":["……十二点了。"],"emotion":"calm"}'
    )
    await ctx.watch.tick()
    assert latest(ctx)["decision"] == "spoke", latest(ctx)
    prompt = ctx.models.chat.await_args.args[1][0]["content"]
    assert "北京时间" in prompt and "23:01:28" in prompt
    row = ctx.memory.db.query_one("SELECT content FROM messages WHERE role='assistant'")
    assert row["content"] == latest(ctx)["spoken_text"] == "……十一点零一分了。"
    async with web_client(application(ctx)) as client:
        page = (await client.get("/api/clients/events?desktop_after=0")).json()
        assert page["speech"][0]["text"] == row["content"]
    ctx.watch._reset_digest()
    assert ctx.watch.session_start(AT + timedelta(minutes=1)) == AT.timestamp()
    assert ctx.watch.session_start(AT + timedelta(hours=3)) is None
    ctx.watch.clear()
    assert ctx.watch.session_start(AT) is None
