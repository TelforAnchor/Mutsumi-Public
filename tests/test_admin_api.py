"""后台管理接口：用真实路由 + 真实记忆库，只把 AppContext 换掉。

不启动 lifespan（不需要 NapCat，也不需要联网），但路由处理函数是真的，
所以校验、报错、字段名都会被真跑一遍。
"""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.admin.api import get_context
from app.admin.memory_api import router as memory_router
from app.admin.system_api import router as system_router
from app.config import Settings
from app.main import create_app
from app.services import AppContext, build


@pytest.fixture
def context(tmp_path: Path) -> Iterator[AppContext]:
    settings = Settings(
        _env_file=None,  # type: ignore[arg-type]
        data_dir=tmp_path,
        log_level="WARNING",
    )
    ctx = build(settings)
    try:
        yield ctx
    finally:
        ctx.memory.db.close()


@pytest.fixture
def client(context: AppContext) -> Iterator[TestClient]:
    app = FastAPI()
    app.include_router(memory_router)
    app.include_router(system_router)
    app.dependency_overrides[get_context] = lambda: context
    with TestClient(app) as test_client:
        yield test_client


# ------------------------------------------------------------------ 固定记忆


class TestPinnedApi:
    def test_crud(self, client: TestClient, context: AppContext) -> None:
        created = client.post("/api/memory/pinned", json={"title": "他叫小林", "body": "25 岁", "priority": 200})
        assert created.status_code == 200
        pinned_id = created.json()["id"]

        items = client.get("/api/memory/pinned").json()["items"]
        assert len(items) == 1
        assert items[0]["title"] == "他叫小林"

        patched = client.patch(f"/api/memory/pinned/{pinned_id}", json={"body": "25 岁，北京人"})
        assert patched.status_code == 200
        assert client.get("/api/memory/pinned").json()["items"][0]["body"] == "25 岁，北京人"

        assert client.delete(f"/api/memory/pinned/{pinned_id}").status_code == 200
        assert client.get("/api/memory/pinned").json()["items"] == []

    def test_missing_returns_404(self, client: TestClient) -> None:
        assert client.patch("/api/memory/pinned/999", json={"title": "x"}).status_code == 404
        assert client.delete("/api/memory/pinned/999").status_code == 404

    def test_validation_rejects_empty_title(self, client: TestClient) -> None:
        assert client.post("/api/memory/pinned", json={"title": "", "body": "x"}).status_code == 422

    def test_empty_patch_rejected(self, client: TestClient) -> None:
        pinned_id = client.post("/api/memory/pinned", json={"title": "t", "body": "b"}).json()["id"]
        assert client.patch(f"/api/memory/pinned/{pinned_id}", json={}).status_code == 400


# -------------------------------------------------------------------- 事实


class TestFactsApi:
    def test_list_patch_delete(self, client: TestClient) -> None:
        created = client.post(
            "/api/memory/facts", json={"text": "他住在北京", "importance": 0.7, "tags": ["城市"]}
        )
        assert created.status_code == 200
        fact_id = created.json()["id"]

        listing = client.get("/api/memory/facts").json()
        assert listing["total"] == 1
        assert listing["items"][0]["text"] == "他住在北京"

        assert client.patch(f"/api/memory/facts/{fact_id}", json={"importance": 0.2}).status_code == 200
        assert client.get("/api/memory/facts").json()["items"][0]["importance"] == pytest.approx(0.2)

        assert client.patch(f"/api/memory/facts/{fact_id}", json={"archived": True}).status_code == 200
        assert client.get("/api/memory/facts").json()["total"] == 0
        assert client.get("/api/memory/facts?include_archived=true").json()["total"] == 1

        assert client.delete(f"/api/memory/facts/{fact_id}").status_code == 200

    def test_search_filter(self, client: TestClient) -> None:
        client.post("/api/memory/facts", json={"text": "他喜欢吉他"})
        client.post("/api/memory/facts", json={"text": "他讨厌香菜"})
        assert client.get("/api/memory/facts?search=吉他").json()["total"] == 1

    def test_pinned_only_filter(self, client: TestClient) -> None:
        client.post("/api/memory/facts", json={"text": "普通"})
        client.post("/api/memory/facts", json={"text": "重要", "pinned": True})
        assert client.get("/api/memory/facts?pinned_only=true").json()["total"] == 1

    def test_importance_bounds_enforced(self, client: TestClient) -> None:
        assert client.post("/api/memory/facts", json={"text": "x", "importance": 5}).status_code == 422

    def test_dedupe_reported(self, client: TestClient) -> None:
        first = client.post("/api/memory/facts", json={"text": "重复内容"}).json()
        second = client.post("/api/memory/facts", json={"text": "重复内容"}).json()
        assert first["created"] is True
        assert second["created"] is False
        assert client.get("/api/memory/facts").json()["total"] == 1


