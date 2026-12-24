"""Reminders, alarms, timers, the to-do list and the daily briefing. All of it stays on this PC."""

import re
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from typing import Any, Literal

from pydantic import Field, JsonValue, field_validator

from jarvis.actions.registry import ActionResult, ToolParams, ToolSpec
from jarvis.actions.system import NoParams
from jarvis.actions.text import is_plain_line
from jarvis.actions.when import is_meant, parse_length, parse_schedule, say_length, say_time
from jarvis.actions.windows import OSBackend
from jarvis.safety.audit import contains_secret
from jarvis.safety.policy import RiskTier
from jarvis.store import MAX_ITEM, Reminder, Store, Todo

Kind = Literal["reminder", "alarm", "timer", "briefing"]
_SPOKEN_ITEMS = 5
_LATE = timedelta(minutes=2)
_SECRET = "Not saved, as it seems to hold a password or key."  # noqa: S105
_REPEATS = {"daily": "every day", "weekdays": "every weekday", "weekends": "at weekends"}


def _line(value: str) -> str:
    text = " ".join(value.split())
    if not is_plain_line(text):
        raise ValueError("must be plain text")
    return text


def _sentence(text: str) -> str:
    text = text.strip().rstrip(".")
    return f"{text[:1].upper()}{text[1:]}." if text else ""


def _local(backend: OSBackend) -> datetime:
    return backend.now().replace(tzinfo=None)


def _say_due(item: Reminder, now: datetime) -> str:
    if item.repeat:
        every = _REPEATS.get(item.repeat) or f"every {item.at:%A}"
        return f"{item.at:%H:%M} {every}"
    if item.kind == "timer":
        return f"{say_length(item.at - now)} left"
    return say_time(item.at, now)


def _say_item(item: Reminder, now: datetime) -> str:
    what = f"{item.body}, " if item.body else ("" if item.kind != "briefing" else "Briefing, ")
    return _sentence(f"{what}{_say_due(item, now)}")


def _some(parts: Sequence[str]) -> str:
    more = len(parts) - _SPOKEN_ITEMS
    return " ".join([*parts[:_SPOKEN_ITEMS], *([f"And {more} more."] if more > 0 else [])])


def _count(count: int, name: str) -> str:
    return f"{count} {name}{'s' * (count != 1)}"


def _matches(body: str, wanted: str) -> bool:
    known = set(re.findall(r"\w+", body.casefold()))
    words = set(re.findall(r"\w+", wanted.casefold())) - {"the", "my", "a", "an", "to", "about"}
    return bool(words) and words <= known


def set_reminder_spec(backend: OSBackend, store: Store) -> ToolSpec[Any]:
    class SetReminderParams(ToolParams):
        kind: Kind = "reminder"
        when: str = Field(
            min_length=1,
            max_length=100,
            description='The time in their own words, such as "in 20 minutes", "tomorrow at 7 pm" '
            'or "every weekday at 8". Never work it out yourself.',
        )
        about: str = Field(default="", max_length=MAX_ITEM, description="What to remind them of.")

        _check = field_validator("when", "about")(_line)

    def run(params: SetReminderParams) -> ActionResult:
        now = _local(backend)
        length = parse_length(params.when)
        repeat = ""
        if length is not None and length < timedelta(days=1):
            # Counted in real seconds, also on the night when the clocks change.
            due = backend.now().timestamp() + length.total_seconds()
        else:
            early = params.kind in {"alarm", "briefing"}
            schedule = parse_schedule(params.when, now, morning=early)
            if schedule is None:
                return ActionResult(
                    ok=False,
                    message="I could not tell when that is, or it is in the past. Say it like "
                    '"in 20 minutes", "tomorrow at 7 pm" or "every weekday at 8".',
                )
            due, repeat = schedule[0].timestamp(), schedule[1]
        if contains_secret(params.about):
            return ActionResult(ok=False, message=_SECRET)
        if params.kind == "reminder" and not params.about:
            return ActionResult(ok=False, message="What should I remind you of?")
        try:
            item = store.add_reminder(
                params.kind, params.about, due, repeat, backend.now().timestamp()
            )
        except ValueError as exc:
            return ActionResult(ok=False, message=f"{exc}.")
        if params.kind == "timer" and length is not None:
            message = f"Timer set for {say_length(length)}."
        else:
            name = "Daily briefing" if params.kind == "briefing" else params.kind.capitalize()
            message = f"{name} set for {_say_due(item, now)}."
        return ActionResult(ok=True, message=message, private=_sentence(params.about))

    return ToolSpec(
        name="set_reminder",
        description=(
            "Set a reminder, alarm, timer or daily briefing that goes off by itself. Use it "
            "whenever the user wants to be told something later."
        ),
        params=SetReminderParams,
        tier=RiskTier.LOW,
        handler=run,
        unlogged=frozenset({"about", "when"}),
        hides_request=True,
    )


