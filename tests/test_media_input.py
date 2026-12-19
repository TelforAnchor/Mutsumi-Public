import hashlib
import os
import shutil
import subprocess
from types import SimpleNamespace
from uuid import uuid4

import pytest
from test_companion_multidevice_sync import companion, web_client

from app import shared_media
from app.companion import media_input as upload

BASE = "/api/clients/media-input"


def setup(ctx):
    ctx.settings.omni_shares_enabled = True
    service = shared_media.SharedMedia(ctx.settings, ctx.memory.db, None, "default")
    ctx.pipeline = SimpleNamespace(shared_media=service)
    return service


def metadata(raw, name="样例.wav", focus=""):
    return dict(id=str(uuid4()), size=len(raw), name=name, scene="together", at=1797000000, focus=focus)


async def chunk(client, route, offset, data, *, digest=None):
    return await client.post(route + "/chunk", content=data, params={
        "offset":offset, "digest":digest or hashlib.sha256(data).hexdigest()})


async def send(client, info, raw):
    start = await client.post(BASE, json=info)
    assert start.status_code == 200, start.text
    route = BASE + "/" + info["id"]
    for offset in range(0, len(raw), upload.CHUNK):
        block = raw[offset:offset+upload.CHUNK]
        assert (await chunk(client, route, offset, block)).json()["offset"] == offset + len(block)
    return await client.post(route + "/finish")


async def test_partial_retry_cancel_conflict_and_control_change(tmp_path, monkeypatch):
    with companion(tmp_path) as (ctx, link, app):
        setup(ctx)
        async with web_client(app) as client:
            raw = b"abcdefgh"
            info = metadata(raw)
            route = BASE + "/" + info["id"]
            assert (await client.post(BASE, json={**info, "name":"../x.mp4"})).status_code == 422
            ctx.settings.companion_media_upload_mb = 0
            assert (await client.post(BASE, json=info)).status_code == 413
            ctx.settings.companion_media_upload_mb = 5
            assert (await client.post(BASE, json=info)).status_code == 200
            assert (await client.post(BASE, json=metadata(raw))).status_code == 409
            assert (await chunk(client, route, 0, raw, digest="0"*64)).status_code == 422
            assert (await chunk(client, route, 4, raw[4:])).status_code == 409
            for _ in range(2):
                assert (await chunk(client, route, 0, raw[:4])).json()["offset"] == 4
            resumed = (await client.post(BASE, json=info)).json()
            assert resumed["offset"] == 4 and resumed["prefix"] == hashlib.sha256(raw[:4]).hexdigest()
            assert (await client.post(route + "/finish")).status_code == 409
            with link.control.transaction() as db:
                db.execute("UPDATE control SET epoch=epoch+1")
            assert (await chunk(client, route, 4, raw[4:])).status_code == 409
            await client.post(route + "/cancel")
            assert not link.control.feed()
            assert not list((tmp_path/"media-incoming").iterdir())
            monkeypatch.setattr(shutil,"disk_usage",lambda path:SimpleNamespace(free=100))
            assert (await client.post(BASE, json=info)).status_code == 507
            assert upload.capacity(ctx.settings)["shortfall"] > 0


async def test_media_identity_and_quoted_replay(tmp_path, monkeypatch):
    async def probe(settings, path):
        return 90, ["audio"]
    observations = []
    async def perceive(settings, usage, path, work, **kw):
        observations.append((path.read_bytes(),kw["focus"]))
        return dict(kind="音频",duration=90,start=0,end=90,notes=[dict(second=8,detail="一小段旋律")],calls=[])
    monkeypatch.setattr(upload, "probe", probe)
    monkeypatch.setattr(shared_media,"perceive",perceive)
    with companion(tmp_path) as (ctx, link, app):
        service = setup(ctx)
        results = []
        async def process(msg, scene):
            assert scene == "together"
            results.append(await service.compose(msg, None))
        ctx.channels.handle = process
        async with web_client(app) as client:
            first = metadata(b"A", "同一首（现场版）.wav", "听第8秒")
            for raw, info in [(b"A",first), (b"A",metadata(b"A")), (b"B",metadata(b"B","同一首（录音版）.wav"))]:
                res = await send(client,info,raw)
                assert res.status_code == 200, res.text
                assert (await client.post(BASE + "/" + info["id"] + "/finish")).json() == res.json()
                assert (await client.post(BASE,json=info)).json()["accepted"]
                await ctx.channels.process_batch(link.control.claim_batch())
            assert len(link.control.tail(10)["events"]) == 3
            assert len(list(service.originals.root.iterdir())) == 2
            assert "同一份录音" in results[1] and "版本关系待确认" in results[2]
            async def quote(key):
                link.submit_input(str(uuid4()),dict(role="user",at=first["at"],text="再听一遍",scene="together",
                                                    quote={"kind":"message","id":key}))
                await ctx.channels.process_batch(link.control.claim_batch())
            await quote(first["id"])
            assert observations == [(b"A","听第8秒"), (b"A",""), (b"B",""), (b"A","再听一遍")]
            await quote(str(uuid4()))
            assert not results[-1] and len(observations) == 4
            service.originals.prune(now=10**10)
            await quote(first["id"])
            assert "无法回看" in results[-1] and len(observations) == 4


