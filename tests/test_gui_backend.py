"""图形界面后端：配置热改写、NapCat 引导、表情包管理。

这些接口是「用户永远不需要碰命令行」的实现基础，所以校验必须硬——
配置写错一个类型，机器人可能就静默不工作了。
"""

from __future__ import annotations

import base64
import json
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.admin import napcat_api
from app.admin.access_api import router as access_router
from app.admin.api import get_context
from app.admin.benchmark_api import router as benchmark_router
from app.admin.clients_api import router as clients_router
from app.admin.config_api import router as config_router
from app.admin.journal_api import router as journal_router
from app.admin.life_api import router as life_router
from app.admin.life_templates_api import router as life_templates_router
from app.admin.memory_api import router as memory_router
from app.admin.monitor_api import router as monitor_router
from app.admin.napcat_api import router as napcat_router
from app.admin.nouns_api import router as nouns_router
from app.admin.packets_api import router as packets_router
from app.admin.plans_api import router as plans_router
from app.admin.proactive_api import router as proactive_router
from app.admin.sticker_api import router as sticker_router
from app.config import CONFIG_FIELDS, CONFIG_SECTIONS, Settings
from app.life.templates import get_plan
from app.services import AppContext, build

PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


@pytest.fixture
def context(tmp_path: Path) -> Iterator[AppContext]:
    settings = Settings(_env_file=None, data_dir=tmp_path, log_level="WARNING")  # type: ignore[arg-type]
    ctx = build(settings)
    try:
        yield ctx
    finally:
        ctx.memory.db.close()


@pytest.fixture
def client(context: AppContext) -> Iterator[TestClient]:
    app = FastAPI()
    app.include_router(proactive_router)
    app.include_router(access_router)
    app.include_router(config_router)
    app.include_router(journal_router)
    app.include_router(napcat_router)
    app.include_router(sticker_router)
    app.include_router(memory_router)
    app.include_router(packets_router)
    app.include_router(nouns_router)
    app.include_router(life_router)
    app.include_router(life_templates_router)
    app.include_router(clients_router)
    app.include_router(plans_router)
    app.include_router(monitor_router)
    app.include_router(benchmark_router)
    app.dependency_overrides[get_context] = lambda: context
    with TestClient(app) as test_client:
        yield test_client


# ============================================================== 配置 schema


def test_director_details_reach_console_and_companion(client: TestClient, context: AppContext) -> None:
    context.settings.life_schedule_templates_enabled = True
    now = context.clock.now().replace(hour=9, minute=22)
    context.clock.now = lambda: now
    db = context.memory.db
    day = now.date()
    assert client.get("/api/life/day-plan").json()["day_theme"] == ""
    assert client.get("/api/clients/life").json()["day_theme"] == ""

    plan = get_plan(db, context.memory.world_id, day)
    theme = "窗外的薄雾散开，琴弦的余音慢慢落下。"
    detail = "练琴时拨片边缘有一道细纹。\n".ljust(260, "弦")
    hook = "换一枚拨片会有什么不同？".ljust(150, "音")
    plan.update(day_theme=theme, director_status="drafted")
    phase = plan["phases"][-2]
    phase.update(director_detail=detail, micro_hook=hook)
    db.execute("UPDATE life_day_plans SET plan_json=? WHERE world_id='default' AND date=?",
               (json.dumps(plan, ensure_ascii=False), day.isoformat()))

    paths = ["/api/life/day-plan", "/api/clients/life"]
    for path in paths:
        response = client.get(path)
        assert response.status_code == 200
        view = response.json()
        assert view["day_theme"] == theme
        row = next(row for row in view["timeline"] if row["id"] == phase["phase_id"])
        assert (row["detail"], row["micro_hook"]) == (detail, hook)

    now += timedelta(days=1)
    history = client.get("/api/life/day-plan", params={"date": day.isoformat()}).json()
    assert history["day_theme"] == theme


def test_director_config_accepts_zero_soft_cooldowns(client: TestClient, context: AppContext) -> None:
    update = {
        "schedule_reading_cooldown_hours": 0,
        "moments_cooldown_hours": 0,
        "life_seasonal_search_enabled": True,
    }
    result = client.put("/api/config", json={"values": update})
    assert result.status_code == 200 and result.json()["ok"]
    fields = {field["key"]: field for section in client.get("/api/config").json()["sections"]
              for field in section["fields"]}
    for key, value in update.items():
        assert fields[key]["value"] == value
    assert fields["schedule_reading_cooldown_hours"]["minimum"] == fields["moments_cooldown_hours"]["minimum"] == 0
    assert fields["proactive_greet_daily"]["value"] is False
    assert fields["proactive_bedtime_daily"]["value"] is True
    assert context.moments.cooldown_minutes(context.clock.now()) == 0


class TestConfigSchema:
    def test_every_field_exists_on_settings(self) -> None:
        """schema 里写了但 Settings 上没有的字段，会让界面存了个寂寞。"""
        missing = [key for key in CONFIG_FIELDS if not hasattr(Settings(), key)]
        assert missing == [], f"schema 与 Settings 不一致: {missing}"

    def test_sections_have_no_duplicate_keys(self) -> None:
        keys = [field.key for section in CONFIG_SECTIONS for field in section.fields]
        assert len(keys) == len(set(keys))

    def test_restart_flags_are_sane(self) -> None:
        # 监听端口 / 连接方式这类进程启动时定死的东西必须标 restart
        for key in ("admin_port", "admin_host", "onebot_mode"):
            assert CONFIG_FIELDS[key].restart is True, key
        # 行为类的东西不该要求重启
        for key in ("sticker_probability", "proactive_enabled", "debounce_seconds"):
            assert CONFIG_FIELDS[key].restart is False, key

    def test_secrets_are_marked(self) -> None:
        for key in ("llm_chat_api_key", "onebot_reverse_token", "admin_token"):
            assert CONFIG_FIELDS[key].secret is True, key


