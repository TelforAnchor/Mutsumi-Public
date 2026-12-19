"""Image studio integration using a temporary SQLite database and no provider network."""

from __future__ import annotations

import asyncio
import base64
import json
import socket
from dataclasses import asdict
from datetime import datetime, timedelta
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.admin.api import get_context
from app.config import CONFIG_FIELDS, Settings
from app.core.clock import Clock
from app.image_gen import (
    PROVIDER_PRESETS,
    ImageGenService,
    list_references,
    select_references,
    translate_idea,
)
from app.main import create_app
from app.memory.db import Database
from clients.sync.control import Control
from clients.sync.pictures import picture_path


def _picture() -> bytes:
    output = BytesIO()
    Image.new("RGB", (20, 16), "#b8cbaa").save(output, "PNG")
    return output.getvalue()


PICTURE = _picture()
ENCODED = base64.b64encode(PICTURE).decode()
KEY = sha256(PICTURE).hexdigest()
SECRET = "private-test-image-provider-key"


@pytest.fixture
def settings(tmp_path: Path):
    return Settings(_env_file=None, data_dir=tmp_path, image_gen_api_key=SECRET, image_gen_enabled=True)


@pytest.fixture
def db(settings):
    database = Database(settings.db_path)
    try:
        yield database
    finally:
        database.close()


@pytest.fixture
def reference_dir(tmp_path):
    reference_dir = tmp_path / "image-refs"
    reference_dir.mkdir()
    for name in ("character_face", "outfit_casual", "outfit_guitar", "style_2_5d_1", "style_2_5d_2"):
        Image.new("RGB", (16, 24), "white").save(reference_dir / f"{name}.jpg")
    return reference_dir


def _service(settings, db, handler, *, models=None, world_id="private"):
    return ImageGenService(
        db, settings, models, Clock(settings.timezone, settings.sleep_start, settings.sleep_end),
        world_id=world_id, transport=httpx.MockTransport(handler),
    )


def _ok_minimax(_request):
    return httpx.Response(200, json={"data": {"image_base64": [ENCODED]}})


@pytest.mark.parametrize("idea", [
    "我看到了一家很舒服的街角小店，拍给你看看",
    "桌上放着一杯冰芒果汁，背景是午后小店",
    "我在咖啡店喝了芒果汁，玻璃杯上都是水珠",
    "想给你看看下雨时窗边的吉他琴头",
    "雨水沿着窗户流下来，书桌一角",
    "I saw a cozy corner shop with warm lights",
    "A glass of fresh mango juice on the cafe table",
    "A photo of her guitar headstock by the rain-streaked window",
])
async def test_auto_scenery_keeps_references_empty(tmp_path, reference_dir, idea):
    brief = await translate_idea(idea, activity="排练时抱着吉他", scene_context="夏季校服", mood="安静")
    assert (brief.style_mode, brief.include_character, brief.outfit) == ("scenery_pov", False, "none")
    assert "first-person" in brief.prompt
    assert "Wakaba Mutsumi" not in brief.prompt
    assert select_references(tmp_path, style_mode=brief.style_mode, include_character=brief.include_character) == []
    assert select_references(tmp_path, style_mode="scenery_pov", include_character=True) == []
    assert select_references(tmp_path, style_mode="photo_2_5d", include_character=False) == []