@pytest.mark.parametrize("video", [False, True])
async def test_real_file_upload_probe_and_decode(tmp_path, monkeypatch, video):
    ffmpeg = os.environ.get("MEDIA_TEST_FFMPEG") or shutil.which("ffmpeg")
    ffprobe = os.environ.get("MEDIA_TEST_FFPROBE") or shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        pytest.skip("requires ffmpeg and ffprobe")
    path = tmp_path / ("样例.mp4" if video else "测试.wav")
    args = [ffmpeg,"-v","error","-f","lavfi","-i","sine=frequency=440:duration=2"]
    if video:
        args += ["-f","lavfi","-i","color=c=green:size=320x240:duration=2","-c:v","mpeg4","-c:a","aac"]
    subprocess.run([*args,str(path)],check=True,timeout=20)
    raw = path.read_bytes()
    with companion(tmp_path) as (ctx, link, app):
        service = setup(ctx)
        ctx.settings.ffmpeg_path, ctx.settings.ffprobe_path = ffmpeg, ffprobe
        async with web_client(app) as client:
            result = await send(client,metadata(raw,path.name),raw)
            assert result.status_code == 200, result.text
            body = link.control.feed()[0]["body"]
            assert body["media_kind"] == ("video" if video else "audio")
            original = service.originals.get(body["media"])
            assert original.read_bytes() == raw
            subprocess.run([ffmpeg,"-v","error","-i",str(original),"-f","null","-"],check=True,timeout=20)
            assert (await send(client,metadata(b"fake"),b"fake")).status_code == 422
            assert len(link.control.feed()) == 1


async def test_two_clips_distinguish_timestamps_and_expire_abandoned_parts(tmp_path, monkeypatch):
    async def probe(settings, path):
        return 120, ["video","audio"]
    monkeypatch.setattr(upload,"probe",probe)
    with companion(tmp_path) as (ctx,link,app):
        engine=setup(ctx)
        calls=[]
        async def inspect(share, client, conversation, mid, index, focus, marks):
            calls.append((share.title, focus, marks))
            return "已查看"
        monkeypatch.setattr(engine,"_read",inspect)
        async def process(msg, scene):
            await engine.compose(msg,None)
        ctx.channels.handle=process
        async with web_client(app) as client:
            for name, focus in [("一.mp4","看 00:11"),("二.mp4","看 01:02")]:
                assert (await send(client,metadata(b"x", name, focus),b"x")).status_code==200
            await ctx.channels.process_batch(link.control.claim_batch())
            assert calls == [("一.mp4","看 00:11",[11]),("二.mp4","看 01:02",[62])]
            partial=metadata(b"half")
            await client.post(BASE,json=partial)
            await chunk(client,BASE+"/"+partial["id"],0,b"ha")
            link.media_input.expire()
            assert not list(link.media_input.root.iterdir())
            assert len(link.control.tail(10)["events"])==2


def test_audio_cues_distinguish_pitch_level_and_no_change():
    import numpy as np

    from app.omni_media import acoustic_changes
    t = np.arange(16000) / 8000
    def tone(hz, amp=.1):
        return (np.sin(2*np.pi*t*hz) * amp * 32767).astype("<i2").tobytes()
    assert acoustic_changes(tone(440)+tone(880)) == ["2秒突出频率约从440变为880Hz"]
    assert acoustic_changes(tone(440)+tone(440,.01)) == ["2秒平均电平下降约20dB"]
    assert acoustic_changes(tone(440)*2) == []
    assert acoustic_changes(bytes(64000)) == []
    noise = np.random.default_rng(42).integers(-10000,10000,32000,dtype="<i2")
    assert acoustic_changes(noise.tobytes()) == []
