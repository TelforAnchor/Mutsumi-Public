"""R41 regression cases use temporary ledgers, real channel adapters and isolated providers."""
import json
import re
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
import test_m3_image_gen as images
import test_phase2_state_chain as chain
import test_r38_dual_pass_and_timeline as dual
from test_companion_agent import tool

from app.companion import runtime
from app.companion.delivery import send
from app.companion.moments import MomentsService, _event_matches_post, _reposted_event
from app.core.ratelimit import DailyBudget
from app.image_gen import PROVIDER_PRESETS, ImageGenService, _lighting_constraints
from app.llm.client import ChatResult
from app.llm.output import parse_reply
from app.qq.sender import Recipient, Sender
from clients.sync.control import Control
from clients.sync.host import HostedChannels
from clients.sync.pictures import picture_path

rig = chain.rig
reference_dir = images.reference_dir
NOON = chain.at(8, 12, 2)
SHOT = {"shot_type": "object_pov", "idea": "拉环旁边的玉米粒"}


@pytest.fixture
def camera(rig):
    rig.time.now = NOON
    settings = rig.settings
    settings.image_gen_enabled = True
    settings.image_gen_api_key = "fixture"
    settings.image_gen_provider = "qwen"
    settings.image_gen_model = PROVIDER_PRESETS["qwen"]["model"]
    settings.image_gen_base_url = PROVIDER_PRESETS["qwen"]["base_url"]
    requests = []

    def handler(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={"data": [{"b64_json": images.ENCODED}]})

    service = ImageGenService(rig.stack.db, settings, None, rig.clock, world_id=rig.stack.world_id,
                              transport=httpx.MockTransport(handler))
    rig.pipeline.image_gen = service
    return service, requests


@pytest.mark.parametrize(("clock", "expected"), [
    ("05:29", "Strict nighttime"), ("05:30", "Early morning"), ("08:00", "Natural daytime"),
    ("16:44", "Natural daytime"), ("16:45", "Dusk"), ("17:30", "Dusk"),
    ("17:44", "Dusk"), ("17:45", "Strict nighttime"), ("23:00", "Strict nighttime"),
])
def test_winter_lighting(clock, expected):
    hour, minute = map(int, clock.split(":"))
    prompt, _ = _lighting_constraints(NOON.replace(hour=hour, minute=minute))
    assert expected in prompt and clock in prompt


@pytest.mark.parametrize("external", [True, False])
@pytest.mark.parametrize("caption", ["拉环崩开一声脆响。热气扑上来，玉米粒沉在罐底。",
                                     "换气记号又改了。", "补发昨晚的换气记号。"])
async def test_moment_event_requires_caption_and_explicit_repost(rig, camera, external, caption):
    service, requests = camera
    rig.settings.moments_auto_image = True
    db = rig.stack.db
    old = NOON.replace(hour=23, minute=0) - timedelta(days=1)
    cue = "谱架上的铅笔"
    details = {"world_id": "default", "location": "卧室", "photo_cue": cue}
    eid = db.execute(
        "INSERT INTO life_events(at,kind,note,shareable,created_at,details_json) VALUES(?, 'personal_moment', ?,1,?,?)",
        (old.isoformat(), "第三处换气记号重画", old.isoformat(), json.dumps(details)),
    ).lastrowid
    repost = caption.startswith("补发")
    idea = SHOT["idea"] if "玉米" in caption else "谱架上的换气记号"
    rig.models.chat.return_value = ChatResult(json.dumps(dict(text=caption, image_idea=idea, event_id=eid)))
    ctx = SimpleNamespace(memory=rig.stack, settings=rig.settings, clock=rig.clock, models=rig.models, image_gen=service)
    result = await MomentsService(ctx).maybe_post_moment(
        NOON, kind="life", mode="image", event_id=eid if external else None)
    assert result["ok"] and result["post"]["images"] == [images.KEY]
    occurrence = json.loads(db.scalar("SELECT details_json FROM life_events WHERE kind='moment_posted'"))["occurrence"]
    [row] = service.recent_records()
    assert row["idea"] == idea and cue not in row["prompt"]
    assert row["prompt"] == requests[0]["input"]["messages"][0]["content"][0]["text"]
    if repost:
        assert occurrence == {"at": old.isoformat(), "location": "卧室", "event_id": eid}
        assert "追忆补发" in row["prompt"] and "Strict nighttime lighting (23:00)" in row["prompt"]
    else:
        assert occurrence == {"at": NOON.isoformat(), "location": rig.stack.role_snapshot(NOON).character.location}
        assert "Natural daytime ambient lighting (12:02)" in row["prompt"] and "卧室" not in row["prompt"]