# ------------------------------------------------------------------ 情景


class TestEpisodesApi:
    def _seed(self, context: AppContext) -> int:
        return context.memory.store.add_episode(
            day="2026-10-14",
            time_of_day="晚上",
            title="聊了冬天",
            summary="他说要入冬了。",
            tags=["季节"],
            importance=0.6,
        )

    def test_list_and_get(self, client: TestClient, context: AppContext) -> None:
        episode_id = self._seed(context)
        items = client.get("/api/memory/episodes").json()["items"]
        assert len(items) == 1
        assert items[0]["title"] == "聊了冬天"
        assert client.get(f"/api/memory/episodes/{episode_id}").json()["summary"] == "他说要入冬了。"

    def test_patch(self, client: TestClient, context: AppContext) -> None:
        episode_id = self._seed(context)
        assert client.patch(f"/api/memory/episodes/{episode_id}", json={"title": "新标题"}).status_code == 200
        assert client.get(f"/api/memory/episodes/{episode_id}").json()["title"] == "新标题"

    def test_delete(self, client: TestClient, context: AppContext) -> None:
        episode_id = self._seed(context)
        assert client.delete(f"/api/memory/episodes/{episode_id}").status_code == 200
        assert client.get(f"/api/memory/episodes/{episode_id}").status_code == 404


# ------------------------------------------------------------------ 画像


class TestClaimsApi:
    def test_create_and_list(self, client: TestClient) -> None:
        created = client.post(
            "/api/memory/claims",
            json={"category": "stable", "slot_key": "城市", "text": "他住在北京"},
        )
        assert created.status_code == 200
        assert created.json()["action"] == "created"

        listing = client.get("/api/memory/claims").json()
        assert len(listing["items"]) == 1
        assert listing["counts"]["byStatus"]["confirmed"] == 1

    def test_get_includes_evidence(self, client: TestClient) -> None:
        claim_id = client.post(
            "/api/memory/claims",
            json={"category": "boundary", "slot_key": "忌口", "text": "他不吃香菜", "evidence_quote": "我不吃香菜"},
        ).json()["claimId"]

        detail = client.get(f"/api/memory/claims/{claim_id}").json()
        assert detail["claim"]["text"] == "他不吃香菜"
        assert detail["evidence"][0]["evidence_quote"] == "我不吃香菜"

    def test_supersede_via_api(self, client: TestClient) -> None:
        first = client.post(
            "/api/memory/claims", json={"category": "recent", "slot_key": "实习", "text": "他下周开始实习"}
        ).json()["claimId"]
        second = client.post(
            "/api/memory/claims", json={"category": "recent", "slot_key": "实习", "text": "他已经实习两周了"}
        ).json()

        assert second["action"] == "superseded"
        # 旧断言默认不出现在列表里，但可以查出来
        assert len(client.get("/api/memory/claims").json()["items"]) == 1
        all_claims = client.get("/api/memory/claims?include_superseded=true").json()["items"]
        assert len(all_claims) == 2
        old = next(c for c in all_claims if c["claim_id"] == first)
        assert old["status"] == "superseded"
        assert old["superseded_by"] == second["claimId"]

    def test_patch_status_and_votes(self, client: TestClient) -> None:
        claim_id = client.post(
            "/api/memory/claims", json={"category": "recent", "slot_key": "x", "text": "待确认"}
        ).json()["claimId"]

        assert client.patch(f"/api/memory/claims/{claim_id}", json={"status": "candidate"}).status_code == 200
        assert client.get(f"/api/memory/claims/{claim_id}").json()["claim"]["status"] == "candidate"

        client.patch(f"/api/memory/claims/{claim_id}", json={"support": 3})
        assert client.get(f"/api/memory/claims/{claim_id}").json()["claim"]["support_score"] == 4

        assert client.post(f"/api/memory/claims/{claim_id}/confirm").status_code == 200
        assert client.get(f"/api/memory/claims/{claim_id}").json()["claim"]["status"] == "confirmed"

    def test_invalid_status_rejected(self, client: TestClient) -> None:
        claim_id = client.post(
            "/api/memory/claims", json={"category": "recent", "slot_key": "x", "text": "y"}
        ).json()["claimId"]
        assert client.patch(f"/api/memory/claims/{claim_id}", json={"status": "胡说"}).status_code == 422

    def test_delete(self, client: TestClient) -> None:
        claim_id = client.post(
            "/api/memory/claims", json={"category": "recent", "slot_key": "x", "text": "y"}
        ).json()["claimId"]
        assert client.delete(f"/api/memory/claims/{claim_id}").status_code == 200
        assert client.get(f"/api/memory/claims/{claim_id}").status_code == 404

    def test_pinned_claim(self, client: TestClient) -> None:
        claim_id = client.post(
            "/api/memory/claims",
            json={"category": "stable", "slot_key": "城市", "text": "他住在北京", "pinned": True},
        ).json()["claimId"]
        assert client.get(f"/api/memory/claims/{claim_id}").json()["claim"]["pinned"] is True


