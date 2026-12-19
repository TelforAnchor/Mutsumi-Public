"""天气：解析、阈值、缓存、失败保留旧值、注入 prompt。"""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx

from app.life.weather import WeatherService, build_alerts
from app.memory.db import Database


def _settings(**overrides):
    base = {
        "weather_enabled": True,
        "weather_city": "北京",
        "weather_lat": 39.90,
        "weather_lon": 116.40,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def _payload(*, tmax=20.0, tmin=10.0, code=0, wind=10.0, precip=0.0, prev_tmax=22.0, temp=15.0):
    today = date.today()
    yesterday = today - timedelta(days=1)
    return {
        "code": 0,
        "data": {"location": {"id": "54511", "name": "北京"},
                 "lastUpdate": datetime.now().strftime("%Y/%m/%d %H:%M"),
                 "now": {"temperature": temp, "feelst": temp - 1, "windSpeed": wind / 3.6, "precipitation": precip},
                 "daily": [{"date": yesterday.isoformat(), "high": prev_tmax, "low": prev_tmax - 8,
                             "dayText": "晴", "nightText": "晴"},
                            {"date": today.isoformat(), "high": tmax, "low": tmin,
                             "dayText": "晴" if code == 0 else "说不准的天气", "nightText": "晴" if code == 0 else "说不准的天气"}]},
    }


def _service(tmp_path: Path, payload=None, *, fail=False):
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if fail:
            raise httpx.ConnectError("no network", request=request)
        return httpx.Response(200, json=payload or _payload())

    db = Database(tmp_path / "weather.db")
    service = WeatherService(
        db, _settings(), transport=httpx.MockTransport(handler)
    )
    return db, service, calls


class TestParse:
    def test_today_and_yesterday_are_separated(self, tmp_path: Path) -> None:
        db, service, _ = _service(tmp_path, _payload(tmax=18, prev_tmax=25))
        try:
            weather = asyncio.run(service.refresh())
            assert weather is not None
            assert weather.tmax == 18
            assert weather.prev_tmax is None  # 没有昨天观测时不拿未来预报冒充。
            assert weather.city == "北京"
            assert "北京" in weather.summary_line()
        finally:
            db.close()

    def test_unknown_code_falls_back(self, tmp_path: Path) -> None:
        db, service, _ = _service(tmp_path, _payload(code=42))
        try:
            weather = asyncio.run(service.refresh())
            assert weather is not None
            assert weather.text == "说不准的天气"
        finally:
            db.close()


class TestAlerts:
    def test_rain(self) -> None:
        assert any("雨" in alert for alert in build_alerts(
            code=61, tmax=20, tmin=10, wind=5, precipitation=0.5, prev_tmax=None
        ))

    def test_snow(self) -> None:
        assert any("雪" in alert for alert in build_alerts(
            code=71, tmax=0, tmin=-5, wind=5, precipitation=0.2, prev_tmax=None
        ))

    def test_wind(self) -> None:
        assert any("风大" in alert for alert in build_alerts(
            code=0, tmax=20, tmin=10, wind=40, precipitation=0, prev_tmax=None
        ))

    def test_hot_and_cold(self) -> None:
        hot = build_alerts(code=0, tmax=33, tmin=25, wind=5, precipitation=0, prev_tmax=None)
        cold = build_alerts(code=0, tmax=-5, tmin=-9, wind=5, precipitation=0, prev_tmax=None)
        assert any("热" in alert for alert in hot)
        assert any("冷" in alert for alert in cold)

    def test_drop_three_degrees(self) -> None:
        alerts = build_alerts(
            code=0, tmax=18, tmin=8, wind=5, precipitation=0, prev_tmax=21
        )
        assert any("降温" in alert for alert in alerts)

    def test_no_alert_for_mild_day(self) -> None:
        assert build_alerts(
            code=0, tmax=22, tmin=12, wind=5, precipitation=0, prev_tmax=22
        ) == []


class TestCache:
    def test_second_call_uses_cache(self, tmp_path: Path) -> None:
        db, service, calls = _service(tmp_path)
        try:
            asyncio.run(service.refresh())
            asyncio.run(service.refresh())
            assert calls["n"] == 1
        finally:
            db.close()

    def test_force_refreshes(self, tmp_path: Path) -> None:
        db, service, calls = _service(tmp_path)
        try:
            asyncio.run(service.refresh())
            asyncio.run(service.refresh(force=True))
            assert calls["n"] == 2
        finally:
            db.close()

    def test_failure_keeps_old_cache(self, tmp_path: Path) -> None:
        db, service, _ = _service(tmp_path)
        try:
            first = asyncio.run(service.refresh())
            service.transport = httpx.MockTransport(
                lambda request: (_ for _ in ()).throw(httpx.ConnectError("down", request=request))
            )
            second = asyncio.run(service.refresh(force=True))
            assert second is not None
            assert second.summary_line() == first.summary_line()
            assert service.status()["lastError"]
        finally:
            db.close()

    def test_disabled_returns_none(self, tmp_path: Path) -> None:
        db = Database(tmp_path / "off.db")
        service = WeatherService(db, _settings(weather_enabled=False))
        try:
            assert asyncio.run(service.refresh()) is None
        finally:
            db.close()


class TestPromptInjection:
    def test_dynamic_block_contains_weather(self, tmp_path: Path) -> None:
        from datetime import time as dt_time

        from app.core.clock import Clock
        from app.llm.pipeline import DialogPipeline
        from app.qq.models import IncomingMessage

        db, service, _ = _service(tmp_path)
        try:
            asyncio.run(service.refresh())
            pipeline = DialogPipeline.__new__(DialogPipeline)
            pipeline.clock = Clock("Asia/Shanghai", dt_time(0, 30), dt_time(7, 30))
            pipeline.weather = service

            class FakeHistory:
                def last_user_at(self, _cid):
                    return None

            message = IncomingMessage(
                message_id=1, user_id=100, self_id=200, message_type="private",
                text="在吗", segments=[], images=[], sender_name="小林", timestamp=0,
            )
            block = pipeline._dynamic_block(
                message, recalled="", history=FakeHistory(), recent=[]
            )
            assert "天气：北京" in block
        finally:
            db.close()
