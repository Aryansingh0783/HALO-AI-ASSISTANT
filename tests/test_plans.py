from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from jarvis.actions.plans import (
    announce,
    briefing_spec,
    cancel_reminder_spec,
    change_todo_spec,
    get_plans_spec,
    set_reminder_spec,
)
from jarvis.store import Store
from tests.conftest import FakeBackend

# What FakeBackend.now() says, without its zone.
NOW = datetime(2026, 12, 23, 14, 5)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    store = Store(tmp_path / "jarvis.db")
    yield store
    store.close()


def test_a_reminder_is_kept_out_of_the_audit_log(
    run: Any, backend: FakeBackend, store: Store, audit_path: Path
) -> None:
    result = run(set_reminder_spec(backend, store), when="tomorrow at 7 pm", about="see the doctor")
    assert result.message == "Reminder set for 19:00 tomorrow."
    assert result.private == "See the doctor."
    (item,) = store.reminders()
    assert (item.kind, item.body, item.at) == (
        "reminder",
        "see the doctor",
        datetime(2026, 12, 24, 19),
    )
    assert "doctor" not in audit_path.read_text("ascii")


@pytest.mark.parametrize(
    "args",
    [
        {"when": "some day", "about": "call"},
        {"when": "in 10 minutes"},
        {"when": "in 10 minutes", "about": "password: hunter2-very-secret"},
        {"when": "in 10 minutes", "about": "a\x00b"},
    ],
)
def test_what_cannot_be_kept_is_refused(
    run: Any, backend: FakeBackend, store: Store, args: dict[str, str]
) -> None:
    assert not run(set_reminder_spec(backend, store), **args).ok
    assert store.reminders() == []


def test_cancelling_asks_which_one(run: Any, backend: FakeBackend, store: Store) -> None:
    make, cancel = set_reminder_spec(backend, store), cancel_reminder_spec(backend, store)
    run(make, kind="timer", when="5 minutes", about="tea")
    run(make, kind="timer", when="9 minutes", about="the pasta")
    run(make, kind="alarm", when="7 am")
    result = run(cancel, kind="timer")
    assert not result.ok and "2 timers" in result.message and "tea" in result.private.lower()
    assert run(cancel, kind="timer", which="pasta").private == "The pasta."
    assert (
        run(cancel, kind="alarm", which="7 am").message == "Cancelled the alarm for 07:00 tomorrow."
    )
    assert run(cancel, kind="timer").ok
    assert store.reminders() == []


def test_the_to_do_list(run: Any, backend: FakeBackend, store: Store) -> None:
    change = change_todo_spec(backend, store)
    for item in ("Buy milk", "buy MILK", "Call the bank"):
        assert run(change, action="add", item=item).ok
    assert len(store.todos()) == 2
    assert run(change, action="done", item="milk").private == "Buy milk."
    assert not run(change, action="done", item="milk").ok
    said = run(get_plans_spec(backend, store), what="todos")
    assert (said.message, said.private) == ("You have 1 to-do.", "Call the bank.")
    assert run(change, action="remove", item="call bank").ok
    assert [todo.body for todo in store.todos()] == ["Buy milk"]


def test_the_briefing(run: Any, backend: FakeBackend, store: Store, audit_path: Path) -> None:
    spec = briefing_spec(backend, store, "Sam", lambda: "Paris: 7 degrees.")
    assert "Nothing is planned" in run(spec).private
    run(set_reminder_spec(backend, store), when="at 5 pm", about="call Anna")
    run(change_todo_spec(backend, store), action="add", item="Buy milk")
    result = run(spec)
    assert result.message == "Good afternoon, Sam."
    assert result.private == (
        "It is 14:05 on Wednesday 23 December. Paris: 7 degrees. "
        "Today: Call Anna, 17:00 today. To do: Buy milk."
    )
    assert "milk" not in audit_path.read_text("ascii")


def test_what_goes_off_is_told_once_and_repeats_move_on(store: Store) -> None:
    now = NOW.timestamp()
    store.add_reminder("timer", "tea", now - 1, "", now - 60)
    store.add_reminder("alarm", "", now - 86400 * 3, "daily", now - 86400 * 4)
    store.add_reminder("reminder", "later", now + 60, "", now)
    alarm, tea = store.take_due(now)
    assert announce(tea, NOW) == "Time's up. Tea."
    assert announce(alarm, NOW).startswith("You missed the alarm for ")
    assert store.take_due(now) == []
    assert [item.body for item in store.reminders()] == ["later", ""]
    assert store.reminders()[1].at == datetime(2026, 12, 24, 14, 5)


@pytest.mark.parametrize(
    ("which", "left"),
    [
        # 24 December is a Thursday.
        ("tomorrow", [28]),
        ("monday", [24]),
        ("7 am", [28]),
        ("7", [28]),
        ("7 pm", [24, 28]),
        ("friday", [24, 28]),
    ],
)
def test_the_day_and_the_half_of_the_day_count(
    run: Any, backend: FakeBackend, store: Store, which: str, left: list[int]
) -> None:
    make = set_reminder_spec(backend, store)
    run(make, kind="alarm", when="tomorrow at 7 am")
    run(make, kind="alarm", when="monday at 9 am")
    run(cancel_reminder_spec(backend, store), kind="alarm", which=which)
    assert [item.at.day for item in store.reminders()] == left


def test_a_timer_is_cancelled_by_its_length(run: Any, backend: FakeBackend, store: Store) -> None:
    make = set_reminder_spec(backend, store)
    run(make, kind="timer", when="5 minutes")
    run(make, kind="timer", when="10 minutes")
    assert run(cancel_reminder_spec(backend, store), kind="timer", which="5 minute").ok
    (left,) = store.reminders()
    assert left.at == datetime(2026, 12, 23, 14, 15)