async def test_character_outfits_and_style_override(tmp_path, reference_dir):
    idea = "排练间隙坐在窗边，抱着吉他望窗外"
    brief = await translate_idea(idea)
    assert (brief.style_mode, brief.include_character, brief.outfit) == ("photo_2_5d", True, "guitar")
    assert "2D cel-shaded" in brief.prompt and "3D CGI" in brief.negative_prompt
    assert "pale mint-green eyebrows" in brief.prompt and "black eyebrows" in brief.negative_prompt
    selectors = {"include_character": True, "outfit": brief.outfit}
    assert [r["name"] for r in select_references(tmp_path, style_mode=brief.style_mode, **selectors)] == [
        "character_face.jpg", "outfit_guitar.jpg", "style_2_5d_1.jpg",
    ]
    assert [r["name"] for r in select_references(
        tmp_path, style_mode="photo_2_5d", include_character=True, outfit="casual", scene_hint="走在室外街道石阶上",
    )] == ["character_face.jpg", "outfit_casual.jpg", "style_2_5d_2.jpg"]
    anime = await translate_idea(idea + "，纯二次元")
    assert anime.style_mode == "anime_2d"
    assert anime.include_character
    assert [r["name"] for r in select_references(tmp_path, style_mode=anime.style_mode, **selectors)] == [
        "character_face.jpg", "outfit_guitar.jpg",
    ]
    assert [r["name"] for r in select_references(
        tmp_path, style_mode="photo_2_5d", include_character=True, outfit="school",
    )] == ["character_face.jpg", "outfit_casual.jpg", "style_2_5d_1.jpg"]
    assert (await translate_idea(idea, style_hint="scenery_pov")).include_character is False
    assert (await translate_idea("一杯冰芒果汁", style_hint="anime_2d")).include_character is True
    assert (await translate_idea("A first-person selfie by the window")).include_character is True
    pack = asdict(list_references(tmp_path))
    assert pack["character"]["ready"]
    assert not pack["outfits"]["school"]["ready"]


async def test_model_translation_and_scenery_safeguard():
    class Models:
        def is_available(self, name):
            return name == "chat"

        async def chat(self, slot, messages, *, json_mode, timeout):
            assert slot == "chat" and json_mode and timeout == 35.0
            assert json.loads(messages[1]["content"])["mood"] == "安静"
            return SimpleNamespace(text=json.dumps({
                "prompt": "A quiet musician against soft window light",
                "include_character": True, "style_mode": "photo_2_5d", "outfit": "casual",
                "aspect_ratio": "1:1", "summary": "窗边的琴手",
            }))

    brief = await translate_idea("窗边留个纪念", models=Models(), mood="安静")
    assert brief.summary == "窗边的琴手" and brief.aspect_ratio == "1:1"
    assert (await translate_idea("路过街角小店", models=Models(), mood="安静")).style_mode == "scenery_pov"
    forced = await translate_idea("窗边留个纪念", style_hint="scenery_pov", models=Models(), mood="安静")
    assert not forced.include_character

    async def outage(*args, **kwargs):
        raise httpx.ConnectError("offline")

    assert (await translate_idea("我在烤面包", models=SimpleNamespace(chat=outage))).style_mode == "photo_2_5d"


@pytest.mark.parametrize("idea", [
    "叠好的衣袖特写",
    "琴行货架上两排弦包装，手指捏着0.011那包",
    "挽起袖口的手腕特写",
])
async def test_partial_body_or_sleeve_forces_character_and_night_lighting(tmp_path, reference_dir, idea):
    brief = await translate_idea(
        idea,
        scene_context="家中（发生时间 2026-12-13T22:08:54+08:00）",
        mood="安稳",
    )
    assert brief.include_character is True and brief.style_mode == "photo_2_5d"
    assert "2D cel-shaded" in brief.prompt and "masculine" in brief.negative_prompt
    assert "photorealistic hands" in brief.negative_prompt
    assert "pitch-dark night sky" in brief.prompt and "daylight" in brief.negative_prompt
    refs = select_references(tmp_path, style_mode=brief.style_mode, include_character=brief.include_character, outfit=brief.outfit)
    assert [r["name"] for r in refs] == ["character_face.jpg", "outfit_casual.jpg", "style_2_5d_1.jpg"]

    day_brief = await translate_idea(
        "窗台上的便当盒",
        scene_context="教室（发生时间 2026-12-13T12:15:00+08:00）",
    )
    assert day_brief.include_character is False and day_brief.style_mode == "scenery_pov"
    assert "Natural daytime ambient lighting (12:15)" in day_brief.prompt
    assert "pitch-dark night sky" not in day_brief.prompt


