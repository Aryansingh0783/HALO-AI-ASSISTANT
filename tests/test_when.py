from datetime import datetime, timedelta

import pytest

from jarvis.actions.when import (
    next_repeat,
    parse_length,
    parse_schedule,
    say_length,
    split_request,
)

# A Wednesday.
NOW = datetime(2026, 12, 23, 14, 5)


@pytest.mark.parametrize(
    ("text", "minutes"),
    [
        ("10 minutes", 10),
        ("ten minutes", 10),
        ("half an hour", 30),
        ("an hour and a half", 90),
        ("1 hour 20 minutes", 80),
        ("25 minute", 25),
        ("tomorrow", None),
        ("pasta", None),
    ],
)
def test_lengths(text: str, minutes: float | None) -> None:
    assert parse_length(text) == (None if minutes is None else timedelta(minutes=minutes))


@pytest.mark.parametrize(
    ("text", "due", "repeat"),
    [
        ("in 20 minutes", datetime(2026, 12, 23, 14, 25), ""),
        ("tomorrow at 7 pm", datetime(2026, 12, 24, 19), ""),
        ("at 5 pm", datetime(2026, 12, 23, 17), ""),
        ("every weekday at 8 am", datetime(2026, 12, 24, 8), "weekdays"),
        ("every day at 9 pm", datetime(2026, 12, 23, 21), "daily"),
        ("every monday at 10:30 am", datetime(2026, 12, 28, 10, 30), "weekly"),
    ],
)
def test_schedules(text: str, due: datetime, repeat: str) -> None:
    assert parse_schedule(text, NOW, morning=False) == (due, repeat)


@pytest.mark.parametrize("text", ["", "soon", "at 25:00", "every blue moon", "7 apples"])
def test_what_is_no_time_is_not_guessed(text: str) -> None:
    assert parse_schedule(text, NOW, morning=False) is None


def test_an_alarm_at_seven_is_for_the_morning() -> None:
    alarm = parse_schedule("7", NOW, morning=True)
    reminder = parse_schedule("at 7", NOW, morning=False)
    assert alarm == (datetime(2026, 12, 24, 7), "")
    assert reminder == (datetime(2026, 12, 23, 19), "")


@pytest.mark.parametrize(
    ("words", "about", "when"),
    [
        ("to call mum at 7", "call mum", "at 7"),
        ("tomorrow at 9 to email anna", "email anna", "tomorrow at 9"),
        ("in ten minutes to check the oven", "check the oven", "in ten minutes"),
    ],
)
def test_a_request_is_split(words: str, about: str, when: str) -> None:
    assert split_request(words, NOW) == (about, when)


@pytest.mark.parametrize(
    "words",
    [
        "to take my pills in the morning and evening",
        "to take my pills at 8 and 20",
        "to take my pills in the morning and in the evening",
        "to call anna on monday and tuesday at 8",
    ],
)
def test_two_times_are_left_to_the_model(words: str) -> None:
    assert split_request(words, NOW) is None


def test_buying_two_things_is_not_two_times() -> None:
    assert split_request("to buy milk and eggs at 7", NOW) == ("buy milk and eggs", "at 7")


@pytest.mark.parametrize("hour", [5, 15, 20])
def test_a_repeat_does_not_depend_on_when_it_is_said(hour: int) -> None:
    now = NOW.replace(hour=hour, minute=30)
    for text, wanted in (("every day at 9", 9), ("every day at 3", 15), ("every monday at 9", 9)):
        found = parse_schedule(text, now)
        assert found is not None and found[0].hour == wanted


def test_three_in_the_afternoon_is_not_three_at_night() -> None:
    now = NOW.replace(hour=15, minute=30)
    assert parse_schedule("at 3", now) == (datetime(2026, 12, 24, 15), "")
    late = NOW.replace(hour=23)
    assert parse_schedule("at 1", late) == (datetime(2026, 12, 24, 1), "")


def test_a_day_that_is_over_is_not_moved() -> None:
    assert parse_schedule("on the 23rd at 9 am", NOW) is None


def test_a_request_without_a_time_is_left_to_the_model() -> None:
    assert split_request("to call mum", NOW) is None


@pytest.mark.parametrize(
    ("repeat", "now", "due"),
    [
        ("", NOW, None),
        ("daily", datetime(2026, 12, 23, 8), datetime(2026, 12, 24, 8)),
        ("weekdays", datetime(2026, 12, 25, 9), datetime(2026, 12, 28, 8)),
        ("weekends", NOW, datetime(2026, 12, 26, 8)),
        # Two weeks with the PC off are not made up for.
        ("weekly", datetime(2027, 1, 8, 9), datetime(2027, 1, 13, 8)),
    ],
)
def test_repeats_move_on_past_now(repeat: str, now: datetime, due: datetime | None) -> None:
    assert next_repeat(datetime(2026, 12, 23, 8), repeat, now) == due


def test_lengths_are_said_in_words() -> None:
    assert say_length(timedelta(minutes=90)) == "1 hour and 30 minutes"
