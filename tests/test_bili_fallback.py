import asyncio
import base64
import hashlib
from contextlib import suppress

import pytest
from test_remote_tts_and_backup import cloud as cloud_fixture
from test_remote_tts_and_backup import pair

from app.qq.shares import MediaUnavailable, Share
from app.shared_media import SharedMedia
from clients.sync.bili import CHUNK, VideoBridge, public_page, serve_video
from scripts.local_edge_worker import WorkerHTTPError

cloud = cloud_fixture
PAGE = "https://www.bilibili.com/video/BV13x41117TL"


@pytest.mark.parametrize("url", ["file:///tmp/xx", PAGE.replace("com", "com.invalid"), "https://b23.tv/../../bad",
                                 "https://localhost/video/BV13x41117TL", "https://www.bilibili.com/audio/au234",
                                 PAGE.replace("www", "x@www"), "https://b23.tv:8081/foo"])
def test_only_public_video_identifiers(url):
    assert not public_page(url)
    assert public_page(PAGE + "/?p=2&from=abc&t=51") == PAGE + "?p=2"
    assert public_page("https://b23.tv/ABC123?token=123") == "https://b23.tv/ABC123"


async def test_bili_cloud_failure_reaches_paired_worker_and_trial_does_not_save(cloud, monkeypatch):
    from app import omni_media, shared_media
    from app.qq import shares
    worker = pair(cloud.link, "worker")
    phone = pair(cloud.link, "client")
    with pytest.raises(WorkerHTTPError) as exc:
        await asyncio.to_thread(phone.post, "/worker/bili/poll", {"wait": 0})
    assert exc.value.status == 403
    bridge = cloud.link.bili
    bridge.enabled = lambda: True
    raw = b"V" * (CHUNK + 17)
    seen = []
    async def denied(*args, **kwargs):
        raise MediaUnavailable("HTTP 412")
    async def local(share, work, *args, **kwargs):
        seen.append(share.page)
        path = work / "local.mp4"
        path.write_bytes(raw)
        return path, "video", "平台媒体", 72.0, "试验片段"
    async def probe(*args):
        return 72.0, ["video", "audio"]
    async def perceive(settings, usage, path, work, **kwargs):
        assert path.read_bytes() == raw
        assert "51" in kwargs["focus"]
        return {"duration": 72}
    monkeypatch.setattr(shares, "acquire", local)
    monkeypatch.setattr(shared_media, "acquire", denied)
    monkeypatch.setattr(omni_media, "probe", probe)
    monkeypatch.setattr(shared_media, "perceive", perceive)
    service = SharedMedia(cloud.context.settings, cloud.db, None, "default")
    service.bili_bridge = bridge
    await asyncio.to_thread(worker.post, "/worker/bili/poll", {"wait": 0})
    task = asyncio.create_task(serve_video(worker, cloud.context.settings))
    try:
        note = await asyncio.wait_for(service.observe(Share("page", page=PAGE + "?t=51"), None, "", retain_original=False), 12)
        assert note["acquired_by"] == "配对电脑回传" and seen == [PAGE]
        assert not cloud.db.scalar("SELECT COUNT(*) FROM shared_media_notes")
        assert "digest" not in note
        cloud.context.settings.bili_pc_fallback = False
        with pytest.raises(MediaUnavailable, match="412"):
            await service.observe(Share("page", page=PAGE), None, "")
        assert not bridge.status()["busy"]
    finally:
        bridge.cancel(close=True)
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


@pytest.mark.parametrize("mode", ["order", "hash", "cancel", "disabled", "timeout"])
async def test_stale_or_partial_result_cannot_be_used(tmp_path, mode):
    bridge = VideoBridge()
    bridge.enabled = lambda: True
    bridge.poll("pc", {"wait": 0})
    task = asyncio.create_task(bridge.request(PAGE, tmp_path, False, timeout=.05 if mode == "timeout" else 1))
    await asyncio.sleep(0)
    req = bridge.poll("pc", {"wait": 0})
    body = dict(id=req["id"], size=2, offset=0, title="test", duration=2,
                data=base64.b64encode(b"ok").decode(), sha256=hashlib.sha256(b"ok").hexdigest())
    with pytest.raises(PermissionError):
        bridge.upload("other", body)
    if mode == "cancel":
        bridge.cancel("pc")
    elif mode != "timeout":
        if mode == "disabled":
            bridge.enabled = lambda: False
        if mode == "order":
            body["offset"] = 5
        if mode == "hash":
            body["sha256"] = "0" * 64
        assert not bridge.upload("pc", body)["ok"]
    with pytest.raises((ValueError, TimeoutError)):
        await task
    assert not bridge.status()["busy"]
    with pytest.raises(PermissionError):
        bridge.upload("pc", body)
