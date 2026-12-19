"""识图：下载、识别、缓存、降级。"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from app.llm.client import ChatResult
from app.qq.media import MediaCache
from app.qq.models import ImageRef, IncomingMessage
from app.vision.recognize import VISION_UNAVAILABLE_PROMPT, VisionResult, VisionService

# 一张 1x1 的合法 PNG，用来当"真实图片字节"
PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 64
GIF_BYTES = b"GIF89a" + b"\x00" * 32
WEBP_BYTES = b"RIFF\x00\x00\x00\x00WEBP" + b"\x00" * 16

VISION_JSON = json.dumps(
    {
        "kind": "截图",
        "description": "一张手机截图，显示的是聊天界面，右下角有一个绿色按钮。",
        "text_in_image": "今天要交报告",
        "notable": ["时间是晚上 11 点", "电量只剩 8%"],
        "app_or_game": "微信",
    },
    ensure_ascii=False,
)


@dataclass
class FakeModels:
    script: list[str] = field(default_factory=list)
    calls: list[list[dict[str, Any]]] = field(default_factory=list)
    kwargs: list[dict[str, Any]] = field(default_factory=list)
    vision_available: bool = True

    def is_available(self, name: str) -> bool:
        return self.vision_available and name == "vision"

    async def chat(self, name: str, messages: list[dict[str, Any]], **kwargs: Any) -> ChatResult:
        self.calls.append(messages)
        self.kwargs.append(kwargs)
        text = self.script.pop(0) if self.script else VISION_JSON
        return ChatResult(text=text, model="fake-vl", prompt_tokens=200, completion_tokens=60)


@dataclass
class FakeClient:
    """假 OneBot 客户端：get_image 返回一个本地文件路径。"""

    path: Path | None = None

    async def get_image(self, file: str) -> str:
        del file
        return str(self.path) if self.path else ""


@pytest.fixture
def cache(tmp_path: Path) -> MediaCache:
    return MediaCache(tmp_path / "media")


@pytest.fixture
def service(tmp_path: Path, cache: MediaCache) -> VisionService:
    image = tmp_path / "incoming.png"
    image.write_bytes(PNG_BYTES)
    return VisionService(
        models=FakeModels(),  # type: ignore[arg-type]
        client=FakeClient(image),  # type: ignore[arg-type]
        cache=cache,
    )


def _message(*images: ImageRef) -> IncomingMessage:
    return IncomingMessage(
        message_id=1,
        user_id=100,
        self_id=200,
        message_type="private",
        text="",
        segments=[],
        images=list(images),
        sender_name="小林",
        timestamp=0,
    )


class TestMimeSniffing:
    def test_detects_png(self) -> None:
        from app.vision.recognize import _guess_mime

        assert _guess_mime(PNG_BYTES) == "image/png"

    def test_detects_jpeg(self) -> None:
        from app.vision.recognize import _guess_mime

        assert _guess_mime(JPEG_BYTES) == "image/jpeg"

    def test_detects_gif(self) -> None:
        from app.vision.recognize import _guess_mime

        assert _guess_mime(GIF_BYTES) == "image/gif"

    def test_detects_webp(self) -> None:
        from app.vision.recognize import _guess_mime

        assert _guess_mime(WEBP_BYTES) == "image/webp"

    def test_unknown_falls_back_to_png(self) -> None:
        from app.vision.recognize import _guess_mime

        assert _guess_mime(b"random bytes") == "image/png"


class TestJsonExtraction:
    def test_plain(self) -> None:
        from app.vision.recognize import _extract_json

        assert _extract_json('{"a": 1}') == {"a": 1}

    def test_fenced(self) -> None:
        from app.vision.recognize import _extract_json

        assert _extract_json('```json\n{"a": 1}\n```') == {"a": 1}

    def test_with_chatter(self) -> None:
        from app.vision.recognize import _extract_json

        assert _extract_json('好的：\n{"a": 1}') == {"a": 1}

    def test_garbage(self) -> None:
        from app.vision.recognize import _extract_json

        assert _extract_json("没有 json") == {}
        assert _extract_json("") == {}


class TestDescribe:
    async def test_local_file_is_described(self, service: VisionService) -> None:
        result = await service.describe_image(ImageRef(url="", file="x.png"))
        assert result.ok
        assert result.kind == "截图"
        assert "聊天界面" in result.description
        assert result.text_in_image == "今天要交报告"
        assert result.app_or_game == "微信"
        assert not result.from_cache

    async def test_prompt_lists_all_fields(self, service: VisionService) -> None:
        await service.describe_image(ImageRef(file="x.png"))
        models: FakeModels = service.models  # type: ignore[assignment]
        system = models.calls[0][0]["content"]
        for fragment in ("kind", "description", "text_in_image", "notable", "app_or_game", "不要推测"):
            assert fragment in system

    async def test_image_is_sent_as_data_uri(self, service: VisionService) -> None:
        await service.describe_image(ImageRef(file="x.png"))
        models: FakeModels = service.models  # type: ignore[assignment]
        content = models.calls[0][1]["content"]
        image_part = next(part for part in content if part["type"] == "image_url")
        assert image_part["image_url"]["url"].startswith("data:image/png;base64,")

    async def test_missing_file_degrades(self, tmp_path: Path, cache: MediaCache) -> None:
        service = VisionService(
            models=FakeModels(),  # type: ignore[arg-type]
            client=FakeClient(None),  # type: ignore[arg-type]
            cache=cache,
        )
        result = await service.describe_image(ImageRef(file="missing.png"))
        assert not result.ok
        assert result.error
        assert service.stats["failed"] == 1

    async def test_non_json_reply_falls_back_to_text(self, tmp_path: Path, cache: MediaCache) -> None:
        image = tmp_path / "a.png"
        image.write_bytes(PNG_BYTES)
        models = FakeModels(script=["这是一张风景照片，天很蓝。"])
        service = VisionService(models=models, client=FakeClient(image), cache=cache)  # type: ignore[arg-type]

        result = await service.describe_image(ImageRef(file="a.png"))
        assert result.ok
        assert "风景" in result.description
        assert result.kind == "图片"

    async def test_empty_reply_is_an_error(self, tmp_path: Path, cache: MediaCache) -> None:
        image = tmp_path / "a.png"
        image.write_bytes(PNG_BYTES)
        models = FakeModels(script=[""])
        service = VisionService(models=models, client=FakeClient(image), cache=cache)  # type: ignore[arg-type]
        result = await service.describe_image(ImageRef(file="a.png"))
        assert not result.ok


class TestCaching:
    async def test_second_call_hits_cache(self, service: VisionService) -> None:
        first = await service.describe_image(ImageRef(file="x.png"))
        second = await service.describe_image(ImageRef(file="x.png"))

        assert not first.from_cache
        assert second.from_cache
        assert second.description == first.description
        assert service.stats["described"] == 1
        assert service.stats["cached"] == 1

        models: FakeModels = service.models  # type: ignore[assignment]
        assert len(models.calls) == 1  # 只调了一次模型

    async def test_cache_key_follows_content(self, tmp_path: Path, cache: MediaCache) -> None:
        first_file = tmp_path / "a.png"
        first_file.write_bytes(PNG_BYTES)
        models = FakeModels()
        service = VisionService(models=models, client=FakeClient(first_file), cache=cache)  # type: ignore[arg-type]

        await service.describe_image(ImageRef(file="a.png"))
        # 换个文件名但内容相同 —— 仍然命中缓存
        second_file = tmp_path / "b.png"
        second_file.write_bytes(PNG_BYTES)
        service.client = FakeClient(second_file)  # type: ignore[assignment]
        cached = await service.describe_image(ImageRef(file="b.png"))

        assert cached.from_cache
        assert len(models.calls) == 1

    async def test_corrupt_cache_is_ignored(self, tmp_path: Path, cache: MediaCache) -> None:
        image = tmp_path / "a.png"
        image.write_bytes(PNG_BYTES)
        import hashlib

        key = hashlib.sha256(PNG_BYTES).hexdigest()[:32]
        (cache.directory / f"{key}.vision.json").write_text("{ 坏掉的 json", encoding="utf-8")

        models = FakeModels()
        service = VisionService(models=models, client=FakeClient(image), cache=cache)  # type: ignore[arg-type]
        result = await service.describe_image(ImageRef(file="a.png"))

        assert result.ok
        assert not result.from_cache
        assert len(models.calls) == 1


class TestMessageHandling:
    async def test_skips_when_vision_unconfigured(self, tmp_path: Path, cache: MediaCache) -> None:
        image = tmp_path / "a.png"
        image.write_bytes(PNG_BYTES)
        models = FakeModels(vision_available=False)
        service = VisionService(models=models, client=FakeClient(image), cache=cache)  # type: ignore[arg-type]

        assert await service.describe_message(_message(ImageRef(file="a.png"))) == []
        assert service.stats["skipped"] == 1

    async def test_skips_when_disabled(self, tmp_path: Path, cache: MediaCache) -> None:
        image = tmp_path / "a.png"
        image.write_bytes(PNG_BYTES)
        models = FakeModels()
        service = VisionService(
            models=models, client=FakeClient(image), cache=cache, enabled=False  # type: ignore[arg-type]
        )
        assert await service.describe_message(_message(ImageRef(file="a.png"))) == []
        assert models.calls == []

    async def test_no_images_is_noop(self, service: VisionService) -> None:
        assert await service.describe_message(_message()) == []

    async def test_respects_max_images(self, tmp_path: Path, cache: MediaCache) -> None:
        image = tmp_path / "a.png"
        image.write_bytes(PNG_BYTES)
        service = VisionService(
            models=FakeModels(),  # type: ignore[arg-type]
            client=FakeClient(image),  # type: ignore[arg-type]
            cache=cache,
            max_images=2,
        )
        results = await service.describe_message(_message(*[ImageRef(file="a.png") for _ in range(5)]))
        assert len(results) == 2


class TestPromptRendering:
    def test_full_description(self) -> None:
        result = VisionResult(
            description="一张手机截图，显示聊天界面。",
            kind="截图",
            text_in_image="今天要交报告",
            notable=["时间是晚上 11 点"],
            app_or_game="微信",
        )
        text = result.to_prompt()
        assert text.startswith("（他发来一张截图：")
        assert "微信" in text
        assert "今天要交报告" in text
        assert text.endswith("）")

    def test_failed_result_becomes_placeholder(self) -> None:
        assert VisionResult(error="下载失败").to_prompt() == VISION_UNAVAILABLE_PROMPT

    def test_minimal_result(self) -> None:
        text = VisionResult(description="一只猫。").to_prompt()
        assert "一只猫" in text
        assert "看起来是" not in text

    def test_long_ocr_is_truncated(self) -> None:
        result = VisionResult(description="x", text_in_image="字" * 1000)
        assert len(result.to_prompt()) < 400


class TestSnapshot:
    def test_fields(self, service: VisionService) -> None:
        snapshot = service.snapshot()
        assert snapshot["available"] is True
        assert snapshot["enabled"] is True
        assert snapshot["maxImages"] == 3
        assert "described" in snapshot


class TestTimeoutBudget:
    """识图是可选的锦上添花，不能把回复卡住。

    上游挂住时，原来每张图最多 3 次 × 120s，三张图 ≈ 18 分钟才降级成占位符——
    这期间他一条回复都收不到。
    """

    async def test_slow_vision_is_cut_off(self, service, monkeypatch) -> None:
        import asyncio

        from app.vision import recognize

        async def slow_describe(image):  # noqa: ARG001
            await asyncio.sleep(5)
            return VisionResult(description="不该走到这里")

        monkeypatch.setattr(recognize, "DESCRIBE_BUDGET_SECONDS", 0.05)
        monkeypatch.setattr(service, "describe_image", slow_describe)

        results = await asyncio.wait_for(
            service.describe_message(_message(ImageRef(file="x"))), timeout=2.0
        )

        assert len(results) == 1 and not results[0].ok
        assert "不要推测图片内容" in results[0].to_prompt()
        assert service.stats["failed"] >= 1

    async def test_vision_call_allows_sixty_seconds_without_retries(self, service: VisionService) -> None:
        await service.describe_message(_message(ImageRef(file="x")))

        call = service.models.kwargs[0]  # type: ignore[attr-defined]
        assert call["timeout"] == 60.0
        assert call["retries"] == 0

    @pytest.mark.parametrize("raw,reason", [
        ('{"description":"一只猫"}', "length"),
        ('{"description":"一只猫', ""),
    ])
    async def test_incomplete_description_is_not_used_or_cached(self, service, monkeypatch, raw, reason):
        async def chat(*args, **kwargs):
            return ChatResult(text=raw, finish_reason=reason)

        monkeypatch.setattr(service.models, "chat", chat)
        result = await service.describe_image(ImageRef(file="x"))
        assert not result.ok and not result.description
        assert "未取得可靠的画面描述" in result.to_prompt()
        assert service.stats["described"] == 0