class TestCandidatesApi:
    def test_list_and_promote(self, client: TestClient, context: AppContext) -> None:
        profile = context.memory.profile
        profile.add_candidate(category="stable", text="他喜欢吉他", slot_key="爱好")
        profile.add_candidate(category="stable", text="他喜欢吉他", slot_key="爱好")

        assert len(client.get("/api/memory/candidates").json()["items"]) == 1
        promoted = client.post("/api/memory/candidates/promote").json()
        assert promoted["promoted"] == 1
        assert client.get("/api/memory/candidates").json()["items"] == []


# ------------------------------------------------------------------ 状态栏


class TestStateApi:
    def test_get_defaults(self, client: TestClient) -> None:
        state = client.get("/api/memory/state").json()["state"]
        assert state["mood"] == 0.0
        assert state["moodLabel"] == "安稳"
        assert state["relationship_stage"] == "刚认识"

    @pytest.mark.parametrize(("hour", "effective"), [(14, "在院子里"), (2, "睡眠")])
    def test_patch_takes_effect_immediately(self, client, context, monkeypatch, hour, effective):
        now = datetime(2026, 12, 28, hour, 30, tzinfo=context.clock.tz)
        monkeypatch.setattr(context.clock, "now", lambda: now)
        patched = client.patch(
            "/api/memory/state",
            json={"mood": 60, "activity": "在院子里", "attitude": "在意", "keywords": "黄瓜"},
        )
        assert patched.status_code == 200
        state = patched.json()["state"]
        assert state["mood"] == 60.0
        assert patched.json()["savedState"]["activity"] == "在院子里"
        assert state["activity"] == patched.json()["current"]["activity"] == effective
        assert state["keywords"] == "黄瓜"

        for light in (True, False):
            actual = client.get("/api/memory/state", params={"light": light}).json()
            assert actual["state"]["activity"] == actual["current"]["activity"] == effective
        if hour == 2:
            monkeypatch.setattr(context.clock, "now", lambda: now.replace(hour=14))
            assert client.get("/api/memory/state").json()["state"]["activity"] != "睡眠"

    def test_mood_out_of_range_rejected(self, client: TestClient) -> None:
        assert client.patch("/api/memory/state", json={"mood": 500}).status_code == 422

    def test_relationship_stage_follows_score(self, client: TestClient) -> None:
        state = client.patch("/api/memory/state", json={"relationship_score": 70}).json()["state"]
        assert state["relationship_stage"] == "很重要的人"

    def test_empty_patch_rejected(self, client: TestClient) -> None:
        assert client.patch("/api/memory/state", json={}).status_code == 400


# --------------------------------------------------------------------- 人设


class TestPersonaApi:
    def test_layers_listed(self, client: TestClient) -> None:
        payload = client.get("/api/memory/persona").json()
        slugs = [layer["slug"] for layer in payload["layers"]]
        assert slugs == ["mutsumi", "canon", "style", "motif", "boundary"]
        assert payload["totalChars"] > 3000
        assert all(layer["present"] for layer in payload["layers"])

    def test_get_layer(self, client: TestClient) -> None:
        body = client.get("/api/memory/persona/mutsumi").json()["body"]
        assert "若叶睦" in body

    def test_put_layer_reloads(self, client: TestClient, context: AppContext, tmp_path: Path) -> None:
        from app.persona.loader import PersonaLoader

        isolated = tmp_path / "persona"
        shutil.copytree(context.persona.directory, isolated)
        context.persona = PersonaLoader(isolated)
        before = context.persona.load().revision
        response = client.put("/api/memory/persona/motif", json={"body": "# 意象\n只有黄瓜。"})
        assert response.status_code == 200
        assert response.json()["revision"] != before
        assert context.persona.load().parts["motif"] == "# 意象\n只有黄瓜。"

    def test_unknown_layer_404(self, client: TestClient) -> None:
        assert client.get("/api/memory/persona/nope").status_code == 404
        assert client.put("/api/memory/persona/nope", json={"body": "x"}).status_code == 404

    def test_preview_prompt_contains_persona_and_state(self, client: TestClient, context: AppContext) -> None:
        context.memory.state.patch(activity="练琴")
        payload = client.post("/api/memory/persona/preview", json={}).json()
        assert "若叶睦" in payload["prompt"]
        assert "【此刻】" in payload["prompt"]
        assert "练琴" in payload["prompt"]
        assert payload["estimatedTokens"] > 1000