@pytest.fixture
def public_dns(monkeypatch):
    original = socket.getaddrinfo

    def resolve(host, *args, **kwargs):
        return original("93.184.215.14" if host == "cdn.example" else host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", resolve)


@pytest.mark.parametrize(("provider", "response_kind"), [
    ("minimax", "base64"), ("minimax", "url"), ("minimax", "openai"),
    ("openai_compat", "base64"), ("openai_compat", "url"),
    ("qwen", "base64"), ("qwen", "url"),
    ("gemini", "base64"), ("gemini", "camelcase"),
])
async def test_provider_payload_and_response(settings, db, reference_dir, public_dns, provider, response_kind):
    preset = PROVIDER_PRESETS[provider]
    settings.image_gen_provider = provider
    settings.image_gen_base_url = preset["base_url"]
    settings.image_gen_model = preset["model"]
    location = "https://cdn.example/image.png?Signature=temporary"
    paths = []

    def check_refs(refs):
        assert len(refs) == 3
        assert all(ref.startswith("data:image/jpeg;base64,") for ref in refs)

    def handler(request):
        paths.append(request.url.path)
        if request.method == "GET":
            assert request.url.host == "93.184.215.14"
            assert request.headers["host"] == "cdn.example"
            assert request.url.params["Signature"] == "temporary"
            assert "authorization" not in request.headers
            return httpx.Response(200, content=PICTURE)

        body = json.loads(request.content)
        if provider != "gemini":
            assert request.headers["authorization"] == f"Bearer {SECRET}"
            assert body["model"] == settings.image_gen_model
        if provider == "minimax":
            assert request.url.path == "/v1/image_generation"
            assert body["aspect_ratio"] == "3:4" and body["size"] == "1536x2048"
            assert body["prompt_optimizer"] is False and body["response_format"] == "base64"
            assert all(ref["type"] == "character" for ref in body["subject_reference"])
            check_refs([ref["image_file"] for ref in body["subject_reference"]])
            if response_kind == "openai":
                return httpx.Response(200, json={"data": [{"b64_json": ENCODED}]})
            data = {"image_urls": [location]} if response_kind == "url" else {"image_base64": [ENCODED]}
            return httpx.Response(200, json={"data": data})
        if provider == "openai_compat":
            assert request.url.path == "/api/v3/images/generations"
            assert body["size"] == "1728x2304" and body["response_format"] == "b64_json" and body["n"] == 1
            check_refs(body["image"])
            record = {"url": location} if response_kind == "url" else {"b64_json": ENCODED}
            return httpx.Response(200, json={"data": [record]})
        if provider == "qwen":
            assert request.url.path == "/api/v1/services/aigc/multimodal-generation/generation"
            assert body["parameters"]["size"] == "1536*2048"
            parts = body["input"]["messages"][0]["content"]
            check_refs([part["image"] for part in parts[:-1]])
            assert "Wakaba Mutsumi" in parts[-1]["text"]
            result = {"image": location} if response_kind == "url" else {"image": f"data:image/png;base64,{ENCODED}"}
            return httpx.Response(200, json={"output": {"choices": [{"message": {"content": [result]}}]}})

        assert request.url.path == f"/v1beta/models/{settings.image_gen_model}:generateContent"
        assert request.url.params["key"] == SECRET
        assert body["generationConfig"] == {
            "responseModalities": ["IMAGE"], "imageConfig": {"aspectRatio": "3:4"},
        }
        parts = body["contents"][0]["parts"]
        assert all(part["inline_data"]["mime_type"] == "image/jpeg" for part in parts[:-1])
        assert len(parts) == 4 and "Wakaba Mutsumi" in parts[-1]["text"]
        field, mime = ("inlineData", "mimeType") if response_kind == "camelcase" else ("inline_data", "mime_type")
        result = {field: {mime: "image/png", "data": ENCODED}}
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "done"}, result]}}]})

    service = _service(settings, db, handler)
    result = await service.generate("夏季校服，抱着吉他坐在窗边")
    assert result["ok"], result["error"]
    assert result["picture_key"] == KEY
    assert picture_path(settings.data_dir, KEY).read_bytes() == PICTURE
    assert service.recent_records()[0]["id"] == result["id"]
    assert len(paths) == (2 if response_kind == "url" else 1)


