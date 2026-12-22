"""前端约定（静态检查）。

后台没有前端单测框架，这几个坑又都是「界面看起来正常、行为不对」的类型——
用源码断言把它们钉住：改动一旦退回去，这里立刻红。
"""

from __future__ import annotations

from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parent.parent / "web" / "src"


def _read(*parts: str) -> str:
    path = WEB.joinpath(*parts)
    if not path.exists():
        pytest.skip(f"前端源码不存在: {path}")
    return path.read_text(encoding="utf-8")


def test_schedule_views_render_theme_and_full_wrapping_copy() -> None:
    timeline = _read("components", "DirectorTimeline.vue")
    assert 'v-if="plan.day_theme"' in timeline and "当日基调" in timeline
    assert "{{ plan.day_theme }}" in timeline
    assert "{{ phase.detail }}" in timeline and "{{ phase.micro_hook }}" in timeline
    assert "white-space: pre-wrap; overflow-wrap: anywhere;" in timeline

    root = WEB.parents[1]
    companion = (root / "app/admin/companion.html").read_text(encoding="utf-8")
    assert 'id="lifeTheme"' in companion and "当日基调" in companion
    assert 'el("lifeThemeText").textContent = day_theme || "";' in companion
    assert 'node("p", "life-copy", detail)' in companion
    assert 'node("p", "life-copy", "还惦记着 · " + phase.micro_hook)' in companion
    assert ".life-copy { white-space: pre-wrap; overflow-wrap: anywhere; }" in companion

    android = (root / "clients/android/CompanionActivity.java").read_text(encoding="utf-8")
    assert 'view.optString("day_theme", "")' in android
    assert 'scheduleLine(body, "当日基调", true)' in android
    assert 'scheduleLine(body, dayTheme, false)' in android
    assert '"day_theme", plan.optString("day_theme", "")' in android
    assert 'scheduleLine(card, detail, false)' in android
    assert 'scheduleLine(card, "还惦记着 · " + hook, false)' in android


class TestStickerControls:
    def test_no_probability_control(self) -> None:
        source = _read("views", "StickerView.vue")
        assert "sticker_probability" not in source and "n-slider" not in source
        for key in ("allow_intent", "allow_solo", "allow_proactive", "allow_together", "avoid_recent"):
            assert key in source

    def test_preview_has_no_write(self) -> None:
        source = _read("views", "StickerView.vue")
        start = source.index("async function testTag")
        body = source[start:source.index("\n}", start)]
        assert "api.stickers.test(" in body and "api.config.save" not in body
        assert "api.stickers.options(" not in body and "api.stickers.edit(" not in body
        studio = _read("views", "ImageGenView.vue")
        assert "scene_enabled" in studio and "api.cancelScene(" in studio


class TestProactiveTarget:
    def test_proactive_page_only_uses_bound_owner(self) -> None:
        source = _read("views", "ProactiveView.vue")
        assert "api.proactive.status()" in source
        assert "api.proactive.preview()" in source
        assert "api.proactive.send({ send: true })" in source
        assert "contactOptions" not in source

    def test_api_wrappers_accept_conversation_id(self) -> None:
        source = _read("api.js")
        assert "status: (conversationId = '')" in source
        assert "preview: (conversationId = '')" in source
        assert "evaluate: (conversationId = '')" in source


class TestModelsCopy:
    def test_no_stale_env_claim(self) -> None:
        """模型配置是实时改库的，不能再写「改完需要重启」。"""
        source = _read("views", "ModelsView.vue")
        assert "改完需要重启进程" not in source
        assert "设置 · 模型与 API" in source


class TestStateDirtyFlag:
    def test_dirty_flag_is_computed_not_forced(self) -> None:
        """「有未保存的改动」必须用快照比较算出来。

        旧实现 watch 里无条件 `dirty.value = true`，而 load/save 先改 form
        再置 false、watcher 的 flush 更晚，于是刚进页面就显示脏，保存完还显示脏。
        """
        source = _read("views", "StateView.vue")
        start = source.index("watch(")
        body = source[start : source.index("onMounted", start)]

        assert "JSON.stringify(form.value) !== JSON.stringify(original.value)" in body
        assert "dirty.value = true" not in body


def test_private_install_has_no_contact_management_page():
    assert not (WEB / "views" / "AccessView.vue").exists()


class TestConnectivityReminder:
    def test_test_button_says_it_did_not_save(self) -> None:
        """「测试连通性」成功后必须提醒「还没保存」。

        后端 /api/config/test 用的是表单里的值，不落库；早先界面只说「连通」，
        用户测完就以为配好了——识图 Key 一直没存进去。
        """
        source = _read("views", "ConfigView.vue")

        assert "记得点「保存」" in source


class TestPrivateMemory:
    def test_no_browser_world_selection(self) -> None:
        assert "selectWorld" not in _read("store.js")
        assert "mutsumi.admin.world" not in _read("api.js")

    def test_memory_picker_covers_new_pages(self) -> None:
        shell = _read("components", "AppShell.vue")
        assert "'packets'" in shell
        assert "'life'" in shell


class TestBoundaryEditing:
    def test_life_page_can_edit_and_delete(self) -> None:
        source = _read("views", "LifeView.vue")

        assert "api.life.updateBoundary" in source
        assert "api.life.removeBoundary" in source
        assert "openEdit" in source


class TestLifeRestore:
    def test_page_has_delete_and_restore(self) -> None:
        source = _read("views", "LifeView.vue")
        assert "api.life.removeThread" in source
        assert "api.life.restoreThreads" in source
        assert "api.life.restoreBoundaries" in source


class TestPlansView:
    def test_plans_page_is_wired(self) -> None:
        shell = _read("components", "AppShell.vue")
        view = _read("views", "PlansView.vue")

        assert "PlansView" in shell
        assert "plans:" in shell
        assert "api.plans.create" in view
        assert "api.plans.remove" in view
        assert "api.plans.addReminder" in view


class TestTtsControls:
    def test_dashboard_has_start_stop(self) -> None:
        view = _read("views", "Dashboard.vue")
        api = _read("api.js")

        assert "api.life.startTts" in view
        assert "api.life.stopTts" in view
        assert "/api/life/tts/start" in api


def test_daily_shortcuts_and_schedule_progress() -> None:
    root = WEB.parents[1]
    companion = (root / "app/admin/companion.html").read_text(encoding="utf-8")
    android = (root / "clients/android/CompanionActivity.java").read_text(encoding="utf-8")
    tabs = _read("deskTabs.js")
    for key in ("today", "tasks", "objects"):
        assert f"'{key}'" in tabs
        for client in (companion, android):
            assert f"desk?tab={key}" in client
    assert 'current?.pace' in companion and 'current.optJSONObject("pace")' in android
    assert 'past.length === plan.childElementCount' in companion
    assert 'visiblePhases > 0' in android
