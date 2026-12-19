from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from test_adaptation import _evidence, _payload

from app.memory.adaptation import AdaptationStore
from app.memory.habit_maintenance import apply, undo
from app.voice_policy import VoicePreferences

NOW = datetime(2026, 11, 10, tzinfo=UTC)


def setup_habits(db, store, tmp_path):
    habits = AdaptationStore(db, "default")
    evidence = _evidence(store, tmp_path)
    first = habits.add_candidate(_payload(evidence), data_dir=tmp_path)
    first = habits.act(first["id"], "apply", data_dir=tmp_path)
    second = habits.add_candidate({**_payload(evidence), "trigger": "他询问练琴进展",
                                    "behavior": "说一点自己练习的感受。"}, data_dir=tmp_path)
    second = habits.act(second["id"], "apply", data_dir=tmp_path)
    return habits, first, second, evidence


def operation(first, second, evidence):
    return {"action": "merge", "targets": [{"id": i["id"], "revision": i["revision"]} for i in (first, second)],
            "reason": "两个情境都允许分享练琴感受，保留询问和遇到困难两个分支",
            "evidence": evidence, "fields": {**_payload(evidence), "trigger": "被问近况或练琴遇到困难",
                                            "behavior": "按当前话题说一点具体进展或困惑。"}}


def test_merge_keeps_history_and_undo_restores_with_new_revisions(db, store, tmp_path):
    habits, first, second, evidence = setup_habits(db, store, tmp_path)
    before = habits.snapshot()
    result = apply(habits, [operation(first, second, evidence)], data_dir=tmp_path, now=NOW)
    assert result["applied"] == 1
    merged = habits.snapshot()
    assert sum(i["status"] == "active" for i in merged["items"]) == 1
    assert merged["history"][-1]["before_items"] == before["items"]
    restored = undo(habits, merged["version"], NOW)
    assert sum(i["status"] == "active" for i in restored["items"]) == 2
    assert restored["items"][0]["revision"] > merged["items"][0]["revision"]


def test_manual_item_is_deferred_and_stale_confirmation_fails(db, store, tmp_path):
    habits, first, _, evidence = setup_habits(db, store, tmp_path)
    manual = habits.create_manual({**_payload([]), "trigger": "睡前道别"}, activate=True)
    proposal = {"action": "retire", "targets": [{"id": manual["id"], "revision": manual["revision"]}],
                "reason": "需要确认旧约定是否结束", "evidence": evidence}
    assert apply(habits, [proposal], data_dir=tmp_path, now=NOW)["pending_confirmation"] == 1
    assert habits.snapshot()["items"][-1]["status"] == "active"
    habits.edit(manual["id"], {**manual, "behavior": "轻声说晚安。"})
    with pytest.raises(ValueError):
        apply(habits, [proposal], data_dir=tmp_path, now=NOW, automatic=False)
    assert habits.snapshot()["items"][0]["id"] == first["id"]


def test_batch_is_atomic_on_invalid_evidence(db, store, tmp_path):
    habits, first, second, evidence = setup_habits(db, store, tmp_path)
    before = habits.snapshot()
    good = operation(first, second, evidence)
    invalid = {"action": "retire", "targets": [{"id": "missing", "revision": 1}], "reason": "错误",
               "evidence": []}
    with pytest.raises(KeyError):
        apply(habits, [good, invalid], data_dir=tmp_path, now=NOW)
    assert habits.snapshot() == before


def test_voice_agreement_bypasses_randomness_but_respects_text_only_and_cooldown(db, tmp_path):
    habits = AdaptationStore(db, "default")
    habits.create_manual({"domain": "routine", "trigger": "临睡前的晚安，或出门前的道别",
                          "behavior": "发送语音道晚安与关心", "reason": "手工约定"}, activate=True)
    assert habits.voice_requested(habits.listing(tmp_path)["items"], "……晚安。")
    assert not habits.voice_requested(habits.listing(tmp_path)["items"], "今天晚饭很好吃")
    preference = VoicePreferences(db, "default", "private:1")
    settings = SimpleNamespace(tts_auto_normal_percent=0)
    reply = SimpleNamespace(emotion="calm")
    assert preference.choose(reply, settings, NOW, draw=lambda: 1, habit_request=True)
    preference.delivered(NOW)
    assert not preference.choose(reply, settings, NOW, habit_request=True)
    state = preference.state()
    state["mode"] = "text_only"
    preference.save(state)
    assert not preference.choose(reply, settings, NOW, habit_request=True)


async def test_automatic_review_maintains_then_skips_identical_material(db, store, tmp_path):
    import json
    from datetime import timedelta

    habits, first, second, evidence = setup_habits(db, store, tmp_path)
    calls = []

    async def chat(*args, **kwargs):
        calls.append(args)
        return SimpleNamespace(text=json.dumps({"candidate": None, "maintenance": [operation(first, second, evidence)]}))

    models = SimpleNamespace(is_available=lambda slot: True, chat=chat)
    result = await habits.review(models, data_dir=tmp_path, now=NOW)
    assert result["status"] == "maintained" and result["maintenance"]["applied"] == 1
    result = await habits.review(models, data_dir=tmp_path, now=NOW + timedelta(days=1))
    assert result["status"] == "skipped" and len(calls) == 1
