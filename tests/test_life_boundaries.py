"""意愿与底线：匹配、三档判定、突破降级。"""

from __future__ import annotations

from app.life.boundaries import (
    ABSOLUTE,
    SOFT,
    ensure_defaults,
    evaluate_request,
    list_boundaries,
    restore_defaults,
    upsert_boundary,
)
from app.memory.db import Database


class TestDefaults:
    def test_six_default_boundaries(self, db: Database) -> None:
        assert ensure_defaults(db) == 6
        assert len(list_boundaries(db)) == 6

    def test_idempotent(self, db: Database) -> None:
        ensure_defaults(db)
        assert ensure_defaults(db) == 0

    def test_tiers_are_ordered(self, db: Database) -> None:
        ensure_defaults(db)
        tiers = [item.tier for item in list_boundaries(db)]
        assert tiers[0] == ABSOLUTE
        assert SOFT in tiers


class TestMatching:
    def test_absolute_horror_is_refused(self, db: Database) -> None:
        ensure_defaults(db)
        verdict = evaluate_request(db, "今晚一起看恐怖片吧")

        assert verdict is not None
        assert verdict.allowed is False
        assert verdict.tier == ABSOLUTE

    def test_unrelated_text_has_no_verdict(self, db: Database) -> None:
        ensure_defaults(db)
        assert evaluate_request(db, "今天天气不错") is None

    def test_soft_refuses_without_insistence(self, db: Database) -> None:
        ensure_defaults(db)
        verdict = evaluate_request(db, "吃一根黄瓜嘛", insistence=1, mood=0.0)

        assert verdict is not None
        assert verdict.allowed is False
        assert verdict.tier == SOFT

    def test_soft_allows_second_ask(self, db: Database) -> None:
        ensure_defaults(db)
        verdict = evaluate_request(db, "吃一根黄瓜嘛", insistence=2, mood=0.0)

        assert verdict is not None
        assert verdict.allowed is True
        assert verdict.breakthrough is True
        assert verdict.mood_bonus > 0

    def test_soft_allows_when_she_is_happy(self, db: Database) -> None:
        ensure_defaults(db)
        verdict = evaluate_request(db, "吃一根黄瓜嘛", insistence=1, mood=75.0)

        assert verdict is not None and verdict.allowed is True

    def test_conditional_needs_condition(self, db: Database) -> None:
        ensure_defaults(db)
        refused = evaluate_request(db, "今晚通宵吧")
        allowed = evaluate_request(db, "今晚通宵吧，提前约定好了")

        assert refused is not None and refused.allowed is False
        assert allowed is not None and allowed.allowed is True


class TestBreakthrough:
    def test_breakthrough_weakens_resistance(self, db: Database) -> None:
        ensure_defaults(db)
        before = next(item for item in list_boundaries(db, tier=SOFT) if "黄瓜" in item.topic)

        evaluate_request(db, "吃一根黄瓜嘛", insistence=2)
        after = next(item for item in list_boundaries(db, tier=SOFT) if "黄瓜" in item.topic)

        assert after.resistance == max(1, before.resistance - 1)
        assert after.breakthroughs == before.breakthroughs + 1
        assert after.last_broken_at

    def test_resistance_never_below_one(self, db: Database) -> None:
        ensure_defaults(db)
        for _ in range(6):
            evaluate_request(db, "吃一根黄瓜嘛", insistence=2)

        after = next(item for item in list_boundaries(db, tier=SOFT) if "黄瓜" in item.topic)
        assert after.resistance == 1


class TestEditing:
    def test_upsert_new_and_update(self, db: Database) -> None:
        first = upsert_boundary(db, tier=SOFT, topic="摸鱼", resistance=2)
        second = upsert_boundary(db, tier=SOFT, topic="摸鱼", resistance=4)

        assert first == second
        item = next(entry for entry in list_boundaries(db) if entry.topic == "摸鱼")
        assert item.resistance == 4

    def test_unknown_tier_is_rejected(self, db: Database) -> None:
        import pytest

        with pytest.raises(ValueError):
            upsert_boundary(db, tier="whatever", topic="x")


class TestDeleteIsPermanent:
    def test_deleted_default_is_not_resurrected(self, db: Database) -> None:
        """删掉内置底线后，刷新页面不能再种回来（旧 bug：删了又回来）。"""
        ensure_defaults(db)
        row = db.query_one("SELECT id FROM boundaries WHERE tier = 'absolute' LIMIT 1")
        assert row is not None
        from app.life.boundaries import delete_boundary

        delete_boundary(db, int(row["id"]))
        assert len(list_boundaries(db)) == 5

        ensure_defaults(db)  # 等价于后台再次打开页面

        assert len(list_boundaries(db)) == 5

    def test_restore_defaults_brings_back(self, db: Database) -> None:
        ensure_defaults(db)
        row = db.query_one("SELECT id FROM boundaries WHERE tier = 'absolute' LIMIT 1")
        from app.life.boundaries import delete_boundary

        delete_boundary(db, int(row["id"]))

        created = restore_defaults(db)

        assert created == 1
        assert len(list_boundaries(db)) == 6

    def test_restore_does_not_duplicate(self, db: Database) -> None:
        ensure_defaults(db)
        assert restore_defaults(db) == 0
