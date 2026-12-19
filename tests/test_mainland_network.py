"""国内来源、跳转边界、有效天气与失败保留。"""
from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
import pytest

from app.companion.reading import Article, _page, public_query
from app.life.weather import WeatherService, _from_payload

NOW = datetime(2026, 11, 7, 18, tzinfo=ZoneInfo("Asia/Shanghai"))


def payload():
    return {"code": 0, "data": {"location": {"id": "54511", "name": "北京"},
        "lastUpdate": "2026/11/07 17:55", "now": {"temperature": 0, "feelst": -1, "windSpeed": 12, "precipitation": 0.5},
        "daily": [{"date": "2026/11/07", "high": 5, "low": -2, "dayText": "多云", "nightText": "小雨"}]}}


def test_public_query_excludes_private_context():
    assert public_query("小林的私人日记提到古典吉他，想看看冬季保养") == "古典吉他 保养 冬季"
    with pytest.raises(ValueError):
        public_query("黄瓜ReVit算法")


async def test_reading_does_not_follow_redirect_to_foreign_source():
    calls = []

    def handler(request):
        calls.append(request.url.host)
        return httpx.Response(302, headers={"location": "https://zh.wikipedia.org/wiki/Guitar"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ValueError, match="国内"):
            await _page(client, "https://baike.so.com/doc/test.html")
    assert calls == ["baike.so.com"]


def test_captcha_is_not_saved_as_reading():
    parser = Article()
    parser.feed('<title>安全验证</title><article>' + '请完成验证。' * 40 + '</article>')
    with pytest.raises(ValueError, match="验证"):
        parser.result()


def test_cma_retains_zero_temperature_and_converts_wind_units():
    result = _from_payload("北京", payload(), now=NOW)
    assert result.temp == 0 and result.feels == -1
    assert result.tmin == -2 and result.wind == pytest.approx(43.2)
    assert result.source == "中国气象局" and result.station_id == "54511"
    assert "风大" in result.alerts and any("雨" in alert for alert in result.alerts)


def test_cma_does_not_accept_old_or_incomplete_data():
    with pytest.raises(ValueError, match="过期"):
        _from_payload("北京", payload(), now=NOW + timedelta(hours=4))
    broken = payload()
    broken["data"]["daily"] = []
    with pytest.raises(ValueError, match="当天"):
        _from_payload("北京", broken, now=NOW)


async def test_weather_switch_failure_keeps_old_records(db):
    settings = SimpleNamespace(weather_enabled=True, weather_city="北京", weather_station_id="")
    clock = SimpleNamespace(now=lambda: NOW)
    calls = []

    def handler(request):
        calls.append(request.url)
        assert request.url.host == "weather.cma.cn" and request.url.params["stationid"] == "54511"
        return httpx.Response(200, json=payload())

    service = WeatherService(db, settings, clock=clock, transport=httpx.MockTransport(handler))
    first = await service.refresh()
    assert first.source == "中国气象局"
    service.transport = httpx.MockTransport(lambda request: httpx.Response(200, text="<title>安全验证</title>"))
    second = await service.refresh(force=True)
    assert second == first and service.status()["lastError"]
    assert len(calls) == 1


async def test_city_lookup_does_not_choose_approximate_match(db):
    settings = SimpleNamespace(weather_enabled=True, weather_city="同名城市", weather_station_id="")
    service = WeatherService(db, settings)
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={
        "data": ["1|另一个城市|other|中国", "2|同名城市郊区|other|中国"]}))) as client:
        with pytest.raises(ValueError, match="歧义"):
            await service._station(client)


async def test_search_verification_uses_labelled_topic_fallback_and_backs_off(db, monkeypatch):
    from app.companion import reading

    original, calls = httpx.AsyncClient, []

    def handler(request):
        calls.append(request.url.host)
        if request.url.host == "www.so.com":
            return httpx.Response(302, headers={"location": "https://qcaptcha.so.com/"})
        return httpx.Response(200, text='<title>黄瓜</title><article>' + '这是真实网页的植物介绍。' * 20 + '</article>')

    monkeypatch.setattr(reading.httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(handler), **kw))
    stack = SimpleNamespace(db=db, world_id="default", settings=SimpleNamespace(resource_game_mode=False))
    first = await reading.read(stack, "黄瓜浇水", NOW)
    assert first["retrieval"] == "topic_fallback" and "基础条目" in first["understanding"]
    await reading.read(stack, "黄瓜播种", NOW + timedelta(minutes=1))
    assert calls.count("www.so.com") == 1
    assert "qcaptcha.so.com" not in calls
    assert db.scalar("SELECT COUNT(*) FROM companion_readings") == 2
