import json
from types import SimpleNamespace

import pytest

from app.omni_media import clip_windows, scene_samples, video_window
from app.qq.models import IncomingMessage, Segment, parse_segments, segments_to_text
from app.qq.shares import CDNS, canonical, from_segment, hosted
from app.shared_media import SharedMedia


def message(segment, *, mid=10, reply=None):
    return IncomingMessage(
        mid, 1, 2, "private", segments_to_text([segment]), [segment], [], "", 0, reply_to=reply
    )


@pytest.mark.parametrize(
    ("segment", "expected"),
    [
        (Segment("music", {"type": "163", "id": "123"}), "https://music.163.com/song?id=123"),
        (Segment("music", {"type": "qq", "id": "456"}), "https://y.qq.com/n/ryqq/songDetail/456"),
        (
            Segment(
                "json",
                {
                    "data": json.dumps(
                        {"meta": {"detail_1": {"qqdocurl": "https://b23.tv/abc", "title": "演出"}}}
                    )
                },
            ),
            "https://b23.tv/abc",
        ),
        (
            Segment("xml", {"data": '<msg url="https://music.163.com/song?id=42"><title>歌曲</title></msg>'}),
            "https://music.163.com/song?id=42",
        ),
    ],
)
def test_card_reaches_intake(segment, expected):
    assert segments_to_text([segment]) == "[媒体分享]"
    assert from_segment(segment)[0].page == expected


def test_ordinary_record_files_and_focus():
    assert not from_segment(parse_segments([{"type": "record", "data": {"file": "123.amr"}}])[0])
    assert not from_segment(Segment("file", {"name": "test.docx"}))
    assert from_segment(Segment("file", {"file_id": "123", "name": "test.flac"}))[0].kind == "audio"
    assert canonical("https://y.music.163.com/m/song?id=77&other=x") == "https://music.163.com/song?id=77"
    assert canonical("https://m.bilibili.com/video/BV123?p=2&t=45").endswith("/BV123?p=2")
    assert not hosted("https://qq.com.other.example/file", CDNS)
    assert video_window(500, "看第2分10秒到2:28", 100) == (130, 148)
    assert video_window(500, "最后30秒", 100) == (470, 500)
    ranges = list(scene_samples(600, 90))
    assert ranges[0][0] == 0 and ranges[-1][1] == 600 and sum(b - a for a, b in ranges) == 90
    assert list(clip_windows(0, 240.02, 240)) == [(0, 240.02)]
    with pytest.raises(ValueError):
        video_window(10, "1:24", 60)


async def test_platform_refusal_reaches_trial_without_persisting(db, monkeypatch):
    from fastapi import HTTPException

    from app.admin.journal_api import MediaTrial, trial
    from app.omni_media import MediaProcessError
    from app.qq import shares

    async def blocked(*_args, **_kwargs):
        raise MediaProcessError(b"ERROR: HTTP Error 412: Precondition Failed")

    monkeypatch.setattr(shares, "run", blocked)
    settings = SimpleNamespace(omni_shares_enabled=True, ffmpeg_path="ffmpeg")
    service = SharedMedia(settings, db, None, "fixture")
    context = SimpleNamespace(settings=settings, pipeline=SimpleNamespace(shared_media=service))
    link = "https://www.bilibili.com/video/BV13x41117TL"
    segment = Segment("text", {"text": f"（分享正文 {link}）"})
    assert from_segment(segment)[0].page == link
    result = await service.compose(message(segment), None)
    assert "HTTP 412" in result
    with pytest.raises(HTTPException, match="HTTP 412"):
        await trial(MediaTrial(url=f"Watch ({link})."), context)
    assert db.scalar("SELECT COUNT(*) FROM shared_media_notes") == 0


async def test_preview_scope_followup_and_unavailable_metadata(db, monkeypatch):
    from app import shared_media

    service = SharedMedia(SimpleNamespace(omni_note_reuse_seconds=4, omni_reply_focus=""), db, None, "world")

    async def acquire(*args, **kwargs):
        return "file", "audio", "平台媒体", 197, "示例"

    async def perceive(*args, **kwargs):
        return {
            "duration": 30,
            "start": 0,
            "end": 30,
            "kind": "音频",
            "notes": [{"second": 6, "detail": "节奏变疏"}],
            "calls": [],
        }

    monkeypatch.setattr(shared_media, "acquire", acquire)
    monkeypatch.setattr(shared_media, "perceive", perceive)
    msg = message(Segment("music", {"type": "163", "id": "42"}))
    out = await service.compose(msg, None)
    assert "试听" in out and "00:06" in out and "完整曲目" not in out

    async def unavailable(*args, **kwargs):
        raise ValueError("无媒体")

    monkeypatch.setattr(shared_media, "acquire", unavailable)
    follow = message(Segment("text", {"text": "第6秒呢？"}), mid=11, reply=10)
    assert "节奏变疏" in await SharedMedia(
        SimpleNamespace(omni_note_reuse_seconds=4, omni_reply_focus=""), db, None, "world"
    ).compose(follow, None)
    missing = await service.compose(message(Segment("music", {"title": "没有链接"}), mid=12), None)
    assert "没有成功听到" in missing
    assert db.scalar("SELECT COUNT(*) FROM shared_media_notes") == 1


@pytest.mark.parametrize("focus", ["9-11分钟“镇压”", "第9至11分", "09:00–11:00"])
def test_shared_range_in_music_comment(focus):
    from app.omni_media import timestamps

    assert timestamps(focus) == [540, 660]


@pytest.mark.parametrize("wrapped", [False, True])
async def test_long_music_preserves_target_when_another_clip_fails(monkeypatch, tmp_path, wrapped):
    from app import omni_media
    from app.shared_media import render

    async def probe(*args):
        return 874, ["audio"]

    order = []

    async def inspect(settings, usage, client, slot, path, work, video, at, stop, focus, locate):
        order.append((at, stop))
        entries = [{"second": "0:03", "detail": "指名段落" if at == 540 else "其他段落"}]
        data = {"notes": entries} if wrapped else entries
        raw = "garbled" if at == 240 else "```json\n" + json.dumps(data) + "\n```"
        return raw, {"id": str(at)}, stop - at

    monkeypatch.setattr(omni_media, "probe", probe)
    monkeypatch.setattr(omni_media, "_connection", lambda *a, **kw: object())
    monkeypatch.setattr(omni_media, "_inspect_clip", inspect)
    note = await omni_media.perceive(
        SimpleNamespace(), None, tmp_path, tmp_path, kind="audio", focus="9-11分钟"
    )
    assert order[0] == (540, 660)
    assert note["ranges"] == [[0, 240], [480, 874]] and note["missed"] == [[240, 480]]
    assert len(note["calls"]) == len(order)
    out = render(dict(note, scope="完整文件", title="测试"), [540, 660])
    assert "09:03 指名段落" in out and "其他段落" not in out
