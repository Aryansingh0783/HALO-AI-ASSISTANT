from typing import Any

import httpx2
import pytest

from jarvis.actions.weather import get_weather_in_spec, get_weather_spec
from jarvis.brain.provider import LLMError
from jarvis.services.weather import Weather

PLACES = [
    {"name": "Paris", "latitude": 48.9, "longitude": 2.4, "country": "France"},
    {"name": "Paris", "latitude": 33.7, "longitude": -95.6, "admin1": "Texas"},
]
DAILY = {
    "time": ["2026-12-23", "2026-12-24"],
    "weather_code": [61, 0],
    "temperature_2m_max": [9.4, 11.0],
    "temperature_2m_min": [-0.3, 4.0],
    "precipitation_probability_max": [80, None],
}
NOW = {
    "temperature_2m": 7.2,
    "apparent_temperature": 2.9,
    "weather_code": 3,
    "wind_speed_10m": 12.0,
}


class Service:
    def __init__(self) -> None:
        self.asked: list[httpx2.URL] = []
        self.places: object = {"results": PLACES}
        self.forecast: object = {"current": NOW, "daily": DAILY}
        self.weather = Weather(httpx2.MockTransport(self.answer))

    def answer(self, request: httpx2.Request) -> httpx2.Response:
        self.asked.append(request.url)
        found = self.places if "geocoding" in request.url.host else self.forecast
        return httpx2.Response(200, json=found)


@pytest.fixture
def service() -> Service:
    return Service()


def test_the_weather_is_said_in_a_sentence(run: Any, service: Service) -> None:
    spec = get_weather_spec(service.weather, "Paris", lambda: False)
    assert run(spec).message == (
        "Paris: 7 degrees and cloudy, feels like 3. Today 0 to 9, 80% chance of rain."
    )
    assert run(spec, when="tomorrow").message == "Paris tomorrow: clear sky, 4 to 11 degrees."
    assert "Wednesday light rain, 9" in run(spec, when="week").message
    # One place and one forecast: the answer is kept for a while.
    assert len(service.asked) == 2


def test_the_region_picks_the_place(service: Service) -> None:
    service.weather.forecast("Paris, Texas")
    assert service.asked[0].params["name"] == "Paris"
    assert service.asked[1].params["latitude"] == "33.7"


def test_problems_are_said(run: Any, service: Service) -> None:
    service.places = {}
    spec = get_weather_in_spec(service.weather, lambda: False)
    result = run(spec, city="Nowhere")
    assert not result.ok and "Nowhere" in result.message
    service.places, service.forecast = {"results": PLACES}, {"daily": "soon"}
    with pytest.raises(LLMError, match="unreadable"):
        service.weather.forecast("Paris")


@pytest.mark.parametrize("city", ["", "  ", ", Texas", "a\nb", "x" * 81])
def test_only_the_name_of_a_place_is_sent(run: Any, service: Service, city: str) -> None:
    assert not run(get_weather_in_spec(service.weather, lambda: False), city=city).ok
    assert service.asked == []