class TestConfigApi:
    def test_get_returns_schema_and_values(self, client: TestClient) -> None:
        payload = client.get("/api/config").json()
        assert len(payload["sections"]) == len(CONFIG_SECTIONS)
        titles = [section["title"] for section in payload["sections"]]
        assert "模型与 API" in titles
        assert "消息渠道与配对" in titles

        first = payload["sections"][0]["fields"][0]
        for key in ("key", "label", "type", "hint", "secret", "restart", "value"):
            assert key in first, key

    def test_secrets_never_leak(self, client: TestClient, context: AppContext) -> None:
        context.settings.llm_chat_api_key = "sk-super-secret-value"
        payload = client.get("/api/config").json()
        assert "sk-super-secret-value" not in json.dumps(payload, ensure_ascii=False)

        field = next(
            item
            for section in payload["sections"]
            for item in section["fields"]
            if item["key"] == "llm_chat_api_key"
        )
        assert field["hasValue"] is True

    def test_save_applies_immediately(self, client: TestClient, context: AppContext) -> None:
        """热改写：保存后同一个 Settings 实例上就能读到新值。"""
        response = client.put(
            "/api/config",
            json={"values": {"llm_chat_api_key": "sk-new", "proactive_daily_max": 7}},
        )
        assert response.status_code == 200
        assert set(response.json()["applied"]) == {"llm_chat_api_key", "proactive_daily_max"}
        assert context.settings.proactive_daily_max == 7
        assert context.settings.llm_chat_api_key == "sk-new"

    def test_bind_one_private_qq(self, client, context):
        assert client.put("/api/config", json={"values": {"allowed_users": "123,456"}}).status_code == 400
        result = client.put("/api/config", json={"values": {"allowed_users": "123"}}).json()
        assert result["contactsAdded"] == ["private:123"]
        assert context.contacts.get("private", 123) is not None
        assert client.put("/api/config", json={"values": {"allowed_groups": "456"}}).json()["ok"] is False
        assert context.contacts.get("group", 456) is None

    def test_save_persists_and_reloads(self, client: TestClient, context: AppContext, tmp_path: Path) -> None:
        client.put("/api/config", json={"values": {"proactive_daily_max": 9, "bot_nickname": "小睦"}})

        # 新开一个 Settings + ConfigStore，模拟重启
        from app.config_store import ConfigStore
        from app.memory.db import Database

        db = Database(context.settings.db_path)
        try:
            fresh = Settings(_env_file=None, data_dir=tmp_path)  # type: ignore[arg-type]
            stack = ConfigStore(db)
            applied = stack.apply_to(fresh)
        finally:
            db.close()

        assert "proactive_daily_max" in applied
        assert fresh.proactive_daily_max == 9
        assert fresh.bot_nickname == "小睦"

    def test_empty_secret_means_unchanged(self, client: TestClient, context: AppContext) -> None:
        """界面不可能回显明文，所以密钥字段留空必须被当成「没改」。"""
        context.settings.llm_chat_api_key = "sk-original"
        response = client.put("/api/config", json={"values": {"llm_chat_api_key": ""}})
        assert response.status_code == 200
        assert response.json()["applied"] == []
        assert context.settings.llm_chat_api_key == "sk-original"

    def test_out_of_range_rejected(self, client: TestClient) -> None:
        response = client.put("/api/config", json={"values": {"max_bubbles": 999}})
        assert response.status_code == 200
        assert response.json()["ok"] is False
        assert "max_bubbles" in response.json()["rejected"]

    def test_proactive_daily_max_is_not_capped_at_20(
        self, client: TestClient, context: AppContext
    ) -> None:
        response = client.put("/api/config", json={"values": {"proactive_daily_max": 999}})
        assert response.status_code == 200
        assert response.json()["ok"] is True
        assert context.settings.proactive_daily_max == 999

    def test_unknown_key_rejected(self, client: TestClient) -> None:
        response = client.put("/api/config", json={"values": {"不存在的项": 1}})
        assert response.json()["rejected"]["不存在的项"] == "未知配置项"

    def test_bool_coercion(self, client: TestClient, context: AppContext) -> None:
        client.put("/api/config", json={"values": {"proactive_enabled": "false"}})
        assert context.settings.proactive_enabled is False
        client.put("/api/config", json={"values": {"proactive_enabled": "true"}})
        assert context.settings.proactive_enabled is True

    def test_single_qq_accepts_list(self, client, context):
        assert client.put("/api/config", json={"values": {"allowed_users": [123]}}).status_code == 200
        assert context.settings.allowed_users == [123]

    def test_time_coercion(self, client: TestClient, context: AppContext) -> None:
        client.put("/api/config", json={"values": {"sleep_start": "01:15"}})
        assert context.settings.sleep_start.hour == 1
        assert context.settings.sleep_start.minute == 15

    def test_restart_flagged_in_response(self, client: TestClient) -> None:
        payload = client.put("/api/config", json={"values": {"admin_port": 9090}}).json()
        assert payload["restartRequired"] == ["admin_port"]
        assert "重启" in payload["message"]

    def test_no_restart_for_behavior(self, client: TestClient) -> None:
        payload = client.put("/api/config", json={"values": {"sticker_probability": 0.5}}).json()
        assert payload["restartRequired"] == []
        assert "立即生效" in payload["message"]

    def test_empty_payload_rejected(self, client: TestClient) -> None:
        assert client.put("/api/config", json={"values": {}}).status_code == 400

    def test_reset_restores_defaults(self, client: TestClient, context: AppContext) -> None:
        client.put("/api/config", json={"values": {"proactive_daily_max": 15}})
        assert context.settings.proactive_daily_max == 15
        assert client.post("/api/config/reset", json={"keys": ["proactive_daily_max"]}).status_code == 200
        assert context.settings.proactive_daily_max == Settings().proactive_daily_max

    def test_export_masks_secrets(self, client: TestClient, context: AppContext) -> None:
        context.settings.llm_chat_api_key = "sk-do-not-leak-me"
        payload = client.get("/api/config/export").json()
        assert "sk-do-not-leak-me" not in json.dumps(payload, ensure_ascii=False)


class TestSetupCheck:
    def test_reports_missing_chat_key(self, client: TestClient) -> None:
        payload = client.get("/api/config/check").json()
        assert payload["ready"] is False
        chat = next(item for item in payload["items"] if item["key"] == "chat")
        assert chat["ok"] is False
        assert "不会回复" in chat["hint"]

    def test_ready_when_configured(self, client: TestClient, context: AppContext) -> None:
        context.settings.llm_chat_api_key = "sk-x"
        # 名单已经落库了，所以体检看的是 contacts 而不是配置里的那串号码
        context.contacts.add(kind="private", peer_id=123, share_default_world=True)
        payload = client.get("/api/config/check").json()
        chat = next(item for item in payload["items"] if item["key"] == "chat")
        users = next(item for item in payload["items"] if item["key"] == "whitelist")
        assert chat["ok"] and users["ok"]
        # NapCat 没连上，所以整体还不算 ready
        assert payload["requiredReady"] == 2


# ============================================================== NapCat 引导


