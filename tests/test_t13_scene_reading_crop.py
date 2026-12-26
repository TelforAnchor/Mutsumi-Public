import json
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from xml.etree import ElementTree

import pytest

from app.companion import state
from app.companion.reading_records import normalize_reading_record, save_reading
from app.companion.web_research import evidence
from app.config import Settings
from app.core.clock import Clock
from app.memory.stack import build
from clients.sync.control import Control
from clients.sync.host import HostedChannels

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 7, 8, tzinfo=UTC)
FAILED_URL = "https://www.chinapress.com.my/article/"
READABLE_URL = "https://post.m.smzdm.com/p/a6zdp4gg/"
TITLE = "跑步前怎么喝水"
EXTRACT = "出门前喝点水。跑得久的话，可以带一小瓶水。"
SOURCES = [{"url": FAILED_URL, "title": "抓取失败的页面"}, {"url": READABLE_URL, "title": TITLE}]


def receipt(url, body):
    return f"The useful information in {url} for user goal 跑步补水 is as follows:\n{body}"


async def test_closed_proactive_scene_lands_in_remote_with_action_cue(db, tmp_path):
    settings = Settings(_env_file=None, data_dir=tmp_path)
    clock = Clock(settings.timezone, settings.sleep_start, settings.sleep_end)
    clock.now = lambda: NOW
    memory = build(settings=settings, clock=clock, models=None, db=db)
    confirmed_at = NOW - timedelta(hours=12)
    state.update(memory, {"scene": "together", "scene_confirmed_at": confirmed_at.isoformat(), "location": "家中"},
                 source="test", now=confirmed_at)
    state.advance_life(memory, NOW)
    assert state.snapshot(memory)["scene"] == "remote"

    control = Control(tmp_path / "control.db")
    context = SimpleNamespace(memory=memory, sender=SimpleNamespace(), settings=SimpleNamespace(
        client_channel_enabled=True, qq_channel_enabled=False,
    ))
    channels = HostedChannels(context, SimpleNamespace(runtime={}, control=control))
    assert channels.scene.get() is None
    await channels.deliver("proactive", 42, [{"type": "text", "data": {"text": "（放下杯子）我刚看完。"}}])
    [event] = control.feed()
    assert event["body"]["scene"] == "remote"
    assert event["body"]["text"] == "我刚看完。"
    assert event["body"]["cue"] == {"action": "放下杯子"}


@pytest.mark.parametrize("failure", [
    "The provided webpage content could not be accessed.",
    "The webpage content could not be processed.",
    "No information is available.",
    "网页抓取失败",
    "无法访问该网页",
])
def test_bailian_extraction_selects_the_first_readable_url(failure):
    extract = receipt(FAILED_URL, failure) + "\n======= " + receipt(
        READABLE_URL, f"Evidence in page:\n{EXTRACT}\n\nSummary: English boilerplate."
    )
    payload = {"output": [
        {"type": "web_extractor_call", "status": "completed", "urls": [FAILED_URL, READABLE_URL],
         "output": extract, "title": "抓取失败的页面"},
        {"type": "web_search_call", "status": "completed", "action": {"sources": SOURCES}},
    ]}
    _, pages = evidence(payload, "")
    assert pages == [{"urls": [READABLE_URL], "title": TITLE, "extract": EXTRACT}]
    assert evidence(payload, READABLE_URL)[1] == pages
    with pytest.raises(ValueError, match="指定网址"):
        evidence(payload, FAILED_URL)

    stored = {
        "url": FAILED_URL, "title": "抓取失败的页面", "original_text": extract,
        "pages": [{"urls": [FAILED_URL, READABLE_URL], "extract": extract}], "search_sources": SOURCES,
    }
    for row in ({"content": json.dumps(stored)}, {"content": {**stored, "pages": []}}):
        record = normalize_reading_record(row)
        assert (record["url"], record["title"], record["original_text"]) == (READABLE_URL, TITLE, EXTRACT)