async def test_native_qwen_positive_only_even_when_translator_leaks_exclusions(camera):
    service, requests = camera
    dirty = {"include_character": False, "style_mode": "scenery_pov", "outfit": "none",
             "prompt": "Corn on the table. Avoid: people, fingers, wrists, male hands."}
    service.models = SimpleNamespace(chat=AsyncMock(return_value=ChatResult(json.dumps(dirty))))
    result = await service.generate("无人物无手入镜，桌上玉米汤", source="moments")
    assert result["ok"]
    [part] = requests[0]["input"]["messages"][0]["content"]
    assert "玉米汤" in part["text"] and "手入镜" not in part["text"]
    for term in ("people", "hands", "wrists", "fingers", "male", "masculine", "arms", "sleeves", "human"):
        assert term not in part["text"].lower() and term in requests[0]["parameters"]["negative_prompt"]
    assert "Avoid:" not in part["text"]


@pytest.mark.parametrize("idea", ["手", "手指勾着拉环", "拿着汤罐", "端着杯子", "看看你", "自拍", "不露脸，只拍手腕"])
async def test_portrait_always_uses_three_references(camera, reference_dir, idea):
    service, requests = camera
    service.settings.image_gen_use_references = False
    result = await service.generate(idea, style_hint="scenery_pov", source="moments", activity="排练")
    assert result["ok"] and result["brief"]["style_mode"] == "photo_2_5d"
    assert [r["name"] for r in result["references_used"]] == [
        "character_face.jpg", "outfit_guitar.jpg", "style_2_5d_1.jpg"]
    content = requests[0]["input"]["messages"][0]["content"]
    assert len(content) == 4 and all("image" in ref for ref in content[:3])
    assert not re.search("Avoid:|masculine|androgynous|black eyebrows|human skin", content[-1]["text"])


def test_tool_scope():
    assert "take_photo" not in runtime.turn_catalog("自拍", read_only=True)
    assert "take_photo" not in runtime.turn_catalog("")
    assert "take_photo" not in runtime.turn_catalog("早", compact=True)
    assert "take_photo" in runtime.turn_catalog("早")
    for question in ("想看看你", "拍一张吧", "看看周围", "窗外的照片"):
        assert runtime.turn_catalog(question, compact=True)["take_photo"].effect == "external"


async def shoot(rig, **args):
    return await runtime.execute("take_photo", {**SHOT, **args}, stack=rig.stack, source="turn",
                                 source_text="给我拍一张", now=rig.time.now, conversation=dual.CONV,
                                 image_gen=rig.pipeline.image_gen, weather=rig.pipeline.weather)


async def test_refusal_unavailable_and_budget(rig, camera):
    service, requests = camera
    assert (await shoot(rig, willing=False))["code"] == "declined"
    for now in (chain.at(8, 1, 20), chain.at(8, 9, 20)):
        rig.time.now = now
        assert (await shoot(rig))["code"] == "unavailable"
    rig.time.now = NOON
    assert (await shoot(rig, shot_type="selfie"))["code"] == "image_gen_failed"
    assert not requests
    rig.settings.image_gen_daily_max = 1
    assert (await service.generate("桌上的玉米汤", source="moments"))["ok"]
    blocked = await shoot(rig)
    assert not blocked["ok"] and blocked["code"] == "budget_exhausted" and len(requests) == 1