# ------------------------------------------------------------------ 系统


class TestSystemApi:
    def test_backups_flow(self, client: TestClient, context: AppContext) -> None:
        context.memory.store.add_fact("要被备份的")
        assert client.post("/api/system/backups").json()["ok"]
        overview = client.get("/api/system/backups").json()
        assert overview["count"] == 1
        assert overview["latest"]["name"].endswith(".gz")

    def test_restore_rejects_path_traversal(self, client: TestClient) -> None:
        assert client.post("/api/system/backups/restore", json={"name": "../../evil.db"}).status_code == 404

    def test_mirror_export(self, client: TestClient, context: AppContext) -> None:
        context.memory.store.add_fact("镜像内容")
        payload = client.post("/api/system/mirror").json()
        assert payload["ok"]
        assert payload["mirror"].endswith(".json")

    def test_jobs_listed(self, client: TestClient) -> None:
        names = [job["name"] for job in client.get("/api/system/jobs").json()["items"]]
        assert {"consolidate", "daily_maintenance", "backup", "mirror", "embedding_backfill"} <= set(names)

    def test_job_run_backup(self, client: TestClient) -> None:
        result = client.post("/api/system/jobs/backup/run").json()
        assert result["ok"]
        assert result["lastResult"].endswith(".gz")

    def test_job_run_unknown_404(self, client: TestClient) -> None:
        assert client.post("/api/system/jobs/nope/run").status_code == 404

    def test_job_run_backfill_without_key(self, client: TestClient) -> None:
        result = client.post("/api/system/jobs/embedding_backfill/run").json()
        assert result["ok"]
        assert "回填 0 条" in result["lastResult"]

    def test_models_report(self, client: TestClient) -> None:
        payload = client.get("/api/system/models").json()
        assert set(payload["slots"]) == {"chat", "vision", "summarize", "embedding"}
        assert payload["availability"]["chat"] is False
        # 密钥只能是掩码形式，绝不能出现完整的 key 字段
        for slot in payload["slots"].values():
            assert set(slot) & {"apiKey", "api_key"} == set()
            assert "apiKeyMasked" in slot

    def test_models_test_reports_unconfigured(self, client: TestClient) -> None:
        results = client.post("/api/system/models/test").json()["results"]
        assert results["chat"]["ok"] is False
        assert "未配置" in results["chat"]["error"]

    def test_migration_info(self, client: TestClient) -> None:
        payload = client.get("/api/system/migration").json()
        assert "mutsumi.db" in str(payload["files"])
        assert len(payload["steps"]) == 5


# ------------------------------------------------------------------ 记忆检索


class TestRecallDebug:
    def test_recall_returns_block(self, client: TestClient, context: AppContext) -> None:
        context.memory.store.add_pinned("约定", "每天说晚安")
        context.memory.store.add_fact("他下周三要交实习报告", importance=0.8)
        context.memory.profile.upsert_claim(category="stable", slot_key="城市", text="他住在北京")

        eid = context.memory.store.add_episode(day="2026-11-02", time_of_day="下午", title="实习报告", summary="聊到报告")
        payload = client.post("/api/memory/recall", json={"query": "实习报告"}).json()
        assert eid in [i["id"] for i in payload["episodes"]]
        assert tuple(context.memory.db.query_one("SELECT hit_count,injected_count FROM episodes WHERE id=?", (eid,))) == (0, 0)
        assert "实习报告" in payload["block"]
        assert "每天说晚安" in payload["block"]
        assert "北京" in payload["block"]
        assert payload["debug"]["semantic"] is False

    def test_consolidate_without_key(self, client: TestClient) -> None:
        payload = client.post("/api/memory/consolidate").json()
        assert payload["ok"] is False

    def test_maintenance_runs(self, client: TestClient) -> None:
        payload = client.post("/api/memory/maintenance").json()
        assert payload["ok"]

    def test_status_shape(self, client: TestClient) -> None:
        payload = client.get("/api/memory/status").json()
        assert "db" in payload
        assert "health" in payload
        assert "state" in payload