def cancel_reminder_spec(backend: OSBackend, store: Store) -> ToolSpec[Any]:
    class CancelReminderParams(ToolParams):
        kind: Literal["any", "reminder", "alarm", "timer", "briefing"] = "any"
        which: str = Field(
            default="",
            max_length=MAX_ITEM,
            description='Words from it, its time, or "all". Empty if there is only one.',
        )

        _check = field_validator("which")(_line)

    def run(params: CancelReminderParams) -> ActionResult:
        now = _local(backend)
        name = "reminder" if params.kind == "any" else params.kind
        items = [i for i in store.reminders() if params.kind in {"any", i.kind}]
        if not items:
            return ActionResult(ok=True, message=f"There is no {name} to cancel.")
        wanted = params.which.casefold().strip()
        found = items
        if wanted and wanted != "all":
            found = [i for i in items if _matches(i.body, wanted)]
            if not found and (length := parse_length(wanted)):
                # "The 5 minute timer"
                seconds = length.total_seconds()
                found = [
                    i for i in items if i.kind == "timer" and abs(i.due - i.made - seconds) < 1
                ]
            if not found:
                found = [i for i in items if is_meant(wanted, i.at, i.repeat, now)]
            if not found:
                return ActionResult(ok=False, message=f"I found no {name} like that.")
        if len(found) > 1 and wanted != "all":
            return ActionResult(
                ok=False,
                message=f"There are {_count(len(found), name)} like that. Which one, or all?",
                private=_some([_say_item(item, now) for item in found]),
            )
        for item in found:
            store.remove_reminder(item.id)
        if len(found) > 1:
            return ActionResult(ok=True, message=f"Cancelled {_count(len(found), name)}.")
        kind = found[0].kind
        what = kind if kind == "timer" else f"{kind} for {_say_due(found[0], now)}"
        return ActionResult(
            ok=True, message=f"Cancelled the {what}.", private=_sentence(found[0].body)
        )

    return ToolSpec(
        name="cancel_reminder",
        description="Cancel a reminder, alarm, timer or daily briefing.",
        params=CancelReminderParams,
        tier=RiskTier.LOW,
        handler=run,
        unlogged=frozenset({"which"}),
        hides_request=True,
    )


def change_todo_spec(backend: OSBackend, store: Store) -> ToolSpec[Any]:
    class ChangeTodoParams(ToolParams):
        action: Literal["add", "done", "remove"]
        item: str = Field(min_length=1, max_length=MAX_ITEM)

        @field_validator("item")
        @classmethod
        def _check(cls, value: str) -> str:
            if not (text := _line(value)):
                raise ValueError("must hold some text")
            return text

    def run(params: ChangeTodoParams) -> ActionResult:
        now = backend.now().timestamp()
        if params.action == "add":
            if contains_secret(params.item):
                return ActionResult(ok=False, message=_SECRET)
            try:
                store.add_todo(params.item, now)
            except ValueError as exc:
                return ActionResult(ok=False, message=f"{exc}.")
            return ActionResult(
                ok=True, message="Added to your to-do list.", private=_sentence(params.item)
            )
        items = [t for t in store.todos() if params.action == "remove" or t.done is None]
        same = [t for t in items if t.body.casefold() == params.item.casefold()]
        found = same[:1] or [t for t in items if _matches(t.body, params.item)]
        if len(found) != 1:
            what = "several items" if found else "nothing"
            return ActionResult(
                ok=False,
                message=f"I found {what} like that on your to-do list.",
                private=_some([_sentence(t.body) for t in found]),
            )
        if params.action == "done":
            store.tick_todo(found[0].id, now)
            message = "Ticked off."
        else:
            store.remove_todo(found[0].id)
            message = "Removed from your to-do list."
        return ActionResult(ok=True, message=message, private=_sentence(found[0].body))

    return ToolSpec(
        name="change_todo",
        description="Add something to the user's to-do list, tick it off, or remove it.",
        params=ChangeTodoParams,
        tier=RiskTier.LOW,
        handler=run,
        unlogged=frozenset({"item"}),
        hides_request=True,
    )


def _say_todos(todos: Sequence[Todo]) -> str:
    return _some([_sentence(todo.body) for todo in todos])