async def test_authoritative_selfie(rig, camera, reference_dir):
    service, requests = camera
    (reference_dir / "outfit_school.jpg").write_bytes((reference_dir / "outfit_casual.jpg").read_bytes())
    rig.pipeline.weather = SimpleNamespace(cached=lambda: SimpleNamespace(
        forecast_date=NOON.date().isoformat(), text="阴", temp=7), status=lambda: {"stale": False})
    result = await shoot(rig, shot_type="selfie", idea="午夜，海边，穿红色私服，下雪，轻轻抿嘴")
    assert result["ok"] and result["shot_type"] == "selfie"
    [row] = service.recent_records()
    assert row["source"] == "chat_photo" and row["outfit"] == "school"
    assert len(requests[0]["input"]["messages"][0]["content"]) == 4
    assert all(value in row["prompt"] for value in ("月之森", "抿嘴", "自拍", NOON.isoformat(), "天气：阴"))
    assert not any(value in row["prompt"] for value in ("午夜", "海边", "红色私服", "下雪"))


@pytest.mark.parametrize("scene", ["remote", "together"])
async def test_pipeline_to_hosted_picture_and_qq(rig, camera, tmp_path, scene):
    service, requests = camera
    rig.settings.cloud_brain_mode = True
    rig.settings.typing_indicator_enabled = False
    client = SimpleNamespace(send_private_msg=AsyncMock(return_value=811))
    sender = Sender(client, rig.settings, DailyBudget(tmp_path / "budget.json", 10), db=rig.stack.db)
    rig.pipeline.sender = sender
    control = Control(tmp_path / "control.db")
    ctx = SimpleNamespace(memory=rig.stack, settings=rig.settings, client=client, sender=sender)
    HostedChannels(ctx, SimpleNamespace(runtime={}, control=control))
    dual.setup_models(rig, tools=[dict(name="take_photo", args=SHOT)])
    if scene == "together":
        rig.time.now = chain.at(7, 20, 10)
        chain.store_legacy_scene(rig)
        rig.settings.dual_pass_mode = "off"
        rig.models.chat.side_effect = [tool("take_photo", SHOT), tool("take_photo", dict(SHOT, idea="玉米汤罐")),
                                       ChatResult('{"text":"还热着。"}')]
    await chain.say(rig, "拍张桌上玉米汤的照片", scene=scene)
    dual.manifest(rig)
    assert len(requests) == 1
    [event] = control.feed()
    assert event["body"]["scene"] == scene and event["body"]["text"]
    assert event["body"]["picture"] == images.KEY
    _, payload = client.send_private_msg.await_args.args
    assert [seg["type"] for seg in payload] == ["text", "image"]
    assert payload[1]["data"]["file"] == "base64://" + images.ENCODED
    meta = json.loads(rig.stack.db.scalar("SELECT meta_json FROM messages WHERE role='assistant' ORDER BY id DESC LIMIT 1"))
    assert meta["picture"] == images.KEY and meta["delivery_status"] == "confirmed"
    assert not list(rig.settings.stickers_dir.iterdir())
    assert service.delete_record(service.recent_records()[0]["id"])
    assert picture_path(tmp_path, images.KEY).read_bytes() == images.PICTURE


async def test_director_failure_is_visible_to_actor_without_attachment(rig, camera):
    rig.settings.image_gen_daily_max = 0
    dual.setup_models(rig, tools=[dict(name="take_photo", args=SHOT)])
    rig.sender.send_segments = AsyncMock()
    rig.models.chat.side_effect = [ChatResult('{"text":"拍好了，发给你了。"}'), ChatResult('{"text":"没拍成。"}')]
    await chain.say(rig, "拍一张照片")
    dual.manifest(rig)
    system = rig.models.chat.await_args.args[1][0]["content"]
    assert "budget_exhausted" in system and "没拍成" in system
    rig.sender.send_segments.assert_not_awaited()
    assert rig.sender.send_bubbles.await_args.args[1] == ["没拍成。"]
    assert rig.models.chat.await_count == 2


