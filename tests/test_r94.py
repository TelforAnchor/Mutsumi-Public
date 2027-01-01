"""Local fixtures only. Never contact a real messaging channel or speech service."""
import asyncio
import base64
import json
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from test_m4_moments import ENCODED, NOW, PNG, _drain_moments, _pair, _tls
from test_m4_moments import context as rig  # noqa: F401
from test_companion_multidevice_sync import companion, web_client

from app.companion import voice_input as speech
from app.companion.moments import MomentsService
from app.companion.visual import Visuals, DEFAULTS
from clients.sync.speech import wav_bytes


async def test_sleep_defer_and_recover(rig):
    svc = rig.moments
    rig.clock.now = lambda: NOW.replace(hour=23)
    post = svc.create_user_post("分享", images_data=[ENCODED])
    c = svc.add_comment(post["id"], "user", "第一片叶子")["comment"]
    await _drain_moments(svc)
    assert svc.pending_count() == 2
    assert not (await svc.maybe_post_moment(rig.clock.now(), force=True))["ok"]
    rig.models.chat.assert_not_called()
    rig.vision.describe_bytes.assert_not_called()
    assert not svc.latest_notice()
    await svc.shutdown()
    rig.clock.now = lambda: NOW.replace(day=8, hour=9)
    recovered = MomentsService(rig)
    for _ in range(3):
        recovered.resume_reactions()
        await _drain_moments(recovered)
    assert recovered.pending_count() == 0
    result = recovered.get_post(post["id"])
    assert result["likes"] == ["assistant"]
    assert len(result["comments"]) == 3
    assert result["comments"][-1]["reply_to_id"] == c["id"]
    assert rig.models.chat.await_count == 2
    calls = rig.models.chat.await_args_list
    for call in calls:
        messages = call.args[1]
        assert "公开评论区" in messages[0]["content"]
        facts = json.loads(messages[1]["content"])
        assert facts["post_author"] == "user" and "world_ledger" not in facts


async def test_no_default_reaction_and_no_deleted_jobs(rig):
    s = rig.moments
    rig.models.chat = AsyncMock(return_value=NS(text="{}"))
    p = s.create_user_post("散步")
    await _drain_moments(s)
    s.add_comment(p["id"], "user", "路过")
    await _drain_moments(s)
    current = s.get_post(p["id"])
    assert not current["likes"] and len(current["comments"]) == 1
    assert not s.latest_notice() and not s.pending_count()
    rig.clock.now = lambda: NOW.replace(hour=23)
    p = s.create_user_post("撤回")
    c = s.add_comment(p["id"], "user", "撤回")["comment"]
    assert s.delete_comment(c["id"]) and s.pending_count() == 1
    assert s.delete_post(p["id"]) and not s.pending_count()
    await _drain_moments(s)


async def test_crossing_sleep_in_model_call(rig):
    s = rig.moments

    async def falling(*args, **kwargs):
        rig.clock.now = lambda: NOW.replace(hour=23)
        return {"should_like": True, "comment": "好。"}

    s._ask = falling
    p = s.create_user_post("晚上")
    await _drain_moments(s)
    assert s.pending_count() == 1 and not s.latest_notice()
    assert not s.get_post(p["id"])["likes"]