@pytest.mark.parametrize("provider", ["minimax", "qwen", "openai_compat", "gemini"])
async def test_scenery_requests_never_send_images(settings, db, reference_dir, provider):
    preset = PROVIDER_PRESETS[provider]
    settings.image_gen_provider = provider
    settings.image_gen_model = preset["model"]
    settings.image_gen_base_url = preset["base_url"]

    def handler(request):
        body = json.loads(request.content)
        assert "data:image" not in request.content.decode()
        assert not {"subject_reference", "image", "images"} & set(body)
        if provider == "gemini":
            assert list(body["contents"][0]["parts"][0]) == ["text"]
            part = {"inlineData": {"mimeType": "image/png", "data": ENCODED}}
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [part]}}]})
        if provider == "qwen":
            assert list(body["input"]["messages"][0]["content"][0]) == ["text"]
        return httpx.Response(200, json={"data": [{"b64_json": ENCODED}]})

    result = await _service(settings, db, handler).generate("桌上的冰芒果汁")
    assert result["ok"] and result["references_used"] == []


async def test_minimax_h3_falls_back_on_missing_legacy_endpoint(settings, db, reference_dir):
    paths = []

    def handler(request):
        paths.append(request.url.path)
        if request.url.path.endswith("/image_generation"):
            return httpx.Response(404)
        body = json.loads(request.content)
        assert len(body["images"]) == 3
        assert all(ref["image_url"].startswith("data:image/jpeg") for ref in body["images"])
        return httpx.Response(200, json={"data": [{"b64_json": ENCODED}]})

    result = await _service(settings, db, handler).generate("我抱着吉他")
    assert result["ok"]
    assert paths == ["/v1/image_generation", "/v1/images/edits"]


async def test_qwen_compatible_mode(settings, db):
    settings.image_gen_provider = "qwen"
    settings.image_gen_base_url = "https://example.org/compatible-mode/v1"
    settings.image_gen_model = "qwen-image-3.0"

    def handler(request):
        assert request.url.path == "/compatible-mode/v1/images/generations"
        assert json.loads(request.content)["size"] == "2048*1536"
        return httpx.Response(200, json={"data": [{"b64_json": ENCODED}]})

    assert (await _service(settings, db, handler).generate("窗上的雨珠"))["ok"]


async def test_qwen_token_plan_guard_and_provider_error_details(settings, db):
    settings.image_gen_provider = "qwen"
    settings.image_gen_base_url = "https://dashscope.aliyuncs.com/api/v1"
    settings.image_gen_model = "qwen-image-3.0-pro"
    settings.image_gen_api_key = "sk-sp-test-token-plan-key-1234567890"
    calls = []

    def handler(request):
        calls.append(str(request.url))
        return httpx.Response(
            404,
            json={"code": "InvalidParameter", "message": "Model not exist for sk-sp-secret1234567890"},
        )

    blocked = await _service(settings, db, handler).generate("窗上的雨珠")
    assert not blocked["ok"] and not calls
    assert "token-plan.maas.qianwenaiapi.com" in blocked["error"]

    settings.image_gen_base_url = "https://token-plan.maas.qianwenaiapi.com/api/v1"
    failed = await _service(settings, db, handler).generate("窗上的雨珠")
    assert not failed["ok"] and len(calls) == 1
    assert "HTTP 404" in failed["error"] and "Model not exist" in failed["error"]
    assert "sk-sp-secret1234567890" not in failed["error"]


async def test_download_rechecks_redirect_and_pillow_validation(settings, db, public_dns):
    calls = []

    def handler(request):
        calls.append(request.method)
        if request.method == "POST":
            return httpx.Response(200, json={"data": {"image_urls": ["https://cdn.example/img"]}})
        return httpx.Response(302, headers={"location": "https://127.0.0.1/private"})

    service = _service(settings, db, handler)
    failed = await service.generate("窗上的雨珠")
    assert calls == ["POST", "GET"] and not failed["ok"]
    assert "非公网" in failed["error"]
    assert service.usage_today()["countToday"] == 0
    broken = base64.b64encode(b"not an image").decode()
    service = _service(settings, db, lambda _: httpx.Response(200, json={"data": [{"b64_json": broken}]}))
    failed = await service.generate("窗上的雨珠")
    assert failed["id"] and not failed["ok"] and not failed["picture_key"]


