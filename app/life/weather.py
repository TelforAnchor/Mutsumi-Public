"""天气：查一次、缓存一小时，给对话和主动消息当话题。

使用中国气象局国内网站公开天气数据，不使用代理或海外回退。
网络失败时保留上一份缓存，绝不阻塞对话。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import httpx

from app.core.logging import get_logger
from app.core.network import PUBLIC_WEB_USER_AGENT
from app.life.time import local_time
from app.memory.db import Database

log = get_logger("life.weather")

META_KEY = "weather_cache"
CACHE_TTL = 3600
DEFAULT_CITY = "北京"
DEFAULT_LAT = 39.90
DEFAULT_LON = 116.40
API_URL = "https://weather.cma.cn/api/weather/view"
STATION_URL = "https://weather.cma.cn/api/autocomplete"

# WMO weather code → 中文
_CODES: dict[int, str] = {
    0: "晴",
    1: "晴间多云",
    2: "多云",
    3: "阴",
    45: "有雾",
    48: "雾凇",
    51: "毛毛雨",
    53: "小雨",
    55: "中雨",
    56: "冻雨",
    57: "冻雨",
    61: "小雨",
    63: "中雨",
    65: "大雨",
    66: "冻雨",
    67: "冻雨",
    71: "小雪",
    73: "中雪",
    75: "大雪",
    77: "米雪",
    80: "阵雨",
    81: "强阵雨",
    82: "暴雨",
    85: "阵雪",
    86: "强阵雪",
    95: "雷阵雨",
    96: "雷阵雨伴冰雹",
    99: "强雷暴",
}
_RAIN = {51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82, 95, 96, 99}
_SNOW = {71, 73, 75, 77, 85, 86}


def describe_code(code: int) -> str:
    return _CODES.get(int(code), "说不准的天气")


@dataclass
class Weather:
    city: str
    temp: float
    feels: float
    code: int
    text: str
    tmax: float
    tmin: float
    wind: float
    precipitation: float
    prev_tmax: float | None = None
    alerts: list[str] = field(default_factory=list)
    fetched_at: str = ""
    observed_at: str = ""
    forecast_date: str = ""
    source: str = ""
    source_url: str = ""
    station_id: str = ""

    def summary_line(self) -> str:
        parts = [f"{self.city} {self.tmin:.0f}~{self.tmax:.0f}℃，{self.text}"]
        if abs(self.temp - self.tmax) > 0.1 and abs(self.temp - self.tmin) > 0.1:
            parts.append(f"现在 {self.temp:.0f}℃")
        if self.alerts:
            parts.append("；".join(self.alerts))
        observed = self.observed_at or self.fetched_at
        if observed:
            try:
                if local_time() - local_time(datetime.fromisoformat(observed)) > timedelta(hours=3):
                    parts.insert(0, f"历史天气（{observed[:16]}），不可当作当前实况")
            except ValueError:
                pass
        return "；".join(parts)


def build_alerts(
    *,
    code: int,
    tmax: float,
    tmin: float,
    wind: float,
    precipitation: float,
    prev_tmax: float | None,
) -> list[str]:
    """按第二轮约定生成提醒：降温≥3℃、雨/雪/大风、>32℃、<-8℃。"""
    alerts: list[str] = []
    if code in _RAIN or precipitation > 0:
        alerts.append("有雨，记得带伞")
    if code in _SNOW:
        alerts.append("有雪，路面会滑")
    if wind >= 39:
        alerts.append("风大")
    if tmax > 32:
        alerts.append("今天很热，注意补水")
    if tmin < -8:
        alerts.append("很冷，注意保暖")
    if prev_tmax is not None and prev_tmax - tmax >= 3:
        alerts.append(f"比昨天降温 {prev_tmax - tmax:.0f}℃")
    return alerts


def _from_payload(city: str, payload: dict[str, Any], *, now: datetime | None = None,
                  previous: Weather | None = None) -> Weather:
    moment = local_time(now)
    data = payload.get("data")
    if payload.get("code") != 0 or not isinstance(data, dict):
        raise ValueError("气象来源没有返回有效数据")
    current = data.get("now") or {}
    today = next((item for item in data.get("daily", [])
                  if item.get("date", "").replace("/", "-") == moment.date().isoformat()), None)
    if today is None:
        raise ValueError("气象来源缺少当天预报")
    observed = local_time(datetime.strptime(data["lastUpdate"], "%Y/%m/%d %H:%M"))
    age = (moment - observed).total_seconds()
    if age > 3 * 3600 or age < -600:
        raise ValueError("气象数据已过期或时间异常")
    tmax, tmin = float(today["high"]), float(today["low"])
    temp = float(current["temperature"])
    feels = float(current.get("feelst", temp))
    if not all(-100 <= value <= 70 for value in (tmax, tmin, temp, feels)) or tmin > tmax:
        raise ValueError("气象温度数据无效")
    day, night = str(today.get("dayText") or ""), str(today.get("nightText") or "")
    description = f"白天{day}，夜间{night}" if day and night and day != night else day or night
    if not description:
        raise ValueError("气象来源缺少天气描述")
    code = next((value for word, value in (("雷", 95), ("暴雨", 82), ("大雨", 65), ("中雨", 63),
                     ("雨", 61), ("大雪", 75), ("中雪", 73), ("雪", 71), ("雾", 45),
                     ("多云", 2), ("阴", 3), ("晴", 0)) if word in description), -1)
    wind = float(current.get("windSpeed") or 0) * 3.6  # 气象站 m/s → 原有提醒阈值 km/h
    precipitation = float(current.get("precipitation") or 0)
    if not 0 <= wind <= 500 or not 0 <= precipitation <= 3000:
        raise ValueError("气象风雨数据无效")
    prev_tmax = None
    if previous:
        previous_day = previous.forecast_date or previous.fetched_at[:10]
        if previous_day == (moment.date() - timedelta(days=1)).isoformat():
            prev_tmax = previous.tmax
        elif previous_day == moment.date().isoformat():
            prev_tmax = previous.prev_tmax
    location = data.get("location") or {}
    weather = Weather(
        city=str(location.get("name") or city),
        temp=temp,
        feels=feels,
        code=code,
        text=description,
        tmax=tmax,
        tmin=tmin,
        wind=wind,
        precipitation=precipitation,
        prev_tmax=prev_tmax,
        fetched_at=moment.isoformat(timespec="seconds"),
        observed_at=observed.isoformat(timespec="seconds"),
        forecast_date=moment.date().isoformat(), source="中国气象局", source_url="https://weather.cma.cn/",
        station_id=str(location.get("id") or ""),
    )
    weather.alerts = build_alerts(
        code=code,
        tmax=tmax,
        tmin=tmin,
        wind=wind,
        precipitation=precipitation,
        prev_tmax=prev_tmax,
    )
    weather.alerts.extend(str(item["title"]) for item in data.get("alarm", [])
                          if isinstance(item, dict) and city.removesuffix("市") in str(item.get("title", "")))
    return weather


class WeatherService:
    def __init__(
        self,
        db: Database,
        settings: Any,
        *,
        clock: Any | None = None,
        transport: Any | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.clock = clock
        self.transport = transport
        self._last_error = ""

    # ------------------------------------------------------------------ 配置
    @property
    def enabled(self) -> bool:
        return bool(getattr(self.settings, "weather_enabled", True))

    @property
    def city(self) -> str:
        return str(getattr(self.settings, "weather_city", DEFAULT_CITY) or DEFAULT_CITY)

    @property
    def latitude(self) -> float:
        return float(getattr(self.settings, "weather_lat", DEFAULT_LAT) or DEFAULT_LAT)

    @property
    def longitude(self) -> float:
        return float(getattr(self.settings, "weather_lon", DEFAULT_LON) or DEFAULT_LON)

    # ------------------------------------------------------------------ 缓存
    def cached(self) -> Weather | None:
        raw = self.db.get_meta(META_KEY)
        if not raw:
            return None
        try:
            data = json.loads(raw)
            if not isinstance(data, dict):
                return None
            alerts = data.pop("alerts", [])
            weather = Weather(**data)
            weather.alerts = list(alerts)
            return weather
        except (TypeError, ValueError):
            return None

    def _store(self, weather: Weather) -> None:
        data = {
            "city": weather.city,
            "temp": weather.temp,
            "feels": weather.feels,
            "code": weather.code,
            "text": weather.text,
            "tmax": weather.tmax,
            "tmin": weather.tmin,
            "wind": weather.wind,
            "precipitation": weather.precipitation,
            "prev_tmax": weather.prev_tmax,
            "alerts": weather.alerts,
            "fetched_at": weather.fetched_at,
            "observed_at": weather.observed_at, "forecast_date": weather.forecast_date,
            "source": weather.source, "source_url": weather.source_url, "station_id": weather.station_id,
        }
        self.db.set_meta(META_KEY, json.dumps(data, ensure_ascii=False))

    def _fresh(self, weather: Weather | None) -> bool:
        if weather is None or weather.source != "中国气象局":
            return False
        station = str(getattr(self.settings, "weather_station_id", "") or "").strip()
        if ((station and weather.station_id != station) or
                (not station and weather.city.removesuffix("市") != self.city.removesuffix("市"))):
            return False
        try:
            stamp = datetime.fromisoformat(weather.fetched_at)
        except (TypeError, ValueError):
            return False
        return local_time(self.clock.now() if self.clock else None) - local_time(stamp) < timedelta(seconds=CACHE_TTL)

    async def _station(self, client: httpx.AsyncClient) -> str:
        explicit = str(getattr(self.settings, "weather_station_id", "") or "").strip()
        if explicit:
            if not explicit.isalnum() or len(explicit) > 12:
                raise ValueError("气象站编号格式无效")
            return explicit
        if self.city.removesuffix("市") == "北京":
            return "54511"
        cache_key = "weather_station:" + self.city
        cached = self.db.get_meta(cache_key)
        if cached:
            return cached
        response = await client.get(STATION_URL, params={"q": self.city.removesuffix("市")})
        response.raise_for_status()
        matches = []
        for item in response.json().get("data", []):
            parts = str(item).split("|")
            if len(parts) >= 4 and parts[1].removesuffix("市") == self.city.removesuffix("市"):
                matches.append(parts[0])
        if len(matches) != 1:
            raise ValueError("城市站点有歧义或未找到，请在网页填写气象站编号")
        self.db.set_meta(cache_key, matches[0])
        return matches[0]

    # ------------------------------------------------------------------ 拉取
    async def refresh(self, *, force: bool = False) -> Weather | None:
        if not self.enabled:
            return self.cached()
        current = self.cached()
        if not force and self._fresh(current):
            return current
        try:
            async with httpx.AsyncClient(trust_env=False, timeout=8.0, transport=self.transport,
                headers={"User-Agent": PUBLIC_WEB_USER_AGENT, "Referer": "https://weather.cma.cn/", "Accept": "application/json"}) as client:
                station = await self._station(client)
                response = await client.get(API_URL, params={"stationid": station})
                response.raise_for_status()
                weather = _from_payload(self.city, response.json(), now=self.clock.now() if self.clock else None,
                                        previous=current)
                if weather.station_id != station:
                    raise ValueError("气象返回站点与请求不一致")
        except Exception as exc:  # noqa: BLE001 - 天气失败不影响任何事
            self._last_error = f"{type(exc).__name__}: {exc}"
            log.info("天气拉取失败，保留旧缓存: %s", self._last_error)
            return current
        self._store(weather)
        self._last_error = ""
        return weather

    def status(self) -> dict[str, Any]:
        weather = self.cached()
        return {
            "enabled": self.enabled,
            "city": self.city,
            "weather": weather.summary_line() if weather else "",
            "lastError": self._last_error,
            "source": weather.source if weather else "中国气象局",
            "observedAt": weather.observed_at if weather else "",
            "stale": not self._fresh(weather),
        }
