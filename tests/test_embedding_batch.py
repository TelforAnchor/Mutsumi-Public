"""Embedding 批量切分：DashScope 单批最多 10 条。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from app.llm.client import LLMClient


class _Response:
    status_code = 200
    text = ""

    def __init__(self, count: int) -> None:
        self._count = count

    def json(self):
        return {"data": [{"index": i, "embedding": [float(i)]} for i in range(self._count)]}


class _FakeHTTP:
    def __init__(self) -> None:
        self.batches: list[list[str]] = []

    async def post(self, url, *, json, headers):  # noqa: A002 - 模拟 httpx 参数名
        self.batches.append(list(json["input"]))
        return _Response(len(json["input"]))


def test_embed_splits_into_batches_of_ten() -> None:
    client = LLMClient()
    fake = _FakeHTTP()
    client._client = fake  # type: ignore[assignment]
    slot = SimpleNamespace(
        model="text-embedding-v4",
        api_key="test",
        embeddings_url="https://example.invalid/v1/embeddings",
    )

    vectors = asyncio.run(client.embed(slot, [f"记忆 {i}" for i in range(23)]))

    assert len(vectors) == 23
    assert [len(batch) for batch in fake.batches] == [10, 10, 3]