# ------------------------------------------------------------------ 鉴权


class TestAuth:
    def test_token_required_when_configured(self, tmp_path: Path) -> None:
        settings = Settings(
            _env_file=None,  # type: ignore[arg-type]
            data_dir=tmp_path,
            admin_token="s3cret",
            log_level="WARNING",
        )
        ctx = build(settings)
        try:
            app = FastAPI()
            app.include_router(memory_router)
            app.dependency_overrides[get_context] = lambda: ctx
            with TestClient(app) as test_client:
                assert test_client.get("/api/memory/pinned").status_code == 401
                assert (
                    test_client.get("/api/memory/pinned", headers={"X-Admin-Token": "s3cret"}).status_code
                    == 200
                )
                assert (
                    test_client.get(
                        "/api/memory/pinned", headers={"Authorization": "Bearer s3cret"}
                    ).status_code
                    == 200
                )
                assert (
                    test_client.get("/api/memory/pinned", headers={"X-Admin-Token": "wrong"}).status_code
                    == 401
                )
        finally:
            ctx.memory.db.close()


# --------------------------------------------------------------- 应用装配


class TestAppWiring:
    def test_all_routers_mounted(self) -> None:
        app = create_app()
        paths = {getattr(route, "path", "") for route in app.routes}
        assert "/api/memory/pinned" in paths
        assert "/api/system/backups" in paths
        assert "/api/status" in paths
        assert "/health" in paths


class TestAuthLoopback:
    """没配管理令牌时只接受本机访问。

    空 token 直接放行等于没有鉴权：把监听地址改到 0.0.0.0，或者用 DNS rebinding
    让恶意网页把自己解析到 127.0.0.1，就能删联系人、恢复备份、停 NapCat。
    """

    def _app(self, context: AppContext) -> FastAPI:
        app = FastAPI()
        app.include_router(system_router)
        app.dependency_overrides[get_context] = lambda: context
        return app

    def test_loopback_without_token_is_allowed(self, context: AppContext) -> None:
        with TestClient(self._app(context), base_url="http://127.0.0.1:8080") as client:
            assert client.get("/api/system/backups").status_code == 200

    def test_foreign_host_without_token_is_rejected(self, context: AppContext) -> None:
        with TestClient(self._app(context), base_url="http://evil.example") as client:
            response = client.get("/api/system/backups")
        assert response.status_code == 403
        assert "本机" in response.json()["detail"]

    def test_token_still_works_from_any_host(self, context: AppContext) -> None:
        context.settings.admin_token = "t0ken"
        with TestClient(self._app(context), base_url="http://evil.example") as client:
            assert client.get("/api/system/backups").status_code == 401
            ok = client.get("/api/system/backups", headers={"X-Admin-Token": "t0ken"})
        assert ok.status_code == 200


class TestStartupConfig:
    """启动时必须先读数据库里的配置覆盖。

    监听端口、连接方式、反向 WS 路径决定「进程怎么起来」，都发生在 build() 之前。
    只在 build() 里应用覆盖的话，GUI 改完重启也不生效，而 NapCat 页却按新值生成地址。
    """

    def test_create_app_uses_db_reverse_path(self, tmp_path, monkeypatch) -> None:
        from app import main as main_module
        from app.config import Settings
        from app.config_store import ConfigStore
        from app.memory.db import Database

        settings = Settings(
            _env_file=None, data_dir=tmp_path, onebot_mode="reverse", log_level="WARNING"
        )
        db = Database(settings.db_path)
        try:
            ConfigStore(db).save({"onebot_reverse_path": "/custom-reverse", "admin_port": 9090})
        finally:
            db.close()

        monkeypatch.setattr(main_module, "get_settings", lambda: settings)
        app = main_module.create_app()

        paths = {getattr(route, "path", "") for route in app.routes}
        assert "/custom-reverse" in paths
        assert settings.admin_port == 9090

    def test_disabled_reverse_mode_mounts_no_ws(self, tmp_path, monkeypatch) -> None:
        """库里改成 forward 之后就不该再挂反向路由。"""
        from app import main as main_module
        from app.config import Settings
        from app.config_store import ConfigStore
        from app.memory.db import Database

        settings = Settings(
            _env_file=None, data_dir=tmp_path, onebot_mode="reverse", log_level="WARNING"
        )
        db = Database(settings.db_path)
        try:
            ConfigStore(db).save({"onebot_mode": "forward"})
        finally:
            db.close()

        monkeypatch.setattr(main_module, "get_settings", lambda: settings)
        app = main_module.create_app()

        paths = {getattr(route, "path", "") for route in app.routes}
        assert settings.onebot_mode == "forward"
        assert "/ws/onebot" not in paths