def test_legacy_bailian_extract_uses_heading_when_search_titles_are_missing():
    extract = "The provided webpage content could not be accessed.\n=======\n" + receipt(
        READABLE_URL, f"Evidence in page:\n# {TITLE}\n{EXTRACT}"
    )
    record = normalize_reading_record({"content": {
        "url": FAILED_URL, "original_text": extract, "search_sources": [FAILED_URL, READABLE_URL],
    }})
    assert (record["url"], record["title"], record["original_text"]) == (READABLE_URL, TITLE, f"# {TITLE}\n{EXTRACT}")


async def test_save_reading_asks_for_plain_jottings_and_keeps_the_original(db):
    note = "出门前喝点水。跑得久可以带个小水瓶。"
    feeling = "想到门边那只小水瓶。"
    chat = AsyncMock(return_value=SimpleNamespace(text=json.dumps({"mutsumi_note": note, "mutsumi_feeling": feeling})))
    stack = SimpleNamespace(db=db, world_id="default", consolidator=SimpleNamespace(
        models=SimpleNamespace(is_available=lambda _: True, chat=chat),
    ))
    await save_reading(stack, {
        "query": "跑步补水", "pages": [{"urls": [READABLE_URL], "title": TITLE, "extract": EXTRACT}],
    }, NOW)
    system, source = chat.await_args.args[1]
    for marker in (
        "若叶睦", "随手记", "平实短句", "大白话", "2～4 条", "不是……而是", "不是……是", "不仅……更",
        "绿灯", "伤口上撒盐", "口号比喻", "感叹号", "1～2 句", "空泛鸡汤", "强行升华", "严禁编造",
        '{"mutsumi_note":"...","mutsumi_feeling":"...","question":',
    ):
        assert marker in system["content"]
    assert json.loads(source["content"]) == {"title": TITLE, "url": READABLE_URL, "original_text": EXTRACT}
    saved = json.loads(db.scalar("SELECT content FROM companion_readings"))
    assert (saved["original_text"], saved["mutsumi_note"], saved["mutsumi_feeling"]) == (EXTRACT, note, feeling)


def test_web_avatar_crop_and_legacy_scene_contract():
    html = (ROOT / "app/admin/companion.html").read_text(encoding="utf-8")
    for marker in (
        'id="avatarCropDialog"', 'id="avatarCropZoom" type="range" min="1" max="4"',
        'ctx.arc(', 'ctx.fill("evenodd")', 'window.devicePixelRatio', 'touch-action: none',
        '.onpointerdown', '.onpointermove', '.setPointerCapture(', 'addEventListener("wheel"',
        'class="primary" type="button">使用此头像', 'avatarCropDialog.showModal()',
        'canvas.width = canvas.height = 320', 'canvas.toDataURL("image/png")',
        'const eventScene = recordedScene(event.body)', 'if (eventScene !== scene) return;',
    ):
        assert marker in html
    script = html.split("<script>", 1)[1].rsplit("</script>", 1)[0]
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required to check JavaScript syntax")
    result = subprocess.run([node, "--check", "-"], input=script, text=True, encoding="utf-8",
                            capture_output=True, check=False, timeout=10)
    assert result.returncode == 0, result.stderr


def test_android_avatar_crop_and_legacy_scene_contract():
    android = ROOT / "clients/android"
    activity = (android / "CompanionActivity.java").read_text(encoding="utf-8")
    for marker in (
        "class AvatarCropView extends View", "ScaleGestureDetector", "Path.FillType.EVEN_ODD",
        "0x99000000", "new SeekBar(this)", "void setZoomFraction(float t)", "exportCropped(320)",
        "Bitmap.Config.ARGB_8888", "decodeAvatar(uri)", "拖动调整位置，双指或滑块缩放",
        "avatarExecutor.execute(() -> uploadChatAvatar(role, cropped))", "peer.uploadAvatar(role, out.toByteArray())",
        'String eventScene = recordedScene(b)', 'if (!"all".equals(scene) && !scene.equals(eventScene)) continue;',
    ):
        assert marker in activity
    manifest = ElementTree.parse(android / "AndroidManifest.xml").getroot()
    ns = "{http://schemas.android.com/apk/res/android}"
    assert int(manifest.attrib[ns + "versionCode"]) >= 23
    assert manifest.attrib[ns + "versionName"].startswith("0.1.")
