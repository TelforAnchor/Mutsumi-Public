"""Editing evidence may retire a legacy snapshot, but must never create scripted text."""
import json
from types import SimpleNamespace

from app.memory.portrait import PortraitStore, invalidate_episode


def test_archive_legacy_review_without_inventing_a_replacement(db, store, profile, state):
    snapshot = PortraitStore(db, "default", store, profile, state)
    key = snapshot.key
    db.set_meta(key, json.dumps({"summary": "以前在雨天一起听歌。"}))
    db.set_meta(key + ":source_ids", "[7]")
    db.set_meta(key + ":manual", '["attitude"]')
    state.patch(attitude="想再听一遍")
    stack = SimpleNamespace(db=db, world_id="default")
    invalidate_episode(stack, 6)
    assert snapshot.load().summary == "以前在雨天一起听歌。"
    invalidate_episode(stack, 7)
    invalidate_episode(stack, 7)
    assert snapshot.load() is None
    assert json.loads(db.get_meta(key + ":history")) == [{"summary": "以前在雨天一起听歌。"}]
    assert db.get_meta(key + ":manual") == '["attitude"]'
    assert state.get().attitude == "想再听一遍"


def test_raw_review_independent_from_packet_edits(db, store, profile, state):
    snapshot = PortraitStore(db, "default", store, profile, state)
    db.set_meta(snapshot.key, json.dumps({"summary": "在雨天一起听歌。", "through": 88}))
    db.set_meta(snapshot.key + ":source_ids", "[7]")
    invalidate_episode(SimpleNamespace(db=db, world_id="default"), 7)
    assert snapshot.load().through == 88