async def test_stickers_admin_and_phone_share_only_personal_collection(tmp_path):
    with companion(tmp_path) as (ctx, link, app):
        v = ctx.visuals = Visuals.__new__(Visuals)
        root = ctx.settings.stickers_dir
        root.mkdir(exist_ok=True)
        (root / "疑惑.png").write_bytes(PNG)
        v.library = NS(directory=root, live_enabled=True)
        v.cache, v.custom, v.options = {}, {}, DEFAULTS.copy()
        v.load = lambda k, default: default
        link.moments_service = NS(ctx=ctx, settings=ctx.settings)
        assert v.select(intent="困惑").item["tag"] == "疑惑"
        assert not v.select(tag="困惑").item
        phone = await asyncio.to_thread(_pair, link, "client")
        worker = await asyncio.to_thread(_pair, link, "worker")
        url = "/api/clients/my-stickers"
        async with web_client(app) as w:
            initial = (await w.get(url)).json()["items"]
            assert len(initial) == 1 and not initial[0]["mine"]
            assert (await w.delete(url + "/" + initial[0]["key"])).status_code == 422
            assert (await w.post(url, json={"data": "AAAA"})).status_code == 422
            raw = PNG + b"personal-test"
            b = {"data": base64.b64encode(raw).decode()}
            key = (await w.post(url, json=b)).json()["key"]
            assert key == (await asyncio.to_thread(_tls, link, "POST", "/my-stickers", b, token=phone))["key"]
            items = (await asyncio.to_thread(_tls, link, "GET", "/my-stickers", token=phone))["items"]
            assert len(items) == 2 and items[0]["mine"]
            assert len(v.catalog()) == 1 and not v.select(tag=key[2:]).item
            await asyncio.to_thread(_tls, link, "GET", "/my-stickers", token=worker, status=403)
            assert (await w.get(url + "/" + key)).content == raw
            assert (await w.get(url + "/" + key + "?thumb=1")).content.startswith(b"\x89PNG")
            await asyncio.to_thread(_tls, link, "DELETE", "/my-stickers/" + key, token=phone)
            assert (await w.get(url)).json()["items"] == initial
            assert not (tmp_path / "media" / "companion-pictures").exists()


