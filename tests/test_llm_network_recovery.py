"""国内直连网络策略：忽略代理、保留故障诊断与有限重试。"""
import errno
import json

import httpx
import pytest

from app.config import LLMSlot
from app.llm.client import LLMClient, LLMError, connection_detail

URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"


def slot():
    return LLMSlot(base_url=URL, api_key="test-secret", model="qwen-test")


@pytest.mark.parametrize("unsupported", [
    ("response_format",), ("reasoning_effort",), ("response_format", "reasoning_effort"),
])
async def test_parameter_downgrades_are_reissued_with_zero_retries(monkeypatch, unsupported):
    requests = []

    def handle(request):
        requests.append(json.loads(request.content))
        for parameter in unsupported:
            if parameter in requests[-1]:
                return httpx.Response(400, text=f"unsupported parameter: {parameter}")
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    client = LLMClient()
    await client._client.aclose()
    monkeypatch.setattr(client, "_client", httpx.AsyncClient(transport=httpx.MockTransport(handle)))
    try:
        result = await client.chat(
            slot().model_copy(update={"reasoning_effort": "low", "enable_thinking": True}),
            [], json_mode=True, retries=0,
        )
        assert result.text == "{}"
        assert result.attempts == len(requests) == len(unsupported) + 1
        assert result.dropped_parameters == list(unsupported)
        for initial, parameter, downgraded in zip(requests[:-1], unsupported, requests[1:], strict=True):
            assert initial[parameter]
            assert downgraded == {key: value for key, value in initial.items() if key != parameter}
        assert requests[-1]["enable_thinking"] is True
    finally:
        await client.close()


async def test_compatibility_reissue_keeps_transport_retry(monkeypatch):
    client = LLMClient()
    calls = []

    async def post(*args, **kwargs):
        calls.append(dict(kwargs["json"]))
        if len(calls) == 1:
            return httpx.Response(400, text="response_format unsupported")
        if len(calls) == 2:
            return httpx.Response(503)
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    async def backoff(attempt):
        assert attempt == 0

    monkeypatch.setattr(client, "_post", post)
    monkeypatch.setattr(client, "_backoff", backoff)
    try:
        result = await client.chat(slot(), [], json_mode=True, retries=1)
        assert result.attempts == len(calls) == 3
        assert calls[1] == calls[2]
        assert "response_format" not in calls[2]
    finally:
        await client.close()


async def test_chat_and_embeddings_ignore_environment_proxy(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:1")
    original = httpx.AsyncClient
    options, requests = [], []

    def handler(request):
        requests.append(request)
        if request.url.path.endswith("embeddings"):
            return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.1, 0.2]}]})
        return httpx.Response(200, json={"choices": [{"message": {"content": "好。"}}]})

    def factory(**kwargs):
        options.append(kwargs)
        return original(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)
    client = LLMClient()
    try:
        assert (await client.chat(slot(), [{"role": "user", "content": "synthetic"}], retries=0)).text == "好。"
        assert await client.embed(slot(), ["test"], retries=0) == [[0.1, 0.2]]
        assert len(options) == 1 and options[0]["trust_env"] is False
        assert len(requests) == 2 and all(r.url.host == "dashscope.aliyuncs.com" for r in requests)
    finally:
        await client.close()


@pytest.mark.parametrize("error", [httpx.ReadTimeout("already sent"), httpx.RemoteProtocolError("already sent"),
                                   httpx.ConnectError("unavailable")])
async def test_failure_does_not_switch_back_to_system_proxy(error):
    client = LLMClient()
    calls = []

    async def broken(*args, **kwargs):
        calls.append(args)
        raise error

    client._client.post = broken
    try:
        with pytest.raises(LLMError):
            await client.chat(slot(), [], retries=0)
        assert len(calls) == 1
    finally:
        await client.close()


async def test_http_auth_error_is_not_retried():
    client = LLMClient()
    calls = []

    async def denied(*args, **kwargs):
        calls.append(args)
        return httpx.Response(401, text="invalid key")

    client._client.post = denied
    try:
        with pytest.raises(LLMError) as exc:
            await client.chat(slot(), [], retries=2)
        assert exc.value.status == 401 and len(calls) == 1
    finally:
        await client.close()


def test_error_diagnostic_retains_os_code_without_secret_text():
    root = OSError(errno.ECONNREFUSED, "secret credentials")
    error = httpx.ConnectError("secret request")
    error.__cause__ = ExceptionGroup("secret group", [root])
    detail = connection_detail(error)
    assert "os=" in detail and "secret" not in detail


async def test_embedding_last_failure_has_no_sleep(monkeypatch):
    client = LLMClient()

    async def broken(*args, **kwargs):
        raise httpx.ConnectError("offline")

    async def forbidden(*args):
        pytest.fail("no backoff after final attempt")

    client._client.post = broken
    monkeypatch.setattr(client, "_backoff", forbidden)
    try:
        with pytest.raises(LLMError):
            await client.embed(slot(), ["test"], retries=0)
    finally:
        await client.close()


async def test_close_releases_direct_pool():
    client = LLMClient()
    await client.close()
    assert client._client.is_closed
    with pytest.raises(RuntimeError):
        await client._post(URL)
