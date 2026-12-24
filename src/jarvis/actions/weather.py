"""The weather in the saved city, or in another one."""

from collections.abc import Callable
from datetime import date
from typing import Any, Literal

from pydantic import Field, field_validator

from jarvis.actions.registry import ActionResult, ToolParams, ToolSpec
from jarvis.actions.text import is_plain_line
from jarvis.brain.provider import LLMError
from jarvis.safety.policy import RiskTier
from jarvis.services.weather import Day, Forecast, Weather

When = Literal["today", "tomorrow", "week"]
_WORTH_SAYING = 3
_WINDY = 40


def _degrees(value: float) -> str:
    # Without the minus of "-0".
    return str(round(value) or 0)


def _rain(day: Day) -> str:
    return "" if day.rain is None else f", {round(day.rain)}% chance of rain"


def describe(found: Forecast, when: When) -> str:
    if when == "tomorrow" and len(found.days) > 1:
        day = found.days[1]
        return (
            f"{found.place} tomorrow: {day.sky}, {_degrees(day.low)} to {_degrees(day.high)} "
            f"degrees{_rain(day)}."
        )
    if when == "week":
        days = [
            f"{date.fromisoformat(day.date):%A} {day.sky}, {_degrees(day.high)}"
            for day in found.days
        ]
        return f"{found.place}: {'; '.join(days)} degrees."
    today = found.days[0]
    feels = (
        f", feels like {_degrees(found.feels_like)}"
        if abs(found.feels_like - found.temperature) >= _WORTH_SAYING
        else ""
    )
    wind = f", wind {round(found.wind)} km/h" if found.wind >= _WINDY else ""
    return (
        f"{found.place}: {_degrees(found.temperature)} degrees and {found.sky}{feels}{wind}. "
        f"Today {_degrees(today.low)} to {_degrees(today.high)}{_rain(today)}."
    )


def _report(weather: Weather, city: str, when: When, cancelled: Callable[[], bool]) -> ActionResult:
    try:
        return ActionResult(ok=True, message=describe(weather.forecast(city, cancelled), when))
    except LLMError as exc:
        return ActionResult(ok=False, message=str(exc))


def get_weather_spec(weather: Weather, city: str, cancelled: Callable[[], bool]) -> ToolSpec[Any]:
    """The place is fixed, so a request cannot carry anything out."""

    class GetWeatherParams(ToolParams):
        when: When = "today"

    return ToolSpec(
        name="get_weather",
        description="Get the weather where the user lives.",
        params=GetWeatherParams,
        tier=RiskTier.READ,
        handler=lambda params: _report(weather, city, params.when, cancelled),
    )


def get_weather_in_spec(weather: Weather, cancelled: Callable[[], bool]) -> ToolSpec[Any]:
    class GetWeatherInParams(ToolParams):
        city: str = Field(
            min_length=1, max_length=80, description='Such as "Paris" or "Paris, Texas".'
        )
        when: When = "today"

        @field_validator("city")
        @classmethod
        def _check_city(cls, value: str) -> str:
            if not is_plain_line(value) or not value.partition(",")[0].strip():
                raise ValueError("must be the name of a place")
            return value.strip()

    return ToolSpec(
        name="get_weather_in",
        description="Get the weather in another city that the user names.",
        params=GetWeatherInParams,
        # The name is sent out, so text that tricks the model could send something else.
        tier=RiskTier.SENSITIVE,
        handler=lambda params: _report(weather, params.city, params.when, cancelled),
        outside_text=True,
    )
