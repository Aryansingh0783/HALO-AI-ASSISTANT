"""The weather from Open-Meteo, which needs no key and no account."""

import time
from collections.abc import Callable

import httpx2
from pydantic import BaseModel, ValidationError

from jarvis.actions.text import one_line
from jarvis.brain.interrupt import interruptible
from jarvis.brain.provider import LLMError
from jarvis.services.http import request_json

_SERVICE = "Open-Meteo"
_PLACES = "https://geocoding-api.open-meteo.com/v1/search"
_FORECAST = "https://api.open-meteo.com/v1/forecast"
_LIMIT_S = 6.0
_KEEP_S = 600.0
_MAX_REPLY = 200_000
_DAYS = 6
# The codes of the World Meteorological Organization.
_SKY = {
    0: "clear sky", 1: "mostly clear", 2: "partly cloudy", 3: "cloudy", 45: "fog",
    48: "freezing fog", 51: "light drizzle", 53: "drizzle", 55: "heavy drizzle",
    56: "freezing drizzle", 57: "freezing drizzle", 61: "light rain", 63: "rain", 65: "heavy rain",
    66: "freezing rain", 67: "freezing rain", 71: "light snow", 73: "snow", 75: "heavy snow",
    77: "snow grains", 80: "light showers", 81: "showers", 82: "heavy showers",
    85: "snow showers", 86: "heavy snow showers", 95: "thunderstorms",
    96: "thunderstorms with hail", 99: "thunderstorms with hail",
}  # fmt: skip


class Place(BaseModel):
    name: str
    latitude: float
    longitude: float
    country: str = ""
    country_code: str = ""
    admin1: str = ""


class Day(BaseModel):
    date: str
    sky: str
    low: float
    high: float
    rain: float | None


class Forecast(BaseModel):
    place: str
    sky: str
    temperature: float
    feels_like: float
    wind: float
    days: list[Day]


class _Places(BaseModel):
    results: list[Place] = []


class _Now(BaseModel):
    temperature_2m: float
    apparent_temperature: float
    weather_code: int
    wind_speed_10m: float


class _Daily(BaseModel):
    time: list[str]
    weather_code: list[int]
    temperature_2m_max: list[float]
    temperature_2m_min: list[float]
    precipitation_probability_max: list[float | None]


class _Weather(BaseModel):
    current: _Now
    daily: _Daily


class Weather:
    def __init__(self, transport: httpx2.BaseTransport | None = None) -> None:
        self._transport = transport
        self._known: dict[str, tuple[float, Forecast]] = {}

    def forecast(self, city: str, cancelled: Callable[[], bool] = lambda: False) -> Forecast:
        """Raises LLMError, with a message for the user, or RequestCancelled."""
        key = " ".join(city.casefold().split())
        known = self._known.get(key)
        if known and time.monotonic() - known[0] < _KEEP_S:
            return known[1]
        found = interruptible(lambda: self._load(city), cancelled)
        self._known[key] = time.monotonic(), found
        return found

    def _load(self, city: str) -> Forecast:
        with httpx2.Client(
            timeout=_LIMIT_S, follow_redirects=False, transport=self._transport
        ) as client:

            def get(url: str, params: dict[str, str | float]) -> object:
                address = str(httpx2.URL(url, params=params))
                return request_json(client, "GET", address, service=_SERVICE, max_reply=_MAX_REPLY)

            # Only the name can be searched for. The rest of "Paris, Texas" picks among the results.
            name, _, region = (part.strip() for part in city.partition(","))
            try:
                places = _Places.model_validate(get(_PLACES, {"name": name, "count": 20})).results
                place = next((p for p in places if _is_in(p, region)), None)
                if place is None:
                    raise LLMError(f"{_SERVICE} does not know a place called {one_line(city)}.")
                raw = _Weather.model_validate(
                    get(
                        _FORECAST,
                        {
                            "latitude": place.latitude,
                            "longitude": place.longitude,
                            "current": ",".join(_Now.model_fields),
                            "daily": ",".join(n for n in _Daily.model_fields if n != "time"),
                            "timezone": "auto",
                            "forecast_days": _DAYS,
                        },
                    )
                )
                daily = raw.daily
                days = [
                    Day(date=date[:10], sky=_sky(code), low=low, high=high, rain=rain)
                    for date, code, low, high, rain in zip(
                        daily.time,
                        daily.weather_code,
                        daily.temperature_2m_min,
                        daily.temperature_2m_max,
                        daily.precipitation_probability_max,
                        strict=True,
                    )
                ]
            except (ValidationError, ValueError) as exc:
                raise LLMError(f"{_SERVICE} sent an unreadable answer.") from exc
        if not days:
            raise LLMError(f"{_SERVICE} sent an unreadable answer.")
        now = raw.current
        return Forecast(
            place=one_line(place.name)[:80],
            sky=_sky(now.weather_code),
            temperature=now.temperature_2m,
            feels_like=now.apparent_temperature,
            wind=now.wind_speed_10m,
            days=days,
        )


def _is_in(place: Place, region: str) -> bool:
    names = {place.country, place.country_code, place.admin1}
    aliases = {"uk": "united kingdom", "usa": "united states"}
    wanted = region.casefold()
    return not wanted or aliases.get(wanted, wanted) in {name.casefold() for name in names}


def _sky(code: int) -> str:
    return _SKY.get(code, "mixed weather")