@pytest.mark.parametrize("mode", ["ok", "empty", "timeout", "silent"])
async def test_plan_asr(monkeypatch, mode):
    settings = NS(voice_cloud_model=speech.PLAN_ASR, voice_hint_terms="青岚町", voice_asr_fallback=True,
                  llm_slot=lambda k: NS(base_url="https://token-plan.maas.qianwenaiapi.com/v1" if k=="chat"
                                        else "https://maas.qianwenaiapi.com/v1", api_key=k))
    calls = []

    async def post(self, url, *, json, headers):
        calls.append(url)
        if url == speech.PLAN_ENDPOINT:
            assert headers["Authorization"] == "Bearer chat" and json["parameters"]["vocabulary"]["青岚町"] == 4
            if mode == "timeout":
                raise httpx.ReadTimeout("timeout")
            payload = {"output": {"text": "" if mode == "empty" else "青岚町"}}
        else:
            assert headers["Authorization"] == "Bearer summarize"
            payload = {"choices": [{"message": {"content": '{"transcript":"回退"}'}}]}
        return httpx.Response(200, json=payload, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    raw = bytes(3200) if mode == "silent" else b"\x20\x00"*1600
    audio = wav_bytes(base64.b64encode(raw).decode())
    text = await speech.cloud_text(settings, Mock(), audio)
    assert (text, len(calls)) == {"ok": ("青岚町",1), "empty": ("",1), "timeout": ("回退",2),
                                   "silent": ("",0)}[mode]


async def test_public_question_does_not_supply_its_own_evidence(rig):
    s = rig.moments
    p = s.create_user_post("旧书里压着张电影票。")
    await _drain_moments(s)
    s._ask = AsyncMock(side_effect=[{"comment": "字印得深。"}, {"supported": False}])
    c = s.add_comment(p["id"], "user", "还能看清吗？")["comment"]
    await _drain_moments(s)
    assert s.get_post(p["id"])["comments"][-1]["id"] == c["id"]
    assert s._ask.await_count == 2 and s.pending_count() == 0
    assert s._ask.await_args.args[1]["reply_candidate"] == "字印得深。"


@pytest.mark.parametrize("preset", ["greenhouse", "practice", "custom", "none"])
async def test_opening_reaches_first_prompt_once_without_creating_memory(tmp_path, db, store, preset):
    from fastapi import HTTPException
    from test_adaptation_workflow import ProfileStore, StateStore, MemoryStack, ReviewModels
    from test_pipeline import _message, _pipeline

    from app.admin.config_api import OpeningIn, save_opening
    from app.onboarding import PRESETS

    pipeline, models, _ = _pipeline(tmp_path, ["[PASS]"])
    pipeline.settings.data_dir = tmp_path
    pipeline.settings.allowed_users = [123456]
    stack = MemoryStack(settings=pipeline.settings, clock=pipeline.clock, db=db, store=store,
                        profile=ProfileStore(db), state=StateStore(db), retriever=None, consolidator=None,
                        maintenance=None, backup=None, scheduler=None)
    stack.consolidator = NS(models=ReviewModels({"ids": []}))
    pipeline.memory = stack
    pipeline._recall = AsyncMock(return_value="")
    contact = NS(enabled=True, world_id=stack.world_id)
    ctx = NS(memory=stack, settings=pipeline.settings, contacts=NS(get=lambda *args: contact))
    payload = OpeningIn(preset=preset, meeting="旧书展偶遇", bond="交换诗集", affection="互赠藏书票")
    assert save_opening(ctx, payload)["status"] == "saved"
    assert db.scalar("SELECT count(*) FROM episodes") == 0
    await pipeline.handle(_message("今天过得怎么样"))
    system = models.calls[-1][0]["content"]
    if preset == "none":
        assert "【共同前情】" not in system
    else:
        meeting = PRESETS[preset]["meeting"] if preset in PRESETS else payload.meeting
        assert system.count(meeting) == 1
    with pytest.raises(HTTPException) as conflict:
        save_opening(ctx, OpeningIn(preset="practice"))
    assert conflict.value.status_code == 409


def test_old_episode_flags_and_links_survive_second_import(tmp_path):
    import sqlite3
    from contextlib import closing

    from test_memory_migrate import _make_old_db, _open, apply_migration

    path = tmp_path / "old.db"
    _make_old_db(path)
    with closing(sqlite3.connect(path)) as old:
        old.execute("UPDATE episodes SET pinned=1 WHERE id=2")
        old.commit()
    with closing(_open(path)) as db:
        def rows(fields):
            return [tuple(r) for r in db.query("SELECT " + fields + " FROM episodes ORDER BY id")]

        fields = "id,world_id,title,summary,pinned,importance,hit_count"
        before = rows(fields)
        apply_migration(db)
        assert rows(fields) == before
        links = "packet_key,time_prev_id,time_next_id,content_link_ids"
        graph = rows(links)
        assert graph[1][1:3] == (1, 3) and graph[3][1:3] == (None, None)
        apply_migration(db)
        assert rows(fields) == before and rows(links) == graph


def test_reference_language_not_inferred_from_translated_filename(tmp_path):
    from app.tts import TTSService

    tts = TTSService(None, NS(tts_ref_dir=str(tmp_path), data_dir=tmp_path))
    ref = tmp_path / "今天好暖和啊.wav"
    ref.touch()
    assert not tts.ref_prompt_text(ref)
    ref.with_suffix(".json").write_text(json.dumps({"language": "ja", "text": "今日は暖かいね。"}), "utf8")
    assert tts.ref_prompt_language(ref) == "ja"
    assert tts.ref_prompt_text(ref) == "今日は暖かいね。"


async def test_pending_failure_does_not_block_next_post(rig):
    svc = rig.moments
    rig.clock.now = lambda: NOW.replace(hour=23)
    first, second = [svc.create_user_post(text)["id"] for text in ("一", "二")]
    await _drain_moments(svc)
    rig.clock.now = lambda: NOW.replace(day=8, hour=9)
    calls = []

    async def react(post):
        calls.append(post)
        if post == first and len(calls) == 1:
            raise RuntimeError("synthetic failure")
        svc._finish(post)

    svc.react_to_user_post = react
    for _ in range(3):
        svc.resume_reactions()
        await asyncio.sleep(0.01)
    assert calls == [first, second] and svc.pending_count() == 1
    svc._retry_after[("post", first)] = 0
    svc.resume_reactions()
    await _drain_moments(svc)
    assert calls == [first, second, first] and not svc.pending_count()
