from types import SimpleNamespace

import pytest

from app.admin.memory_api import list_conversations, list_messages
from app.llm.context import history_window
from app.memory.contacts import ContactStore
from app.memory.store import MemoryStore
from app.private_owner import binding, owner, save_binding, verify_binding


def test_binding_requires_original_world_and_database(db):
    settings = SimpleNamespace(data_dir=db.path.parent, db_path=db.path, allowed_users=[19])
    contacts = ContactStore(db)
    partner = contacts.add(kind="private", peer_id=17)
    contacts.add(kind="private", peer_id=19)
    save_binding(settings.data_dir, partner)
    save_binding(settings.data_dir, partner)
    with pytest.raises(ValueError, match="已绑定"):
        save_binding(settings.data_dir, contacts.get("private", 19))
    assert binding(settings.data_dir) == {"peer_id": 17, "world_id": partner.world_id}
    verify_binding(settings)
    assert owner(contacts, settings).peer_id == 17
    settings.db_path = db.path.with_name("missing.db")
    with pytest.raises(ValueError, match="原记忆库"):
        verify_binding(settings)
    assert not settings.db_path.exists()
    settings.db_path = db.path
    db.execute("UPDATE worlds SET archived=1 WHERE world_id=?", (partner.world_id,))
    with pytest.raises(ValueError, match="原记忆库"):
        verify_binding(settings)


async def test_owner_history_across_legacy_storage_and_separate_pet_history(db):
    store = MemoryStore(db, "owner")
    store.owner_conversation = "private:17"
    legacy = MemoryStore(db, "default")
    first = legacy.add_message("private:17", "assistant", "旧回复")
    last = store.add_message("private:17", "user", "新的私聊")
    pet = store.add_message("pet:local", "user", "桌宠中的对话")
    legacy.add_message("pet:local", "user", "其他历史")
    legacy.add_message("private:19", "assistant", "其他私聊")
    stack = SimpleNamespace(store=store, db=db, world_id="owner")
    context = SimpleNamespace(memory=stack, access=SimpleNamespace(owner=lambda: SimpleNamespace(key="private:17")))
    frame = history_window(stack, "private:17", limit=50, receipts=[], timezone="Asia/Shanghai")
    assert [item.message_id for item in frame] == [first, last]
    chats = await list_conversations(context, world="")
    assert {r["conversation_id"]: r["n"] for r in chats["items"]} == {"private:17": 2, "pet:local": 1}

    async def page(channel, before=None):
        return await list_messages(context, channel, limit=1, before_id=before, world="")

    latest = await page("private:17")
    assert latest["hasEarlier"] and latest["items"][0]["id"] == last
    older = await page("private:17", last)
    assert not older["hasEarlier"] and older["items"][0]["id"] == first
    assert (await page("pet:local"))["items"][0]["id"] == pet
    assert not (await page("private:19"))["items"]
    assert db.scalar("SELECT world_id FROM messages WHERE id=?", (first,)) == "default"

def test_foreign_backup_rejected_before_replacing_live_db(tmp_path):
    from app.config import Settings
    from app.memory.db import Database
    from app.services import build

    ctx = build(Settings(_env_file=None, data_dir=tmp_path, allowed_users=[17]))
    foreign = Database(tmp_path / "unrelated.db")
    foreign.close()
    try:
        store = ctx.memory.store
        mid = store.add_message("private:17", "user", "原始消息")
        with pytest.raises(ValueError, match="绑定不符"):
            ctx.memory.backup.restore(foreign.path)
        assert [item.id for item in store.recent_messages("private:17")] == [mid]
    finally:
        ctx.memory.db.close()
