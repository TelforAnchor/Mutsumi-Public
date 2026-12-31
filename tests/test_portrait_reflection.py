import json
from types import SimpleNamespace

from app.memory.portrait import PortraitStore


class Models:
    def __init__(self, summary=None):
        self.summary = summary or "他最近一直在准备设计图，愿意把进展和困难告诉我。我知道他有时只是想说说过程，不一定需要建议。我们有过一起听歌和讨论植物的经历，具体的约定应该认真记住。他现在的忙碌不代表永远如此，也不能由一次晚睡就断定他的习惯。相处中我愿意多听一点，遇到不明白的地方再问。"
        self.calls = 0

    def is_available(self, name):
        return True

    async def chat(self, *args, **kwargs):
        self.calls += 1
        return SimpleNamespace(text=json.dumps({"summary": self.summary, "attitude": "愿意认真听",
                                               "keywords": "画图,音乐", "recent": "最近在准备设计图"}))


async def test_model_portrait_updates_automatic_fields_and_preserves_manual(db, store, profile, state):
    store.add_episode(day="2026-10-24", time_of_day="晚上", title="画图", summary="他在准备设计图")
    state.patch(attitude="用户手工态度", recent_note="旧近况")
    portrait = PortraitStore(db, "default", store, profile, state)
    db.set_meta(portrait.key + ":manual", '["attitude"]')
    model = Models()
    result = await portrait.reflect(model, force=True)
    assert 100 <= len(result.summary) <= 200
    assert result.attitude == "用户手工态度"
    assert state.get().recent_note == result.recent == "旧近况"
    assert state.get().keywords == "画图,音乐"
    assert model.calls == 1
    await portrait.reflect(model)
    assert model.calls == 1


async def test_invalid_model_portrait_preserves_existing_snapshot(db, store, profile, state):
    store.add_episode(day="2026-10-24", time_of_day="晚上", title="画图", summary="设计图")
    portrait = PortraitStore(db, "default", store, profile, state)
    previous = await portrait.reflect(Models(), force=True)
    assert previous.summary
    result = await portrait.reflect(Models(summary="不够长"), force=True)
    assert result.summary == previous.summary
    assert db.get_meta(portrait.key + ":error")


def test_load_is_read_only(db, store, profile, state):
    state.get()
    portrait = PortraitStore(db, "default", store, profile, state)
    assert db.get_meta(portrait.key) is None
    assert portrait.load() is None
    assert db.get_meta(portrait.key) is None


def test_model_affection_does_not_unlock_relationship(state):
    before = state.get().relationship_stage
    state.add_affection(200)
    assert state.get().relationship_stage == before