async def test_quota_is_concurrent_and_persists_after_delete(settings, db):
    settings.image_gen_daily_max = 1
    calls = []

    async def handler(request):
        calls.append(request)
        await asyncio.sleep(0.01)
        return _ok_minimax(request)

    service = _service(settings, db, handler)
    results = await asyncio.gather(*(service.generate("窗上的雨珠", source="auto") for _ in range(2)))
    assert [result["ok"] for result in results] == [True, False]
    assert len(calls) == 1
    assert "张数" in results[1]["error"]
    assert service.delete_record(results[0]["id"])
    assert not service.recent_records()
    assert not picture_path(settings.data_dir, KEY).exists()
    assert service.usage_today()["countToday"] == 1
    assert not (await service.generate("窗上的雨珠", source="moments"))["ok"]
    tomorrow = service.clock.start_of_day() + timedelta(days=1)
    assert service.usage_today(tomorrow)["canAutoGenerate"]


async def test_budget_checks_next_image_and_testbench_still_logs_cost(settings, db):
    settings.image_gen_daily_budget_cny = 0.25
    service = _service(settings, db, _ok_minimax)
    assert (await service.generate("窗上的雨珠", source="auto"))["ok"]
    blocked = await service.generate("桌上的芒果汁", source="auto")
    assert not blocked["ok"] and "预算" in blocked["error"]
    settings.image_gen_enabled = False
    forced = await service.generate("桌上的芒果汁", source="testbench", force=True)
    assert forced["ok"]
    assert forced["usage"]["countToday"] == 2
    assert forced["usage"]["estimatedCostTodayCny"] == 0.30
    assert service.recent_records()[0]["estimated_cost_cny"] == 0.15
    settings.image_gen_api_key = ""
    assert "API Key" in (await service.generate("窗上的雨珠", source="testbench", force=True))["error"]


async def test_daily_usage_uses_local_midnight_and_world(settings, db):
    service = _service(settings, db, _ok_minimax)
    now = datetime(2026, 11, 1, 23, 59, tzinfo=service.clock.tz)
    service.clock.now = lambda: now
    assert (await service.generate("桌上的芒果汁"))["ok"]
    assert service.usage_today(now)["countToday"] == 1
    assert service.usage_today(now + timedelta(minutes=1))["countToday"] == 0
    assert _service(settings, db, _ok_minimax, world_id="other").usage_today(now)["countToday"] == 0


async def test_deletion_keeps_duplicate_and_companion_event_pictures(settings, db):
    service = _service(settings, db, _ok_minimax)
    first = await service.generate("芒果汁")
    second = await service.generate("街角小店")
    assert service.delete_record(first["id"])
    path = picture_path(settings.data_dir, KEY)
    assert path.exists()
    pair_dir = settings.data_dir / "client-pair"
    pair_dir.mkdir()
    control = Control(pair_dir / "control.db")
    with control.transaction() as connection:
        connection.execute(
            "INSERT INTO events(id, body, state) VALUES (?, ?, ?)",
            ("message", json.dumps({"picture": KEY}), "done"),
        )
    assert service.delete_record(second["id"])
    assert path.is_file()
    assert service.recent_records() == []
    assert service.usage_today()["estimatedCostTodayCny"] == 0.30


