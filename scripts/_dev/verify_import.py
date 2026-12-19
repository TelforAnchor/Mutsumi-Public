"""验证桌宠记忆导入效果。"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from app.config import get_settings
from app.core.clock import Clock
from app.llm.client import LLMClient
from app.llm.registry import ModelRegistry
from app.memory.stack import build

out: list[str] = []


def line(text: str = "") -> None:
    out.append(text)


async def main() -> None:
    settings = get_settings()
    clock = Clock(settings.timezone, settings.sleep_start, settings.sleep_end)
    models = ModelRegistry(settings, LLMClient())
    memory = build(settings=settings, clock=clock, models=models)

    stats = memory.db.stats()
    line("=== 记忆库 ===")
    for key in ("messages", "episodes", "facts", "claims", "evidence", "candidates", "pinned"):
        line(f"  {key:12} {stats.get(key)}")
    line(f"  {'revision':12} {stats.get('revision')}")
    line(f"  {'sizeBytes':12} {stats.get('sizeBytes')}")

    line()
    line("=== 健康度 ===")
    health = memory.maintenance.health()
    line(f"  事实总数      {health['factsTotal']}")
    line(f"  缺向量        {health['factsWithoutEmbedding']}")
    line(f"  待归纳消息    {health['messagesPendingConsolidation']}")
    line(f"  画像分布      {health['profile']['byCategory']}")
    line(f"  画像状态      {health['profile']['byStatus']}")
    line(f"  证据条数      {health['profile']['evidence']}")

    line()
    line("=== 角色状态 ===")
    state = memory.state.get()
    line(f"  心情       {state.mood_text()}")
    line(f"  正在做     {state.activity or '(空)'}")
    line(f"  态度       {state.attitude}")
    line(f"  近况       {state.recent_note}")
    line(f"  关系阶段   {state.relationship_stage}")

    line()
    line("=== 固定记忆 ===")
    for item in memory.store.pinned():
        line(f"  [{item['priority']}] {item['title']}")
        line(f"      {item['body'][:160]}")

    line()
    line("=== 画像摘要（会注入 prompt）===")
    line(memory.profile.render_for_prompt()[:1800])

    line()
    line("=== 检索实测 ===")
    for query in ["实习", "黄瓜", "早饭", "音乐会"]:
        result = await memory.recall(query)
        line(f"--- 查询: {query}  (候选 事实{result.debug['factPool']}/情景{result.debug['episodePool']})")
        for item in result.facts[:3]:
            line(f"    事实 {item.score:.3f}  {item.text[:70]}")
        for item in result.episodes[:2]:
            line(f"    情景 {item.score:.3f}  {item.text[:70]}")

    line()
    line("=== 完整召回块（真实会进 prompt 的文本）===")
    result = await memory.recall("我下周要交实习报告，有点烦")
    line(memory.render_block(result)[:3000])

    memory.db.close()

    Path("var/verify_import.txt").write_text("\n".join(out), encoding="utf-8")
    print("written", len(out), "lines")


asyncio.run(main())