class TestLifespanCleanup:
    async def test_start_failure_still_stops_and_clears(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path
    ) -> None:
        """启动到一半失败时也要走收尾。

        旧行为：build/start 不在 try 里，start 抛错后 stop 不会执行——
        已经打开的数据库连接、后台任务、全局 _ACTIVE 全都留在半启动状态。
        """
        from types import SimpleNamespace

        from app import main as main_module
        from app.services import active

        events: list[str] = []

        class FakeContext:
            async def start(self) -> None:
                events.append("start")
                raise RuntimeError("启动失败")

            async def stop(self) -> None:
                events.append("stop")

        app = SimpleNamespace(state=SimpleNamespace(context=None))
        monkeypatch.setattr(main_module, "load_runtime_settings", lambda _: Settings(_env_file=None, data_dir=tmp_path))
        monkeypatch.setattr(main_module, "build", lambda: FakeContext())

        with pytest.raises(RuntimeError):
            async with main_module.lifespan(app):
                pass

        assert events == ["start", "stop"]
        assert active() is None
        assert app.state.context is None

    async def test_stop_error_does_not_skip_cleanup(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path
    ) -> None:
        from types import SimpleNamespace

        from app import main as main_module
        from app.services import active

        class FakeContext:
            async def start(self) -> None:
                return None

            async def stop(self) -> None:
                raise RuntimeError("停机时炸了")

        app = SimpleNamespace(state=SimpleNamespace(context=None))
        monkeypatch.setattr(main_module, "load_runtime_settings", lambda _: Settings(_env_file=None, data_dir=tmp_path))
        monkeypatch.setattr(main_module, "build", lambda: FakeContext())

        async with main_module.lifespan(app):
            pass

        assert active() is None
        assert app.state.context is None

    async def test_waiting_page_served_before_phone_returns_control(self, monkeypatch, tmp_path):
        import asyncio
        from types import SimpleNamespace

        from httpx import ASGITransport, AsyncClient

        from app import main as main_module
        from clients.sync.control import Control

        control = Control(tmp_path / "handoff.db")
        proof = control.begin("phone", "fixture-phone")
        control.complete(proof, "fixture-phone")
        link = SimpleNamespace(control=control, lock=control.lock, last_contact=0, cloud_brain_mode=False,
                               close=lambda: None)
        monkeypatch.setattr("clients.sync.link.Link", lambda *args, **kwargs: link)
        calls = []

        async def start():
            calls.append("start")

        async def stop():
            calls.append("stop")

        async def stop_channels():
            pass

        settings = Settings(_env_file=None, data_dir=tmp_path, client_link_enabled=True)
        runtime = SimpleNamespace(start=start, stop=stop, client=SimpleNamespace(connected=False), settings=settings,
                                  tts=SimpleNamespace())
        monkeypatch.setattr(main_module, "load_runtime_settings", lambda _: settings)
        monkeypatch.setattr(main_module, "build", lambda _: runtime)
        monkeypatch.setattr("clients.sync.host.HostedChannels",
                            lambda *_: SimpleNamespace(start=lambda: None, stop=stop_channels))
        app = main_module.create_app()
        async with (
            main_module.lifespan(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as http,
        ):
            waiting = await http.get("/health")
            assert waiting.status_code == 503 and waiting.json()["status"] == "waiting_for_phone"
            assert "等待手机交还总控" in (await http.get("/")).text
            assert (await http.get("/api/status")).status_code == 503
            assert not calls
            proof = control.begin("pc", "fixture-pc")
            control.complete(proof, "fixture-pc")
            for _ in range(30):
                if (await http.get("/health")).json()["status"] == "degraded":
                    break
                await asyncio.sleep(.02)
            assert calls == ["start"]
            assert "等待手机交还总控" not in (await http.get("/")).text
        assert calls == ["start", "stop"]
