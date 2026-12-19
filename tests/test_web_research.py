from datetime import UTC

import pytest

from app.companion.web_research import evidence, public_url


def test_search_results_are_distinct_from_extracted_pages():
    url = "https://www.python.org/downloads/"
    search = {"type": "web_search_call", "status": "completed", "action": {"sources": [{"url": url}]}}
    data = {"output": [search, {"type": "message", "content": [{"text": "我读过了"}]}]}
    assert evidence(data, "") == ([url], [])
    with pytest.raises(ValueError):
        evidence(data, url)
    extract = {
        "type": "web_extractor_call",
        "status": "completed",
        "urls": [url],
        "output": "Failed to fetch page",
    }
    data["output"].append(extract)
    with pytest.raises(ValueError):
        evidence(data, url)
    extract["output"] = "页面实际提取的文本"
    sources, pages = evidence(data, url)
    assert sources == [url] and pages == [{"urls": [url], "extract": extract["output"]}]
    with pytest.raises(ValueError):
        evidence(data, "https://www.python.org/about/")


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost/a",
        "https://127.0.0.1/a",
        "file:///secret",
        "https://example.org/a?access_token=private",
        "https://me:pass@example.org/",
    ],
)
def test_web_tool_requires_public_url(url):
    assert not public_url(url)


@pytest.mark.parametrize("glance", [False, True], ids=["runtime", "glance"])
async def test_research_records_evidence_and_usage(db, tmp_path, monkeypatch, glance):
    import json
    from datetime import datetime
    from types import SimpleNamespace

    import httpx

    from app.companion.runtime import execute
    from app.companion.web_research import research
    from app.config import Settings
    from app.llm.registry import UsageMeter

    url = "https://example.org/guide"
    settings = Settings(_env_file=None, llm_chat_api_key="fixture")
    meter = UsageMeter(tmp_path / "usage.json")
    stack = SimpleNamespace(db=db, world_id="default", settings=settings)
    extract = "经过抓取的公开资料" * 60

    async def post(client, endpoint, **kwargs):
        assert endpoint.endswith("/responses") and kwargs["json"]["enable_thinking"]
        assert "私人来信" not in str(kwargs["json"])
        return httpx.Response(
            200,
            request=httpx.Request("POST", endpoint),
            json={
                "id": "fixture",
                "usage": {"input_tokens": 21, "output_tokens": 5},
                "output": [
                    {
                        "type": "web_extractor_call",
                        "status": "completed",
                        "urls": [url],
                        "output": extract,
                    }
                ],
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    if glance:
        result = await research(stack, "吉他换弦方法", url, datetime.now(UTC), meter=meter, glance=True)
        assert result["pages"][0]["extract"] == extract[:480]
    else:
        result = await execute(
            "research_web",
            {"query": "吉他换弦方法", "url": url},
            stack=stack,
            source_text="私人来信",
            conversation="private:fixture",
            source="test",
            now=datetime.now(UTC),
            usage_meter=meter,
        )
    assert result["pages"][0]["urls"] == [url]
    assert json.loads(db.scalar("SELECT content FROM companion_readings"))["response_id"] == "fixture"
    assert result["origin"] == ("manual" if glance else "user_request")
    assert meter.calls["web_research" if glance else "web_research.user_request"] == 1 and meter.prompt_tokens == 21