def test_admin_routes_config_masking_and_prompt_override(settings, db, reference_dir):
    settings.admin_token = "test-admin-token"
    requests = []

    def handler(request):
        requests.append(json.loads(request.content))
        return _ok_minimax(request)

    service = _service(settings, db, handler)
    app = create_app()
    app.dependency_overrides[get_context] = lambda: SimpleNamespace(
        settings=settings, image_gen=service, memory=SimpleNamespace(world_id=service.world_id),
        config_store=SimpleNamespace(overridden_keys=lambda: set()),
    )
    client = TestClient(app, headers={"X-Admin-Token": settings.admin_token})
    prefix = "/api/image-gen"
    assert TestClient(app).get(f"{prefix}/status").status_code == 401
    assert client.get("/image-gen").status_code == 200
    before = client.get(f"{prefix}/status")
    assert before.status_code == 200 and SECRET not in before.text
    assert before.json()["apiKeyConfigured"]
    assert before.json()["recent"] == []
    assert set(before.json()["presets"]) == set(PROVIDER_PRESETS)
    assert before.json()["references"]["character"]["preview_url"].startswith(f"{prefix}/refs/character_face.jpg?v=")
    upload = client.post(f"{prefix}/refs/outfit_school.jpg", json={"data": ENCODED})
    assert upload.status_code == 200 and upload.json()["references"]["outfits"]["school"]["ready"]
    assert client.post(f"{prefix}/refs/unknown.jpg", json={"data": ENCODED}).status_code == 422

    preview = client.post(f"{prefix}/translate", json={"idea": "冰芒果汁放在小店桌上"}).json()
    assert preview["brief"]["style_mode"] == "scenery_pov" and preview["references_selected"] == []
    assert not requests
    assert client.post(f"{prefix}/test", json={"idea": " "}).status_code == 422
    assert client.get(f"{prefix}/refs/character_face.jpg").headers["content-type"] == "image/jpeg"
    assert client.get(f"{prefix}/refs/%2e%2e%2fanything.jpg").status_code == 404
    assert client.get(f"{prefix}/refs/unknown.jpg").status_code == 404
    assert client.get(f"{prefix}/picture/not-a-hash").status_code == 422

    result = client.post(f"{prefix}/test", json={
        "idea": "冰芒果汁放在小店桌上", "prompt_override": "Condensation catches the afternoon light",
    }).json()
    assert result["ok"] and result["record"]["picture_key"] == KEY
    assert result["record"]["references_used"] == []
    assert requests[0]["prompt"] == result["record"]["prompt"]
    assert "Condensation catches the afternoon light" in requests[0]["prompt"]
    assert "Keep the frame entirely free of people" in requests[0]["prompt"]
    assert client.get(f"{prefix}/picture/{KEY}").content == PICTURE
    assert client.get(f"{prefix}/picture/{KEY}?thumbnail=true").headers["content-type"] == "image/webp"
    assert client.get(f"{prefix}/status").json()["recent"][0]["source"] == "testbench"
    assert client.delete(f"{prefix}/records/{result['record']['id']}").json() == {"ok": True}
    assert client.get(f"{prefix}/picture/{KEY}").status_code == 404

    assert CONFIG_FIELDS["image_gen_api_key"].secret
    assert settings.export_config(mask_secrets=True)["image_gen_api_key"] != SECRET
    assert SECRET not in client.get("/api/config/export").text
    settings.apply_config({"image_gen_api_key": ""})
    assert settings.image_gen_api_key == SECRET



def test_daytime_idea_overrides_leaked_midnight_event_timestamp():
    from datetime import datetime, timedelta, timezone

    from app.image_gen import _heuristic_brief

    tz = timezone(timedelta(hours=8))
    brief = _heuristic_brief(
        "无人物无手入镜。不锈钢水壶嘴冒着白气，背景虚化处可见便当盒隔层",
        scene_context="自己的房间（发生时间 2026-12-14T00:00:00+08:00）",
        now=datetime(2026, 12, 14, 12, 9, tzinfo=tz),
    )
    assert "Strict nighttime lighting" not in brief.prompt
    assert "Natural daytime ambient lighting (12:09)" in brief.prompt
    assert "2026-12-14T00:00:00" not in brief.prompt


def test_moments_drops_unrelated_midnight_event_when_posting_noon_bento():
    from datetime import datetime, timedelta, timezone

    from app.companion.moments import _event_matches_post

    tz = timezone(timedelta(hours=8))
    stale_night_event = {
        "id": 4577,
        "at": "2026-12-14T00:00:00+08:00",
        "note": "台灯只开了一盏，光打在谱架上那页。铅笔削得不太尖，在换气记号旁边画了一个小圈。窗外雪化在玻璃上。",
        "location": "自己的房间",
        "photo_cue": "",
        "micro_hook": "第三处换气记号",
    }
    matched_night_event = {**stale_night_event}
    now_noon = datetime(2026, 12, 14, 12, 9, tzinfo=tz)

    assert not _event_matches_post(
        stale_night_event,
        "水开了。袖口折得齐整。",
        "无人物无手入镜。不锈钢水壶嘴冒着白气，背景虚化处可见便当盒隔层",
        "把便当的隔层一格格打开",
        "月之森",
        now_noon,
    )
    assert _event_matches_post(
        matched_night_event,
        "谱架上的换气记号多画了个圈。",
        "台灯下的谱架和铅笔",
        "把便当的隔层一格格打开",
        "月之森",
        now_noon,
    )