@pytest.mark.parametrize("cancelled", [False, True])
async def test_failed_or_cancelled_reply_never_commits_an_attachment(rig, camera, cancelled):
    key = (await shoot(rig))["picture_key"]
    rig.sender.send_segments = AsyncMock(return_value=False)
    result = await send(sender=rig.sender, recipient=Recipient(user_id=100), stack=rig.stack,
                        settings=rig.settings, now=NOON, reply=parse_reply('{"text":"还热着。"}'),
                        picture_key=key, preflight=lambda: not cancelled)
    assert result.status == ("cancelled" if cancelled else "failed")
    assert "picture" not in result.metadata() and not result.delivered
    assert rig.sender.send_segments.await_count == int(not cancelled)


async def test_photo_tool_rechecks_activity_after_model_delay(rig, camera):
    _, requests = camera
    rig.time.now = chain.at(8, 8, 59)

    rig.settings.dual_pass_mode = "off"
    rig.models.supports_tool_calls = True
    calls = []

    async def actor(slot, messages, **kwargs):
        calls.append(messages.copy())
        if len(calls) == 1:
            rig.time.now = chain.at(8, 9, 1)
            return tool("take_photo", SHOT)
        return ChatResult('{"text":"上课了。"}')

    rig.models.chat.side_effect = actor
    await chain.say(rig, "拍一张给我看看吧")
    assert not requests and json.loads(calls[1][-1]["content"])["code"] == "unavailable"


async def test_environment_excludes_invented_weather_and_costs_one_image(rig, camera):
    service, requests = camera
    result = await shoot(rig, shot_type="environment", idea="午夜，下雪，窗外的树枝")
    assert result["ok"] and result["shot_type"] == "environment"
    [part] = requests[0]["input"]["messages"][0]["content"]
    assert "窗外的树枝" in part["text"] and "下雪" not in part["text"] and "午夜" not in part["text"]
    assert service.usage_today()["countToday"] == 1


async def test_silent_actor_leaves_generated_picture_unshared(rig, camera):
    _, requests = camera
    dual.setup_models(rig, tools=[dict(name="take_photo", args=SHOT)])
    rig.models.chat.side_effect = [ChatResult("[PASS]")]
    rig.sender.send_segments = AsyncMock()
    await chain.say(rig, "拍一张照片")
    assert len(requests) == 1
    rig.sender.send_segments.assert_not_awaited()
    assert not rig.stack.db.scalar("SELECT count(*) FROM messages WHERE role='assistant'")


def test_copied_cue_never_counts_as_caption_evidence():
    event = dict(at=NOON.replace(hour=11).isoformat(), note="花店门旁的白玫瑰", photo_cue="窗台上两支白玫瑰")
    assert not _event_matches_post(event, "罐底还有玉米粒。", event["photo_cue"], "", "", NOON)
    event["at"] = chain.at(7, 23, 0).isoformat()
    assert not _reposted_event(event, "补发中午的白玫瑰。", NOON)
    assert not _reposted_event(event, "昨晚的白玫瑰，现在又开了一朵。", NOON)
    assert _reposted_event(event, "补发昨晚的白玫瑰。", NOON)


async def test_photo_does_not_resurrect_a_negative_list(camera):
    service, requests = camera
    result = await service.generate("桌上的玉米汤。 Avoid: people, hands, male", source="moments")
    assert result["ok"]
    [part] = requests[0]["input"]["messages"][0]["content"]
    assert "玉米汤" in part["text"] and NOON.strftime("%H:%M") in part["text"]
    assert not re.search(r"avoid|people|hands|male", part["text"], re.I)
