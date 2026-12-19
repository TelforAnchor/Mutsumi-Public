"""用户形象/态度快照：定期生成、100–200 字、并入「关于他」。"""

from __future__ import annotations

from app.memory.portrait import PortraitStore


class TestPortrait:
    def test_refresh_builds_short_summary_and_updates_state(self, db, store, profile, state) -> None:
        store.add_episode(
            day="2026-10-22",
            time_of_day="12:00",
            title="一起听歌",
            summary="他给你听了一首很吵的歌，你嘴上嫌弃但听完了。",
            tags=["音乐", "日常"],
            source="conversation",
            importance=0.7,
        )
        state.patch(attitude="嘴上嫌他吵，其实很在意", keywords="音乐、熬夜", recent_note="最近常一起听歌")
        portrait = PortraitStore(db, "default", store, profile, state)

        result = portrait.refresh(force=True)

        assert 100 <= len(result.summary) <= 200
        assert "一起听歌" in result.summary or "听歌" in result.summary
        assert result.attitude == "嘴上嫌他吵，其实很在意"
        assert "音乐" in result.keywords
        assert portrait.render().startswith("【你心里的他】")

    def test_fresh_snapshot_is_reused(self, db, store, profile, state) -> None:
        portrait = PortraitStore(db, "default", store, profile, state)
        first = portrait.refresh(force=True)
        second = portrait.refresh(force=False)

        assert first.updated_at == second.updated_at
