"""专名库：内置、自动收录、手动编辑与 prompt 引用。"""

from __future__ import annotations

from app.memory.nouns import (
    add_noun,
    delete_noun,
    list_nouns,
    prompt_block,
    record_mentions,
    update_noun,
)
from app.memory.store import MemoryStore


def test_builtins_are_seeded(store: MemoryStore) -> None:
    items = list_nouns(store.db, store.world_id)
    terms = {item["term"] for item in items}
    assert "春日影" in terms
    assert "Revit" in terms


def test_quoted_noun_is_added_and_reused(store: MemoryStore) -> None:
    record_mentions(store.db, store.world_id, "我在看《海边的卡夫卡》，还有一首「迷星叫」。")
    terms = {item["term"] for item in list_nouns(store.db, store.world_id)}
    assert "海边的卡夫卡" in terms
    assert "迷星叫" in terms

    record_mentions(store.db, store.world_id, "《海边的卡夫卡》看完了")
    item = next(item for item in list_nouns(store.db, store.world_id) if item["term"] == "海边的卡夫卡")
    assert item["usageCount"] >= 2


def test_manual_edit_and_prompt_block(store: MemoryStore) -> None:
    noun_id = add_noun(
        store.db, store.world_id, "边城", category="书名", aliases=["翠翠"]
    )
    assert noun_id
    assert update_noun(store.db, store.world_id, noun_id, category="小说", pinned=True)
    block = prompt_block(store.db, store.world_id, "今天又翻到《边城》")
    assert "边城" in block
    assert "小说" in block
    assert delete_noun(store.db, store.world_id, noun_id)
