from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from app.qq.client import OneBotClient
from app.qq.models import ImageRef
from app.vision.recognize import MAX_IMAGE_BYTES, VisionService
from tests.test_vision import PNG_BYTES


@pytest.fixture
def downloader(monkeypatch):
    responses = {}
    calls = []
    original = httpx.AsyncClient

    def handler(request):
        calls.append(str(request.url))
        code, body = responses[str(request.url)]
        return httpx.Response(code, content=body)

    monkeypatch.setattr("app.vision.recognize.httpx.AsyncClient",
                        lambda **kwargs: original(**kwargs, transport=httpx.MockTransport(handler)))
    return responses, calls


def service(path):
    client = SimpleNamespace(get_image=AsyncMock(return_value=str(path)))
    return VisionService(models=None, client=client, cache=None)


@pytest.mark.parametrize("status", [400, 403, 404])
async def test_expired_link_recovers_from_qq_file(tmp_path, downloader, status):
    image = tmp_path / "native.png"
    image.write_bytes(PNG_BYTES)
    responses, calls = downloader
    url = "https://gchat.qpic.cn/download?rkey=secret"
    responses[url] = (status, b"url expired")
    vision = service(image)
    assert await vision._fetch(ImageRef(file="qq-file-id", url=url)) == PNG_BYTES
    vision.client.get_image.assert_awaited_once_with("qq-file-id")
    assert calls == [url]


async def test_valid_url_needs_no_qq_call(downloader):
    responses, _ = downloader
    responses["https://img.test/a"] = (200, PNG_BYTES)
    vision = service("unused")
    assert await vision._fetch(ImageRef(url="https://img.test/a")) == PNG_BYTES
    vision.client.get_image.assert_not_awaited()


async def test_qq_can_return_refreshed_url(downloader):
    responses, calls = downloader
    responses.update({"https://img.test/old": (400, b"expired"), "https://img.test/new": (200, PNG_BYTES)})
    vision = service("https://img.test/new")
    assert await vision._fetch(ImageRef(file="id", url="https://img.test/old")) == PNG_BYTES
    assert calls == ["https://img.test/old", "https://img.test/new"]


async def test_same_dead_url_is_not_retried_or_leaked(downloader):
    responses, calls = downloader
    url = "https://gchat.qpic.cn/download?rkey=secret"
    responses[url] = (400, b"expired")
    vision = service(url)
    result = await vision.describe_image(ImageRef(file="id", url=url))
    assert not result.ok and "HTTP 400" in result.error
    assert "secret" not in result.error and "https://" not in result.error
    assert len(calls) == 1


async def test_qq_failure_keeps_placeholder(downloader):
    responses, _ = downloader
    responses["https://img.test/old"] = (400, b"expired")
    vision = service("unused")
    vision.client.get_image.side_effect = RuntimeError("sensitive raw response")
    result = await vision.describe_image(ImageRef(file="id", url="https://img.test/old"))
    assert not result.ok and "未取得可靠的画面描述" in result.to_prompt()
    assert "sensitive" not in result.error


@pytest.mark.parametrize("remote", [True, False])
async def test_size_limit_applies_to_both_sources(tmp_path, downloader, remote):
    data = b"x" * (MAX_IMAGE_BYTES + 1)
    if remote:
        downloader[0]["https://img.test/large"] = (200, data)
        source = "https://img.test/large"
    else:
        image = tmp_path / "large.png"
        image.write_bytes(data)
        source = str(image)
    with pytest.raises(RuntimeError, match="8 MB"):
        await VisionService._read_image_source(source)


async def test_cancel_is_not_swallowed(downloader):
    import asyncio

    vision = service("unused")
    vision.client.get_image.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await vision._fetch(ImageRef(file="id"))


@pytest.mark.parametrize("exists", [True, False])
async def test_onebot_chooses_accessible_local_or_url(tmp_path, exists):
    image = tmp_path / "native.png"
    if exists:
        image.write_bytes(PNG_BYTES)
    client = OneBotClient(mode="reverse")
    client.call = AsyncMock(return_value={"file": str(image), "url": "https://img.test/fresh"})
    assert await client.get_image("id") == (str(image) if exists else "https://img.test/fresh")
    client.call.assert_awaited_once_with("get_image", {"file": "id"}, timeout=10.0, retries=0)