def get_plans_spec(backend: OSBackend, store: Store) -> ToolSpec[Any]:
    class GetPlansParams(ToolParams):
        what: Literal["all", "reminders", "alarms", "timers", "todos"] = "all"

    def run(params: GetPlansParams) -> ActionResult:
        now = _local(backend)
        counts: list[str] = []
        parts: list[str] = []
        data: list[JsonValue] = []
        if params.what != "todos":
            kind = params.what.removesuffix("s")
            # Someone who asks for reminders wants to hear of everything that will go off.
            is_wide = params.what in {"all", "reminders"}
            items = [i for i in store.reminders() if is_wide or i.kind == kind]
            counts.append(_count(len(items), "reminder" if is_wide else kind))
            parts.append(_some([_say_item(item, now) for item in items]))
            data += [{"kind": i.kind, "about": i.body, "due": _say_due(i, now)} for i in items[:50]]
        if params.what in {"all", "todos"}:
            todos = [t for t in store.todos() if t.done is None]
            counts.append(_count(len(todos), "to-do"))
            parts.append(_say_todos(todos))
            data += [{"kind": "to-do", "about": t.body} for t in todos[:50]]
        return ActionResult(
            ok=True,
            message=f"You have {' and '.join(counts)}.",
            private=" ".join(part for part in parts if part),
            data=data if len(data) > _SPOKEN_ITEMS else None,
        )

    return ToolSpec(
        name="get_plans",
        description="Look up the user's reminders, alarms, timers and to-do list.",
        params=GetPlansParams,
        tier=RiskTier.READ,
        handler=run,
        # Another program or a web page can have put its words there.
        outside_text=True,
    )


def briefing_spec(
    backend: OSBackend, store: Store, name: str, weather: Callable[[], str]
) -> ToolSpec[Any]:
    """`weather` returns a sentence, or "" without a city or connection."""

    def run(_: NoParams) -> ActionResult:
        now = _local(backend)
        part = "morning" if now.hour < 12 else "afternoon" if now.hour < 18 else "evening"
        today = [i for i in store.reminders() if i.at.date() == now.date() and i.kind != "briefing"]
        todos = [t for t in store.todos() if t.done is None]
        said = [f"It is {now:%H:%M} on {now:%A} {now.day} {now:%B}.", weather()]
        if today:
            said.append(f"Today: {_some([_say_item(item, now) for item in today])}")
        if todos:
            said.append(f"To do: {_say_todos(todos)}")
        if not today and not todos:
            said.append("Nothing is planned for today.")
        return ActionResult(
            ok=True,
            message=f"Good {part}{f', {name}' if name else ''}.",
            private=" ".join(text for text in said if text),
        )

    return ToolSpec(
        name="get_briefing",
        description="Say the time, the weather and what is planned for today.",
        params=NoParams,
        tier=RiskTier.READ,
        handler=run,
        outside_text=True,
        for_model=False,
    )


def announce(item: Reminder, now: datetime) -> str:
    """Say that it goes off now, or that it did while Jarvis was off."""
    if now - item.at > _LATE:
        return f"You missed the {item.kind} for {say_time(item.at, now)}. {_sentence(item.body)}"
    if item.kind == "timer":
        return f"Time's up. {_sentence(item.body)}"
    if item.kind == "alarm":
        return f"It is {now:%H:%M}. {_sentence(item.body)}"
    return f"Reminder: {item.body}."


class _ItemParams(ToolParams):
    id: int = Field(ge=1)


def remove_reminder_spec(store: Store) -> ToolSpec[Any]:
    """Like the next two, only for the Plans page."""

    def run(params: _ItemParams) -> ActionResult:
        done = store.remove_reminder(params.id)
        return ActionResult(ok=done, message="Removed." if done else "That is no longer there")

    return ToolSpec(
        name="remove_reminder",
        description="Remove one reminder, alarm or timer.",
        params=_ItemParams,
        tier=RiskTier.LOW,
        handler=run,
        for_model=False,
    )


def tick_todo_spec(store: Store, now: Callable[[], float]) -> ToolSpec[Any]:
    class TickParams(_ItemParams):
        done: bool

    def run(params: TickParams) -> ActionResult:
        done = store.tick_todo(params.id, now() if params.done else None)
        return ActionResult(ok=done, message="Changed." if done else "That is no longer there")

    return ToolSpec(
        name="tick_todo",
        description="Tick off one item of the to-do list, or bring it back.",
        params=TickParams,
        tier=RiskTier.LOW,
        handler=run,
        for_model=False,
    )


def remove_todo_spec(store: Store) -> ToolSpec[Any]:
    def run(params: _ItemParams) -> ActionResult:
        done = store.remove_todo(params.id)
        return ActionResult(ok=done, message="Removed." if done else "That is no longer there")

    return ToolSpec(
        name="remove_todo",
        description="Remove one item of the to-do list.",
        params=_ItemParams,
        tier=RiskTier.LOW,
        handler=run,
        for_model=False,
    )