class TestNapCat:
    def test_status_shape(self, client: TestClient) -> None:
        payload = client.get("/api/napcat/status").json()
        assert payload["canLogin"] is False
        assert "不能替你登录" in payload["loginNote"]
        assert "reverseUrl" in payload["onebot"]
        assert payload["onebot"]["reverseUrl"].startswith("ws://127.0.0.1:")

    def test_status_handler_runs_off_the_event_loop(self) -> None:
        """状态接口必须**不是**协程函数。

        它要查进程（PowerShell/tasklist）、扫盘找安装目录、探端口，一次几秒。
        写成 `async def` 就全压在唯一的事件循环上；前端每几秒轮询一次，
        期间机器人的消息处理会被一起卡住。FastAPI 会把同步处理函数放进线程池。
        """
        import inspect

        from app.admin import napcat_api

        assert not inspect.iscoroutinefunction(napcat_api.status)

    def test_guide_has_actionable_steps(self, client: TestClient) -> None:
        payload = client.get("/api/napcat/guide").json()
        assert len(payload["steps"]) >= 4
        assert payload["reverseUrl"].endswith("/ws/onebot")

    def test_set_path_rejects_missing(self, client: TestClient) -> None:
        assert client.post("/api/napcat/path", json={"path": "Z:\\nope"}).status_code == 400

    def test_set_path_accepts_directory(self, client: TestClient, context: AppContext, tmp_path: Path) -> None:
        target = tmp_path / "NapCat"
        target.mkdir()
        response = client.post("/api/napcat/path", json={"path": str(target)})
        assert response.status_code == 200
        assert context.settings.napcat_path == str(target)

    def test_set_path_accepts_launcher_file(self, client: TestClient, tmp_path: Path) -> None:
        target = tmp_path / "NapCat"
        target.mkdir()
        launcher = target / "NapCatWinBootMain.exe"
        launcher.write_bytes(b"fake")
        response = client.post("/api/napcat/path", json={"path": str(launcher)})
        assert response.status_code == 200
        assert response.json()["path"] == str(target)

    def test_launch_without_install_gives_guidance(
        self, client: TestClient, context: AppContext, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        context.settings.napcat_path = ""
        # 开发机上真的装了 NapCat 时，不能让测试顺手把它启动起来
        monkeypatch.setattr("app.admin.napcat_api.detect_installs", lambda: [])
        response = client.post("/api/napcat/launch")
        # 这台机器没装 NapCat → 404 且提示怎么装
        assert response.status_code in (404, 400)
        assert "NapCat" in response.json()["detail"]

    def test_open_webui_when_down(
        self, client: TestClient, context: AppContext, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        context.settings.napcat_webui_url = "http://127.0.0.1:1/webui"
        # 开发机上 NapCat 可能真的在跑（6099 开着），测「没起来」就得自己造
        monkeypatch.setattr(napcat_api, "_port_open", lambda *args, **kwargs: False)
        response = client.post("/api/napcat/open-webui")
        assert response.status_code == 400
        assert "先启动 NapCat" in response.json()["detail"]

    # ------------------------------------------------- 纯 Shell 版的启动细节
    #
    # 这一组盯的是 v1 那个「启动按钮点不出二维码」的 bug：
    # NapCatWinBootMain.exe 是底层引导程序，必须带参数 + 环境变量才能用，
    # 裸跑它只会得到一个僵尸进程。所以候选顺序里 `.bat` 必须排在它前面。

    def test_bat_launcher_wins_over_boot_main(self, tmp_path: Path) -> None:
        directory = tmp_path / "NapCat"
        directory.mkdir()
        (directory / "NapCatWinBootMain.exe").write_bytes(b"fake")
        (directory / "launcher.bat").write_text("@echo off", encoding="ascii")
        assert napcat_api._find_launcher(directory).endswith("launcher.bat")

    def test_boot_main_is_never_picked_as_launcher(self, tmp_path: Path) -> None:
        """目录里只有引导程序时，不该拿它当启动入口。"""
        directory = tmp_path / "NapCat"
        directory.mkdir()
        (directory / "NapCatWinBootMain.exe").write_bytes(b"fake")
        assert napcat_api._find_launcher(directory) == ""

    def test_shell_entry_needs_all_three_files(self, tmp_path: Path) -> None:
        directory = tmp_path / "NapCat"
        directory.mkdir()
        assert napcat_api._shell_entry(directory) is None

        for name in ("NapCatWinBootMain.exe", "NapCatWinBootHook.dll", "napcat.mjs"):
            (directory / name).write_bytes(b"fake")
        entry = napcat_api._shell_entry(directory)
        assert entry is not None
        assert entry.hook.name == "NapCatWinBootHook.dll"

    def test_boot_env_sets_every_variable_launcher_bat_sets(self, tmp_path: Path) -> None:
        """少一个 NAPCAT_* 变量，napcat.mjs 就找不到自己了。"""
        directory = tmp_path / "NapCat"
        directory.mkdir()
        for name in ("NapCatWinBootMain.exe", "NapCatWinBootHook.dll", "napcat.mjs"):
            (directory / name).write_bytes(b"fake")
        entry = napcat_api._shell_entry(directory)
        assert entry is not None

        env = napcat_api._boot_env(directory, entry)
        for key in (
            "NAPCAT_PATCH_PACKAGE",
            "NAPCAT_LOAD_PATH",
            "NAPCAT_INJECT_PATH",
            "NAPCAT_LAUNCHER_PATH",
            "NAPCAT_MAIN_PATH",
        ):
            assert key in env, key
        assert env["NAPCAT_MAIN_PATH"].endswith("napcat.mjs")

    def test_qq_path_falls_back_to_neighbour_directory(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """注册表找不到 QQ 时，挨着 NapCat 找。"""
        monkeypatch.setattr(napcat_api, "_qq_from_registry", lambda: "")
        directory = tmp_path / "NapCat"
        (directory / "QQ").mkdir(parents=True)
        (directory / "QQ" / "QQ.exe").write_bytes(b"fake")
        assert napcat_api.resolve_qq_path(directory).endswith("QQ.exe")

    def test_status_reports_the_three_signals_separately(
        self, client: TestClient, context: AppContext
    ) -> None:
        """「进程在跑」不等于「登录成功」——界面要能分开说。"""
        payload = client.get("/api/napcat/status").json()
        assert "running" in payload
        assert "webuiOpen" in payload
        assert payload["onebot"]["connected"] is False
        assert payload["shellReady"] is False
        assert "consoleTail" in payload

    def test_console_tail_strips_ansi_colours(
        self, client: TestClient, context: AppContext
    ) -> None:
        """NapCat 的输出带颜色码，直接显示给用户就是一堆乱码。"""
        log_path = Path(context.settings.logs_dir) / napcat_api.CONSOLE_LOG_NAME
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_bytes("10-14 [\x1b[32minfo\x1b[39m] 网络已连接\n".encode())

        payload = client.get("/api/napcat/status").json()
        assert "网络已连接" in payload["consoleTail"]
        assert "\x1b" not in payload["consoleTail"]

    def test_status_scrapes_qrcode_path_and_webui_token(
        self, client: TestClient, context: AppContext
    ) -> None:
        log_path = Path(context.settings.logs_dir) / napcat_api.CONSOLE_LOG_NAME
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_bytes(
            (
                "[WebUi] WebUi User Panel Url: http://127.0.0.1:6099/webui?token=abc123\n"
                "二维码已保存到 D:\\NapCat\\cache\\qrcode.png\n"
            ).encode()
        )

        payload = client.get("/api/napcat/status").json()
        assert payload["webuiUrlWithToken"].endswith("token=abc123")
        assert payload["qrcodeAt"].endswith("qrcode.png")
        assert payload["qrcodeAvailable"] is False  # 文件本身不存在

    def test_status_lists_quick_login_accounts(
        self, client: TestClient, context: AppContext
    ) -> None:
        log_path = Path(context.settings.logs_dir) / napcat_api.CONSOLE_LOG_NAME
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_bytes("可用于快速登录 of QQ：\n1. 1000000001 小林\n".encode())

        payload = client.get("/api/napcat/status").json()
        assert payload["quickLogin"] == [{"qq": "1000000001", "nick": "小林"}]

    def test_qrcode_endpoint_404_before_login(
        self, client: TestClient, context: AppContext, tmp_path: Path
    ) -> None:
        context.settings.napcat_path = str(tmp_path / "NapCat")
        assert client.get("/api/napcat/qrcode").status_code == 404

    def test_qrcode_endpoint_serves_the_png(
        self, client: TestClient, context: AppContext, tmp_path: Path
    ) -> None:
        directory = tmp_path / "NapCat"
        (directory / "cache").mkdir(parents=True)
        (directory / "cache" / "qrcode.png").write_bytes(PNG_BYTES)
        context.settings.napcat_path = str(directory)

        response = client.get("/api/napcat/qrcode")
        assert response.status_code == 200
        assert response.headers["content-type"] == "image/png"
        assert response.content == PNG_BYTES

    # ------------------------------------------------ 重复启动 / 端口 / token
    #
    # 这一组盯着三个把用户绕晕的真问题：
    #   1. 已经有一个 NapCat 在跑，再点一次「启动」又起一个 —— QQ 只允许一个客户端
    #      登同一个号，第二个必然失败，还把 WebUI 端口顶到 6100。
    #   2. 「打开登录界面」用的是不带 token 的裸地址 —— NapCat 的 WebUI 有鉴权，
    #      于是停在「请输入 token」那一屏，而 token 用户根本找不到。
    #   3. 「结束进程」只杀 NapCatWinBootMain，不杀它拉起来的 QQ —— 端口还被占着，
    #      再启动照样失败，看起来就像「结束不了」。

    def test_launch_refuses_when_already_running(
        self, client: TestClient, context: AppContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        context.settings.napcat_path = str(tmp_path)
        monkeypatch.setattr(napcat_api, "running_napcat_pids", lambda: [1234])

        response = client.post("/api/napcat/launch", json={})
        assert response.status_code == 409
        detail = response.json()["detail"]
        assert "已经在跑" in detail
        assert "1234" in detail
        # 提示里要给出出路，而不是只说「不行」
        assert "重启 NapCat" in detail

    def test_launch_refuses_when_only_the_webui_is_up(
        self, client: TestClient, context: AppContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """**这条是关键。**

        NapCatWinBootMain.exe 是一次性引导程序：注入完 DLL 就退出了，真正干活的是
        QQ 进程里的 NapCat 运行时。所以「按进程名查不到」不等于「没在跑」——用户
        就是照着进程名放行了第二次启动，新实例把旧的挤掉、自己又登不上，两头空。
        WebUI 端口才是硬信号。
        """
        context.settings.napcat_path = str(tmp_path)
        monkeypatch.setattr(napcat_api, "running_napcat_pids", lambda: [])
        monkeypatch.setattr(napcat_api, "_port_open", lambda *a, **k: True)

        response = client.post("/api/napcat/launch", json={})
        assert response.status_code == 409
        assert "登录界面还在" in response.json()["detail"]

    def test_quick_login_failure_falls_back_to_qrcode(
        self, client: TestClient, context: AppContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """快速登录失败要自动改走扫码。

        失败时 NapCat 报的是「已登录,无法重复登录」，真实原因通常是本机没存下这个号
        的凭据。与其留一个登不进去的实例让用户自己收拾，不如直接把二维码给他。
        """
        context.settings.napcat_path = str(tmp_path)
        monkeypatch.setattr(napcat_api, "running_napcat_pids", lambda: [])
        monkeypatch.setattr(napcat_api, "_port_open", lambda *a, **k: False)
        attempts: list[str] = []

        async def fake_launch(context_, *, qq, qq_path_override, directory, entry):
            attempts.append(qq)
            if qq:
                return {"ok": True, "qrcodeAvailable": False, "hint": "快速登录没成功。"}
            return {"ok": True, "qrcodeAvailable": True, "hint": ""}

        async def fake_stop() -> dict:
            return {"killed": [], "portsFree": True}

        monkeypatch.setattr(napcat_api, "_do_launch", fake_launch)
        monkeypatch.setattr(napcat_api, "_stop_napcat", fake_stop)

        response = client.post("/api/napcat/launch", json={"qq": "1000000002"})
        assert response.status_code == 200
        assert attempts == ["1000000002", ""]  # 先试快速登录，失败后改扫码
        body = response.json()
        assert body["qrcodeAvailable"] is True
        assert body["fallbackFrom"] == "1000000002"
        assert "二维码" in body["note"]

    def test_quick_login_success_does_not_relaunch(
        self, client: TestClient, context: AppContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """成功就别多此一举地重启——那会白等一个登录周期。"""
        context.settings.napcat_path = str(tmp_path)
        monkeypatch.setattr(napcat_api, "running_napcat_pids", lambda: [])
        monkeypatch.setattr(napcat_api, "_port_open", lambda *a, **k: False)
        attempts: list[str] = []

        async def fake_launch(context_, *, qq, qq_path_override, directory, entry):
            attempts.append(qq)
            return {"ok": True, "qrcodeAvailable": True, "hint": ""}

        monkeypatch.setattr(napcat_api, "_do_launch", fake_launch)
        response = client.post("/api/napcat/launch", json={"qq": "1000000002"})
        assert response.status_code == 200
        assert attempts == ["1000000002"]
        assert "fallbackFrom" not in response.json()

    def test_launch_force_stops_first(
        self, client: TestClient, context: AppContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """force=True（界面上的「重启 NapCat」）要先清掉旧的再起。"""
        context.settings.napcat_path = str(tmp_path)
        monkeypatch.setattr(napcat_api, "running_napcat_pids", lambda: [1234])
        calls: list[str] = []

        async def fake_stop() -> dict:
            calls.append("stop")
            return {"killed": [1234], "portsFree": True}

        async def fake_launch(context_, **kwargs):
            calls.append("launch")
            return {"ok": True, "pid": 999}

        monkeypatch.setattr(napcat_api, "_stop_napcat", fake_stop)
        monkeypatch.setattr(napcat_api, "_do_launch", fake_launch)

        response = client.post("/api/napcat/launch", json={"force": True})
        assert response.status_code == 200
        assert calls == ["stop", "launch"]

    def test_restart_stops_then_launches(
        self, client: TestClient, context: AppContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        context.settings.napcat_path = str(tmp_path)
        calls: list[str] = []

        async def fake_stop() -> dict:
            calls.append("stop")
            return {"killed": [1, 2], "portsFree": True}

        async def fake_launch(context_, **kwargs):
            calls.append("launch")
            return {"ok": True, "command": ["napcat"], "qrcodeAvailable": True}

        monkeypatch.setattr(napcat_api, "_stop_napcat", fake_stop)
        monkeypatch.setattr(napcat_api, "_do_launch", fake_launch)

        response = client.post("/api/napcat/restart", json={})
        assert response.status_code == 200
        assert calls == ["stop", "launch"]
        assert response.json()["stopped"] == [1, 2]

    def test_restart_refuses_when_ports_stay_busy(
        self, client: TestClient, context: AppContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """端口没释放就硬启动，只会得到又一个连不上的实例。"""
        context.settings.napcat_path = str(tmp_path)

        async def fake_stop() -> dict:
            return {"killed": [1], "portsFree": False}

        monkeypatch.setattr(napcat_api, "_stop_napcat", fake_stop)
        response = client.post("/api/napcat/restart", json={})
        assert response.status_code == 500
        assert "端口" in response.json()["detail"]

    def test_webui_target_reads_port_and_token_from_console(
        self, client: TestClient, context: AppContext
    ) -> None:
        """端口被顶到 6100 时要读得出来，token 也要一起拿到。"""
        log_path = Path(context.settings.logs_dir) / napcat_api.CONSOLE_LOG_NAME
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_bytes(
            b"[WebUi] WebUi User Panel Url: http://127.0.0.1:6100/webui?token=deadbeef\n"
        )

        payload = client.get("/api/napcat/status").json()
        assert payload["webuiPort"] == 6100
        assert payload["webuiToken"] == "deadbeef"
        assert payload["webuiUrl"].endswith("webui?token=deadbeef")

    def test_webui_target_falls_back_to_probing(
        self, client: TestClient, context: AppContext, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """日志里读不到（比如刚重启过）就探端口，至少要把地址给对。"""
        monkeypatch.setattr(napcat_api, "_port_open", lambda port, *a, **k: port == 6101)
        payload = client.get("/api/napcat/status").json()
        assert payload["webuiPort"] == 6101
        assert payload["webuiToken"] == ""

    def test_open_webui_uses_the_token_url(
        self, client: TestClient, context: AppContext, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """不带 token 打开 = 让用户对着「请输入 token」发呆。"""
        log_path = Path(context.settings.logs_dir) / napcat_api.CONSOLE_LOG_NAME
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_bytes(
            b"[WebUi] WebUi User Panel Url: http://127.0.0.1:6099/webui?token=cafe1234\n"
        )
        monkeypatch.setattr(napcat_api, "_port_open", lambda *a, **k: True)
        opened: list[str] = []
        monkeypatch.setattr(napcat_api.os, "startfile", lambda url: opened.append(url), raising=False)

        response = client.post("/api/napcat/open-webui")
        assert response.status_code == 200
        assert opened and "token=cafe1234" in opened[0]
        assert response.json()["token"] == "cafe1234"

    # ------------------------------------------- 进程树：谁才是 NapCat 的 QQ
    #
    # 用户自己的 QQ 和 NapCat 拉起来的 QQ **路径完全一样**，只有父子关系能区分。
    # 认错了就会把用户的 QQ 杀掉，所以这段逻辑必须单独钉死。

    def test_qq_children_of_napcat_are_identified(self) -> None:
        snapshot = [
            # NapCat → QQ → 它的子进程
            {"pid": 100, "parent": 1, "name": "NapCatWinBootMain.exe"},
            {"pid": 200, "parent": 100, "name": "QQ.exe"},
            {"pid": 201, "parent": 200, "name": "QQ.exe"},
            # 用户自己的 QQ：父链上没有任何 NapCat
            {"pid": 300, "parent": 1, "name": "QQ.exe"},
            {"pid": 301, "parent": 300, "name": "QQ.exe"},
        ]
        found = napcat_api._napcat_qq_pids(snapshot, {100})
        assert found == [200, 201]
        assert 300 not in found and 301 not in found

    def test_orphan_qq_is_not_claimed(self) -> None:
        """父进程已经退出的 QQ 认不出来 —— 宁可不杀，也不能错杀用户的 QQ。"""
        snapshot = [{"pid": 200, "parent": 999999, "name": "QQ.exe"}]
        assert napcat_api._napcat_qq_pids(snapshot, {100}) == []

    def test_terminate_kills_qq_before_napcat(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """顺序不能反：先杀父进程，父子关系就断了，那些 QQ 会变成认不出来的孤儿。"""
        snapshot = [
            {"pid": 100, "parent": 1, "name": "NapCatWinBootMain.exe"},
            {"pid": 200, "parent": 100, "name": "QQ.exe"},
        ]
        killed: list[str] = []

        class _Done:
            returncode = 0

        def fake_run(args: list[str], **kwargs: object) -> _Done:
            killed.append(args[-1])
            return _Done()

        monkeypatch.setattr(napcat_api, "_process_snapshot", lambda: snapshot)
        monkeypatch.setattr(napcat_api, "_run_quiet", fake_run)

        result = napcat_api.terminate_napcat()
        assert killed == ["200", "100"]  # QQ 先，NapCat 后
        assert result["qq"] == [200]
        assert result["killed"] == [200, 100]

    def test_process_snapshot_survives_garbage(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """PowerShell 有可能输出乱七八糟的东西，不能因此崩掉。"""
        class _Out:
            returncode = 0
            stdout = b"not json at all"

        monkeypatch.setattr(napcat_api, "_run_quiet", lambda *a, **k: _Out())
        assert napcat_api._process_snapshot() == []


# ============================================================== 表情包管理


def _upload(client: TestClient, name: str, data: bytes = PNG_BYTES) -> dict:
    return client.post(
        "/api/stickers/upload",
        files={"file": (name, data, "image/png")},
        data={"tag": Path(name).stem},
    ).json()


class TestStickerApi:
    def test_empty_library(self, client: TestClient) -> None:
        payload = client.get("/api/stickers").json()
        assert payload["total"] == 0
        assert payload["flat"] == []

    def test_upload_uses_filename_as_tag(self, client: TestClient) -> None:
        payload = _upload(client, "递黄瓜.png")
        assert payload["ok"] and payload["tag"] == "递黄瓜"

        listing = client.get("/api/stickers").json()
        assert listing["total"] == 1
        assert listing["tags"] == ["递黄瓜"]

    def test_upload_rejects_non_image(self, client: TestClient) -> None:
        response = client.post(
            "/api/stickers/upload",
            files={"file": ("x.txt", b"hello", "text/plain")},
            data={"tag": "x"},
        )
        assert response.status_code == 400

    def test_upload_dedupes_name(self, client: TestClient) -> None:
        first = _upload(client, "递黄瓜.png")
        second = _upload(client, "递黄瓜.png")
        assert first["name"] != second["name"]
        assert second["name"].startswith("递黄瓜_")

    def test_rename_changes_tag(self, client: TestClient, context: AppContext) -> None:
        _upload(client, "01.png")
        response = client.post("/api/stickers/rename", json={"name": "01.png", "tag": "盯着你"})
        assert response.status_code == 200
        assert response.json()["tag"] == "盯着你"
        assert client.get("/api/stickers").json()["tags"] == ["盯着你"]

    def test_rename_rejects_collision(self, client: TestClient) -> None:
        _upload(client, "a.png")
        _upload(client, "b.png")
        assert client.post("/api/stickers/rename", json={"name": "b.png", "tag": "a"}).status_code == 409

    def test_rename_strips_illegal_chars(self, client: TestClient) -> None:
        _upload(client, "a.png")
        response = client.post("/api/stickers/rename", json={"name": "a.png", "tag": 'my/fav:tag?*'})
        assert response.status_code == 200
        assert "/" not in response.json()["tag"]

    def test_file_endpoint_serves_image(self, client: TestClient) -> None:
        _upload(client, "递黄瓜.png")
        response = client.get("/api/stickers/file/递黄瓜.png")
        assert response.status_code == 200
        assert response.content == PNG_BYTES

    def test_file_endpoint_blocks_escape(self, client: TestClient) -> None:
        assert client.get("/api/stickers/file/..%2F..%2Fmutsumi.db").status_code == 404

    def test_delete(self, client: TestClient) -> None:
        _upload(client, "临时.png")
        assert client.post("/api/stickers/delete", json={"name": "临时.png"}).status_code == 200
        assert client.get("/api/stickers").json()["total"] == 0

    def test_delete_missing_404(self, client: TestClient) -> None:
        assert client.post("/api/stickers/delete", json={"name": "没有.png"}).status_code == 404

    def test_emotion_directory_supported(self, client: TestClient, context: AppContext) -> None:
        """兼容旧结构：子目录名当情绪标签。"""
        emotion_dir = context.settings.stickers_dir / "shy"
        emotion_dir.mkdir(parents=True, exist_ok=True)
        (emotion_dir / "1.png").write_bytes(PNG_BYTES)
        context.stickers.reload()

        payload = client.get("/api/stickers").json()
        assert payload["total"] == 1
        assert "shy" in payload["byEmotion"]
        assert payload["flat"] == []

    def test_library_picks_by_tag(self, client: TestClient, context: AppContext) -> None:
        _upload(client, "递黄瓜.png")
        context.stickers.reload()
        chosen = context.stickers.pick("递黄瓜", roll=0.0)
        assert chosen is not None
        assert chosen.stem == "递黄瓜"

    # ------------------------------------------------- 情绪对不上时发不发
    #
    # 这里原来有一条 `test_library_falls_back_to_any`，断言「点了个不存在的名字时
    # 随便发一张总比不发强」，并且真的实现了这个回退。实际效果正好相反：
    # 模型返回的 emotion 是英文（calm/happy/…），而表情包常用中文命名（开心.jpg），
    # 标签永远匹配不上 → 每次概率闸门一过就甩出一张跟当下情绪毫无关系的随机图。
    # 用户感受到的「表情包概率太高」，一半是这么来的。
    # 现在的原则：**一张不对味的表情包比不发表情包更糟。**

    def test_unknown_tag_does_not_send_a_random_sticker(
        self, client: TestClient, context: AppContext
    ) -> None:
        _upload(client, "递黄瓜.png")
        context.stickers.reload()
        assert context.stickers.pick("根本不存在的名字", roll=0.0) is None

    def test_english_emotion_maps_to_chinese_filename(
        self, client: TestClient, context: AppContext
    ) -> None:
        """模型给的是英文情绪，用户用的是中文文件名——中间必须翻译。"""
        for name in ("开心.png", "伤心.png", "害羞.png"):
            _upload(client, name)
        context.stickers.reload()

        assert context.stickers.pick("happy", roll=0.0).stem == "开心"
        assert context.stickers.pick("sad", roll=0.0).stem == "伤心"
        assert context.stickers.pick("shy", roll=0.0).stem == "害羞"

    def test_emotion_with_no_matching_file_sends_nothing(
        self, client: TestClient, context: AppContext
    ) -> None:
        """库里没有对得上的情绪图，就安静地不发。"""
        _upload(client, "开心.png")
        context.stickers.reload()
        assert context.stickers.pick("surprised", roll=0.0) is None

    def test_exact_and_longer_tags_share_one_pool(
        self, client: TestClient, context: AppContext
    ) -> None:
        """精确命中的标签和靠包含关系才对上的标签都要能被抽到。

        分两步做（先精确、命中就返回）的话，只要有个精确命中，
        「疲惫、困倦」这种就永远轮不到——tired 只会一直是「无聊」。
        """
        _upload(client, "无聊.png")
        _upload(client, "疲惫、困倦.png")
        context.stickers.reload()

        picked = {context.stickers.pick("tired", roll=0.0).stem for _ in range(40)}
        assert picked == {"无聊", "疲惫、困倦"}

    def test_old_emotion_directory_still_works(self, context: AppContext) -> None:
        """兼容旧结构：子目录名当情绪标签，仍然按情绪抽。"""
        emotion_dir = context.settings.stickers_dir / "shy"
        emotion_dir.mkdir(parents=True, exist_ok=True)
        (emotion_dir / "1.png").write_bytes(PNG_BYTES)
        context.stickers.reload()

        chosen = context.stickers.pick("shy", roll=0.0)
        assert chosen is not None
        assert chosen.parent.name == "shy"

    def test_default_probability_stays_low(self) -> None:
        """默认值是「点缀」级别。别顺手把它调回去——用户抱怨过太频繁。"""
        assert Settings().sticker_probability <= 0.05

    def test_probability_gate(self, context: AppContext) -> None:
        context.settings.sticker_probability = 0.0
        library = type(context.stickers)(
            context.settings.stickers_dir, enabled=True, probability=0.0
        )
        (context.settings.stickers_dir / "x.png").write_bytes(PNG_BYTES)
        library.reload()
        assert library.pick("x", roll=0.9) is None

    def test_listing_reports_which_emotions_work(
        self, client: TestClient, context: AppContext
    ) -> None:
        """界面要靠这个告诉用户「为什么她从不发惊讶的表情」。"""
        _upload(client, "开心.png")
        context.stickers.reload()

        payload = client.get("/api/stickers").json()
        assert payload["resolvable"]["happy"] == "开心.png"
        assert payload["resolvable"]["surprised"] == ""
        assert "observed" in payload
        assert "happy" in payload["emotionTags"]

    def test_test_endpoint(self, client: TestClient, context: AppContext) -> None:
        _upload(client, "递黄瓜.png")
        context.stickers.reload()
        payload = client.post("/api/stickers/test", json={"tag": "递黄瓜"}).json()
        assert payload["ok"] is True
        assert payload["name"] == "递黄瓜.png"

    def test_bulk_import(self, client: TestClient) -> None:
        encoded = base64.b64encode(PNG_BYTES).decode()
        payload = client.post(
            "/api/stickers/import",
            json={"files": [{"name": "甲.png", "data": encoded}, {"name": "坏.txt", "data": encoded}]},
        ).json()
        assert payload["imported"] == 1
        assert payload["skipped"] == ["坏.txt"]


# ====================================================== 主动消息的分区归属


class TestOwnerOnlyDelivery:
    def test_manual_send_rejects_other_targets(self, client, context):
        context.contacts.add(kind="private", peer_id=100, share_default_world=True)
        for conversation in ("group:100", "private:101"):
            assert client.post("/api/proactive/send", json={"conversationId": conversation, "send": True}).status_code == 400


class TestExtraJobsAreScheduled:
    """主动消息与生活推进这两个任务，必须真的在跑。

    **这是用户报「一上午四小时一次都没触发」的根因**：这两个任务原本在
    `memory.start()` **之后**登记，而 `Scheduler.add()` 只往规格表里塞一条、
    不创建循环 task。于是后台任务列表里两个任务都在、没有任何报错，
    但主动消息一次都没触发，「正在做的事」也从不自己往前走。

    `status()` 读的是规格表，所以"任务在不在列表里"查不出这个 bug ——
    必须看 `scheduled`（有没有活着的循环 task）。
    """

    def test_registered_before_the_scheduler_starts(self, context: AppContext) -> None:
        names = context.memory.scheduler.names()
        assert "companion_life" in names
        assert "proactive" not in names
        assert "life_advance" in names

    async def test_they_get_a_real_loop_after_start(self, context: AppContext) -> None:
        await context.memory.start()
        try:
            rows = {row["name"]: row for row in context.memory.scheduler.status()}
            assert rows["companion_life"]["scheduled"] is True, "主动消息没有循环 task"
            assert rows["life_advance"]["scheduled"] is True, "生活推进没有循环 task"
        finally:
            await context.memory.stop()

    async def test_life_job_actually_advances_the_activity(self, context: AppContext) -> None:
        """生活推进真的能改「正在做的事」。

        直接手动触发这个任务：等 30 秒的 initial_delay 太慢，而且这条要验证的是
        "任务能推进状态"，不是"调度器会等待"。
        """
        await context.memory.start()
        try:
            before = context.memory.state.get()
            await context.memory.scheduler.trigger("life_advance")
            after = context.memory.state.get()
            assert (before.activity, before.activity_updated) != (
                after.activity,
                after.activity_updated,
            )
        finally:
            await context.memory.stop()


# ====================================================== 桌宠同步状态接口


class TestOwnerOnlyMaintenance:
    def test_historical_world_is_not_processed(self, context):
        context.contacts.create_world(world_id="historical", name="旧资料")
        assert context.memory.all_world_stacks() == [context.memory]
        assert context.contacts.get_world("historical") is not None


class TestConfigHotReload:
    """界面保存后，行为必须真的跟着变——不是只改一个 Settings 字段。

    表情包与识图这两组曾经在 `build()` 时被拷进组件，保存后组件还拿着旧值：
    界面显示「已关闭」，回复照样夹表情包、照样请求付费的视觉模型。
    """

    def _add_sticker(self, context: AppContext) -> None:
        directory = context.settings.stickers_dir
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "calm.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        context.stickers.reload()

    def test_sticker_switch_takes_effect_immediately(
        self, client: TestClient, context: AppContext
    ) -> None:
        self._add_sticker(context)
        assert context.stickers.pick("calm", roll=0.0) is not None

        body = client.put("/api/config", json={"values": {"sticker_enabled": False}}).json()
        assert body["ok"] is True
        assert context.stickers.live_enabled is False
        assert context.stickers.pick("calm", roll=0.0) is None
        # 状态接口也要跟着说真话
        assert context.stickers.snapshot()["enabled"] is False

    def test_sticker_probability_takes_effect_immediately(
        self, client: TestClient, context: AppContext
    ) -> None:
        self._add_sticker(context)

        client.put("/api/config", json={"values": {"sticker_probability": 0.0}})
        assert context.stickers.pick("calm", roll=0.0) is None

        client.put("/api/config", json={"values": {"sticker_probability": 1.0}})
        assert context.stickers.pick("calm", roll=0.5) is not None

    def test_vision_switch_takes_effect_immediately(
        self, client: TestClient, context: AppContext
    ) -> None:
        assert context.vision.live_enabled is True

        client.put("/api/config", json={"values": {"vision_enabled": False}})

        assert context.vision.live_enabled is False
        assert context.vision.snapshot()["enabled"] is False

    def test_sleep_window_takes_effect_immediately(
        self, client: TestClient, context: AppContext
    ) -> None:
        """作息改了要立刻按新时段判断——否则凌晨还在「醒着」。"""
        client.put("/api/config", json={"values": {"sleep_start": "01:00", "sleep_end": "03:00"}})

        at_two = context.clock.now().replace(hour=2, minute=0, second=0, microsecond=0)
        at_noon = context.clock.now().replace(hour=12, minute=0, second=0, microsecond=0)
        assert context.clock.in_sleep_window(at_two) is True
        assert context.clock.in_sleep_window(at_noon) is False

    def test_daily_send_limit_takes_effect_immediately(
        self, client: TestClient, context: AppContext
    ) -> None:
        """每日发送上限是防风控的硬闸门，改小了必须马上生效。"""
        client.put("/api/config", json={"values": {"daily_send_limit": 10}})

        assert context.budget.live_limit == 10
        assert context.budget.stats()["limit"] == 10

    def test_scheduler_bound_fields_are_marked_restart(self) -> None:
        """调度周期改不动，就别在界面上谎称「立即生效」。"""
        assert CONFIG_FIELDS["backup_interval_minutes"].restart is False
        for key in (
            "maintenance_at",
            "mirror_at",
            "consolidate_min_messages",
            "consolidate_batch_size",
        ):
            assert CONFIG_FIELDS[key].restart is True, key





class TestProactiveRhythmSettings:
    def test_rhythm_is_adjustable_without_restart(self, client: TestClient, context: AppContext) -> None:
        """「硬性间隔」和「检定间隔」都要能在后台改，且不用重启。

        硬性间隔以前是代码常量；检定间隔存在调度器的 JobSpec 里，只在 build() 时读一次——
        不重排的话界面显示改了、实际还按旧周期跑。
        """
        body = client.put(
            "/api/config",
            json={"values": {"proactive_idle_minutes": 12, "proactive_tick_minutes": 5}},
        ).json()

        assert body["ok"] is True
        assert "proactive_tick_minutes" not in body["restartRequired"]
        assert context.settings.proactive_idle_minutes == 12
        assert context.settings.proactive_tick_minutes == 5

        schedule = {item["name"]: item["schedule"] for item in context.memory.scheduler.status()}
        # 新链保持每分钟本地检查，旧检定间隔仅保留兼容值，不改变新链。
        assert "proactive" not in schedule
        assert "60" in schedule["companion_life"]

    def test_obsolete_probability_controls_are_hidden_in_new_mode(self, client: TestClient) -> None:
        payload = client.get("/api/config").json()
        keys = {field["key"] for section in payload["sections"] for field in section["fields"]}
        assert "proactive_idle_minutes" not in keys
        assert "proactive_tick_minutes" not in keys
        assert "proactive_cooldown_min" not in keys
        assert "proactive_daily_max" in keys


class TestConfigSlotTestIsNotSave:
    def test_test_endpoint_marks_values_unsaved(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """「测试连通性」用的只是表单值，响应里必须说明没保存。

        早先界面只说「vision 连通」，用户以为配好了，其实表单没提交——
        发图片永远只得到占位符。
        """
        from app.llm.client import ChatResult

        class FakeClient:
            def __init__(self, **_kwargs: object) -> None:
                pass

            async def chat(self, *_args: object, **_kwargs: object) -> ChatResult:
                return ChatResult(text="好", model="fake", latency_ms=5)

            async def close(self) -> None:
                return None

        monkeypatch.setattr("app.admin.config_api.LLMClient", FakeClient)

        body = client.post(
            "/api/config/test",
            json={
                "slot": "vision",
                "base_url": "https://example.com/v1",
                "api_key": "sk-test",
                "model": "fake-vl",
                "temperature": 0.2,
                "max_tokens": 32,
            },
        ).json()

        assert body["ok"] is True
        assert body["saved"] is False






class TestStartupSelfCheck:
    def test_writes_meta_and_reports_jobs(self, context: AppContext) -> None:
        result = context._startup_self_check()  # noqa: SLF001

        assert result.startswith("jobs=")
        assert context.memory.db.get_meta("last_startup_at")




class TestLifeDeleteRestore:
    def test_thread_delete_is_permanent_until_restore(self, client: TestClient) -> None:
        thread_id = client.get("/api/life/overview").json()["threads"][0]["id"]

        assert client.delete(f"/api/life/threads/{thread_id}").status_code == 200
        assert len(client.get("/api/life/threads").json()["items"]) == 5
        # 再打开一次页面：不能复活
        assert len(client.get("/api/life/threads").json()["items"]) == 5

        restored = client.post("/api/life/threads/restore").json()
        assert restored["created"] == 1
        assert len(client.get("/api/life/threads").json()["items"]) == 6

    def test_boundary_delete_is_permanent_until_restore(self, client: TestClient) -> None:
        items = client.get("/api/life/boundaries").json()["items"]
        assert len(items) == 6

        assert client.delete(f"/api/life/boundaries/{items[0]['id']}").status_code == 200
        assert len(client.get("/api/life/boundaries").json()["items"]) == 5
        assert len(client.get("/api/life/boundaries").json()["items"]) == 5

        restored = client.post("/api/life/boundaries/restore").json()
        assert restored["created"] == 1
        assert len(client.get("/api/life/boundaries").json()["items"]) == 6




class TestWeatherApi:
    def test_status_exposes_city(self, client: TestClient) -> None:
        body = client.get("/api/life/weather").json()

        assert body["enabled"] is True
        assert body["city"] == "北京"




class TestPlansApi:
    def test_plan_crud(self, client: TestClient) -> None:
        created = client.post(
            "/api/plans", json={"title": "画完设计稿", "steps": ["找参考", "上色"]}
        ).json()
        assert created["ok"] is True

        items = client.get("/api/plans").json()["items"]
        assert len(items) == 1 and items[0]["steps"] == ["找参考", "上色"]

        patched = client.patch(f"/api/plans/{created['id']}", json={"status": "done"})
        assert patched.status_code == 200
        assert client.get("/api/plans").json()["items"] == []

        assert client.delete(f"/api/plans/{created['id']}").status_code == 200

    def test_reminder_lifecycle(self, client: TestClient, context: AppContext) -> None:
        context.contacts.add(kind="private", peer_id=100, world_id="default")
        created = client.post(
            "/api/plans/reminders",
            json={"at": (context.clock.now() + timedelta(days=1)).isoformat(), "text": "交稿", "conversation_id": "private:100"},
        ).json()
        assert created["ok"] is True

        reminders = client.get("/api/plans").json()["reminders"]
        assert any(item["text"] == "交稿" for item in reminders)

        assert client.delete(f"/api/plans/reminders/{created['id']}").status_code == 200




class TestReminderJob:
    def test_reminder_job_is_registered(self, context: AppContext) -> None:
        assert "reminders" in context.memory.scheduler.names()




class TestMonitorApi:
    def test_summary_shape(self, client: TestClient) -> None:
        body = client.get("/api/system/monitor").json()

        assert body["targetHours"] == 24
        assert "activeHours" in body
        assert "features" in body




class TestPipelineWiring:
    def test_all_media_components_are_attached(self, context: AppContext) -> None:
        """曾经漏传 tts/asr/videos：配置全对，语音/视频/听觉却全部静默失效。"""
        pipeline = context.pipeline
        assert pipeline.tts is context.tts
        assert pipeline.asr is context.asr
        assert pipeline.videos is context.videos
        assert pipeline.media is context.media
        assert pipeline.screen is context.screen
        assert pipeline.audio_tags is context.audio_tags




class TestScheduledProactive:
    def test_schedule_parser(self, context: AppContext) -> None:
        times = context._parse_schedule_times("09:30, 21:00，25:99, abc")
        assert times == {"09:30", "21:00"}

    def test_scheduled_job_registered(self, context: AppContext) -> None:
        assert "companion_life" in context.memory.scheduler.names()
        assert "scheduled_proactive" not in context.memory.scheduler.names()


class TestBenchmarkApi:
    def test_averages_and_items(self, client: TestClient, context: AppContext) -> None:
        db = context.memory.db
        for index in range(3):
            db.execute(
                "INSERT INTO benchmark_logs(world_id, conversation_id, created_at, recall_ms,"
                " packets_injected, read_width, prompt_tokens, completion_tokens, total_ms)"
                " VALUES('default','private:1',?,?,4,1,12000,150,9000)",
                (f"2026-10-20T12:00:0{index}", 100 + index),
            )

        body = client.get("/api/memory/benchmark").json()

        assert body["total"] == 3
        assert body["averages"]["recallMs"] == 101.0
        assert body["items"][0]["packets_injected"] == 4


class TestLifeApi:
    def test_overview_shape(self, client: TestClient, context: AppContext) -> None:
        from app.life.boundaries import ensure_defaults as ensure_boundaries

        ensure_boundaries(context.memory.db)
        body = client.get("/api/life/overview").json()

        assert body["slot"]["activity"]
        assert len(body["threads"]) == 6
        assert len(body["boundaries"]) == 6

    def test_thread_advance_and_pause(self, client: TestClient) -> None:
        overview = client.get("/api/life/overview").json()
        thread_id = overview["threads"][0]["id"]

        advanced = client.post(f"/api/life/threads/{thread_id}/advance").json()
        assert advanced["ok"] is True
        assert advanced["event"]["note"]

        paused = client.post(
            f"/api/life/threads/{thread_id}/pause", json={"paused": True}
        ).json()
        assert paused["paused"] is True

    def test_anchor_can_be_added(self, client: TestClient) -> None:
        thread_id = client.get("/api/life/overview").json()["threads"][0]["id"]
        body = client.post(
            f"/api/life/threads/{thread_id}/anchors",
            json={"name": "小绿", "kind": "plant", "named_by": "user"},
        ).json()

        assert body["ok"] is True
        assert body["anchors"][0]["name"] == "小绿"

    def test_boundary_crud(self, client: TestClient) -> None:
        created = client.post(
            "/api/life/boundaries",
            json={"tier": "soft", "topic": "摸鱼", "resistance": 2},
        ).json()
        assert created["ok"] is True

        patched = client.patch(
            f"/api/life/boundaries/{created['id']}", json={"resistance": 4}
        )
        assert patched.status_code == 200

        items = client.get("/api/life/boundaries").json()["items"]
        assert any(item["resistance"] == 4 and item["topic"] == "摸鱼" for item in items)

        assert client.delete(f"/api/life/boundaries/{created['id']}").status_code == 200


class TestPacketsApi:
    def test_list_detail_pin_and_archive(
        self, client: TestClient, context: AppContext, tmp_path
    ) -> None:
        from app.memory.archive import write_raw_archive
        from app.memory.store import StoredMessage

        ref = write_raw_archive(
            context.settings.data_dir,
            context.memory.world_id,
            [StoredMessage(id=1, role="user", content="黄瓜开花了", name="小林",
                           iso="2026-10-20T20:00:00", epoch=1.0)],
        )
        episode_id = context.memory.store.add_episode(
            day="2026-10-20",
            time_of_day="晚上",
            title="黄瓜开花",
            summary="他说想看看",
            thoughts="有点想给他看",
            tags=["黄瓜"],
            raw_archive_ref=ref,
        )

        listing = client.get("/api/memory/packets").json()
        assert listing["total"] >= 1
        assert any(item["id"] == episode_id for item in listing["items"])

        detail = client.get(f"/api/memory/packets/{episode_id}").json()
        assert detail["thoughts"] == "有点想给他看"
        assert "neighbours" in detail

        archive = client.get(f"/api/memory/packets/{episode_id}/archive").json()
        assert archive["items"][0]["content"] == "黄瓜开花了"

        pinned = client.post(f"/api/memory/packets/{episode_id}/pin", json={"pinned": True}).json()
        assert pinned["pinned"] is True

        edited = client.patch(
            f"/api/memory/packets/{episode_id}",
            json={"title": "改过的标题", "thoughts": "改过的想法", "tags": ["黄瓜", "手动"]},
        ).json()
        assert edited["ok"] is True
        detail = client.get(f"/api/memory/packets/{episode_id}").json()
        assert detail["title"] == "改过的标题"
        assert detail["thoughts"] == "改过的想法"
        assert "手动" in detail["tags"]


class TestPortraitApi:
    def test_state_returns_portrait_snapshot(self, client) -> None:
        payload = client.get("/api/memory/state").json()
        portrait = payload["portrait"]
        assert 1 <= len(portrait["summary"]) <= 200
        assert "updatedAt" in portrait


class TestMonitorHealth:
    def test_health_returns_actual_runtime_checks(self, client) -> None:
        payload = client.get("/api/system/monitor/health").json()

        assert payload["checks"]
        assert "summary" in payload
        assert "findings" in payload
        keys = {item["key"] for item in payload["checks"]}
        assert {"onebot", "scheduler", "database", "llm.chat", "voice.tts"}.issubset(keys)
        assert any(item["status"] in {"ok", "warn", "fail", "off", "unknown"} for item in payload["checks"])


class TestMemoryGcApi:
    def test_gc_status_and_confirmation_endpoint(self, client) -> None:
        status = client.get("/api/memory/gc").json()
        assert {"active", "limit", "overLimit", "pending"}.issubset(status)

        confirmed = client.post("/api/memory/gc/confirm").json()
        assert "ok" in confirmed
        assert "active" in confirmed


class TestNounsApi:
    def test_list_add_edit_delete(self, client) -> None:
        response = client.get("/api/memory/nouns")
        assert response.status_code == 200, response.text
        listing = response.json()
        assert "春日影" in {item["term"] for item in listing["items"]}

        created = client.post(
            "/api/memory/nouns",
            json={"term": "测试专名", "category": "书名", "aliases": ["测试别名"]},
        ).json()
        assert created["ok"] is True
        noun_id = created["id"]

        patched = client.patch(
            f"/api/memory/nouns/{noun_id}", json={"category": "小说", "pinned": True}
        ).json()
        assert patched["ok"] is True
        items = client.get("/api/memory/nouns").json()["items"]
        item = next(entry for entry in items if entry["id"] == noun_id)
        assert item["category"] == "小说"
        assert item["pinned"] is True

        deleted = client.delete(f"/api/memory/nouns/{noun_id}").json()
        assert deleted["ok"] is True


class TestLifeTemplatesApi:
    def test_list_and_day_plan(self, client) -> None:
        listing = client.get("/api/life/templates").json()
        assert len(listing["items"]) >= 9
        plan = client.get("/api/life/day-plan").json()
        assert plan["date"]
        assert "plan" in plan

    def test_draft_publish_and_delete(self, client) -> None:
        listing = client.get("/api/life/templates").json()
        item = listing["items"][0]
        payload = dict(item["published"])
        payload["name"] = "测试改名"
        response = client.put(
            f"/api/life/templates/{item['id']}/draft", json={"payload": payload}
        )
        assert response.status_code == 200, response.text
        assert client.post(f"/api/life/templates/{item['id']}/publish").status_code == 200


class TestAuditRepairApi:
    def test_plans_and_reminders_require_owner(self, client, context):
        context.contacts.add(kind="private", peer_id=101, share_default_world=True)
        assert client.get("/api/plans?world=other").status_code == 400
        item = {"at": (context.clock.now() + timedelta(days=1)).isoformat(), "text": "交稿"}
        assert client.post("/api/plans/reminders", json={**item, "conversation_id": "private:999"}).status_code == 400
        assert client.post("/api/plans/reminders", json=item).status_code == 200

    def test_intervals_change_without_restart(self, client, context):
        response = client.put("/api/config", json={"values": {"life_tick_minutes": 12, "backup_interval_minutes": 60}})
        assert response.status_code == 200
        jobs = {job["name"]: job["schedule"] for job in context.memory.scheduler.status()}
        assert jobs["life_advance"] == "每 720 秒"
        assert jobs["backup"] == "每 3600 秒"

    def test_merge_is_rejected_while_gateway_has_pending_input(self, client, context):
        context.contacts.create_world(world_id="alice", name="Alice")
        context.gateway._pending["private:1"] = object()
        result = client.post("/api/access/worlds/merge", json={"source": "alice", "target": "default"})
        assert result.status_code == 404
        assert context.contacts.get_world("alice") is not None
        context.gateway._pending.clear()


def test_console_journal_and_feature_controls(client, context, monkeypatch):
    db = context.memory.db
    data = json.dumps({"title": "试听样例", "kind": "音频", "scope": "试听", "notes": [], "calls": []}, ensure_ascii=False)
    for world in [context.memory.world_id, "other"]:
        db.execute("INSERT INTO shared_media_notes VALUES(?,?,?,?,?,?)", (world, "private", 17, 0, "", data))
    response = client.get("/api/journal/records", params={"kind":"media", "q":"样例"})
    assert [item["record"]["title"] for item in response.json()["items"]] == ["试听样例"]
    assert client.get("/api/journal/records", params={"kind":"media","offset":1}).json()["items"] == []
    for kind in ["readings","practice"]:
        assert client.get("/api/journal/records", params={"kind":kind}).status_code == 200
    assert client.get("/api/journal/records", params={"kind":"media","world":"other"}).status_code == 400
    assert client.post("/api/journal/trial", json={"url":"https://example.com/a"}).status_code == 422
    async def observe(share, transport, focus, *, retain_original):
        assert retain_original is False
        assert transport is None and focus == "前十秒"
        return {"title":"隔离测试"}
    monkeypatch.setattr(context.pipeline.shared_media, "observe", observe)
    assert client.post("/api/journal/trial", json={"url":"https://b23.tv/abc","focus":"前十秒"}).json()["title"] == "隔离测试"
    assert len(client.get("/api/journal/records", params={"kind":"media"}).json()["items"]) == 1
    result = client.put("/api/config", json={"values":{"omni_video_fps":7,"omni_reply_focus":"留意鼓声"}})
    assert not result.json()["rejected"]
    assert context.pipeline.settings.omni_video_fps == 7
    assert context.pipeline.shared_media.settings.omni_reply_focus == "留意鼓声"
    current = client.get("/api/config").json()["sections"]
    assert next(f["value"] for s in current for f in s["fields"] if f["key"]=="omni_reply_focus") == "留意鼓声"
    assert all(f["key"] != "sleep_reply_text" for s in current for f in s["fields"])


async def test_screenshot_notebook_keeps_source_out_of_user_history(client, context, monkeypatch):
    from unittest.mock import AsyncMock

    from app.llm.pipeline import Turn
    from app.qq.models import IncomingMessage

    p = context.pipeline
    p.settings.screenshot_study_enabled = True
    msg = IncomingMessage(123,1000000001,1,"private","请精读这张图",[],[],"用户",0)
    turn = Turn(msg.conversation_id,"")
    monkeypatch.setattr(p.screenshot_study, "compose", AsyncMock(return_value="独立保存的图面和网页依据"))
    turn.user_content = await p._compose_user_content(msg,turn=turn)
    assert turn.user_content == msg.text
    assert turn.model_input() == msg.text + "\n独立保存的图面和网页依据"
    db = context.memory.db
    for world in (context.memory.world_id, "other"):
        original = db.execute("INSERT INTO screenshot_originals(world,conversation,message_id,item,mime,sha256,data) VALUES(?,?,?,?,?,?,?)",
                              (world,msg.conversation_id,123,0,"image/png","sample",PNG_BYTES)).lastrowid
        last = db.execute("INSERT INTO screenshot_studies(original_id,request_id,at,title,content) VALUES(?,?,?,?,?)",
                          (original,124,"now","测试",json.dumps({"title":"测试"}))).lastrowid
    rows=client.get("/api/journal/records",params={"kind":"screenshots"}).json()["items"]
    assert len(rows)==1
    response=client.get(f"/api/journal/screenshots/{rows[0]['id']}/original")
    assert response.content==PNG_BYTES and response.headers["Cache-Control"]=="private, no-store"
    assert client.get(f"/api/journal/screenshots/{last}/original").status_code==404
