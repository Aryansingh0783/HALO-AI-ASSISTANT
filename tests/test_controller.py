import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from itertools import product

import pytest

from jarvis.audio.devices import AudioDeviceError
from jarvis.controller import (
    Asker,
    Conversation,
    IllegalTransition,
    JarvisController,
    JarvisState,
    ToolCall,
)
from jarvis.safety.audit import AuditError, AuditRecord, Event
from jarvis.safety.policy import RiskTier

S = JarvisState
ALLOWED = {
    (S.IDLE, S.LISTENING),
    (S.IDLE, S.THINKING),
    (S.IDLE, S.SPEAKING),
    (S.LISTENING, S.TRANSCRIBING),
    (S.TRANSCRIBING, S.THINKING),
    (S.THINKING, S.AWAITING_APPROVAL),
    (S.THINKING, S.ACTING),
    (S.THINKING, S.SPEAKING),
    (S.AWAITING_APPROVAL, S.THINKING),
    (S.AWAITING_APPROVAL, S.ACTING),
    (S.ACTING, S.THINKING),
    (S.ACTING, S.AWAITING_APPROVAL),
    (S.ACTING, S.SPEAKING),
}


class StubConversation:
    def __init__(self, failure: BaseException | None = None) -> None:
        self.failure = failure
        self.calls: list[str] = []
        self.closed = threading.Event()

    def press(self, at: float) -> None:
        self.calls.append("press")

    def release(self, at: float) -> None:
        self.calls.append("release")

    def submit(self, text: str, request: str = "", call: ToolCall | None = None) -> None:
        self.calls.append(text)

    def cancel(self) -> None:
        self.calls.append("cancel")

    def close(self) -> None:
        self.closed.set()

    def run(self, router: Asker) -> None:
        if self.failure:
            raise self.failure
        assert self.closed.wait(5)


class Rig:
    """Each session takes the next of `sessions`: a conversation, or an error on opening."""

    def __init__(self, *sessions: StubConversation | Exception) -> None:
        self.sessions = list(sessions)
        self.opened = 0
        self.closed = 0
        self.states: list[JarvisState] = []
        self.messages: list[str] = []
        self.actions: list[AuditRecord] = []
        self.controller = JarvisController(
            self._open,
            on_state=self.states.append,
            on_message=self.messages.append,
            on_action=self.actions.append,
        )

    @contextmanager
    def _open(self, _: JarvisController) -> Iterator[tuple[Conversation, Asker]]:
        self.opened += 1
        session = self.sessions.pop(0)
        if isinstance(session, Exception):
            raise session
        try:
            yield session, None  # type: ignore[misc]
        finally:
            self.closed += 1


@pytest.fixture
def start() -> Iterator[Callable[[Rig], JarvisController]]:
    started: list[JarvisController] = []

    def begin(rig: Rig) -> JarvisController:
        rig.controller.start()
        started.append(rig.controller)
        return rig.controller

    yield begin
    for controller in started:
        controller.shut_down()
        assert not controller._thread.is_alive()


def wait_for(condition: Callable[[], object]) -> None:
    deadline = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.005)


def record(event: Event) -> AuditRecord:
    return AuditRecord(
        call_id="1", event=event, tool="lock", transcript="", tier=RiskTier.SENSITIVE
    )


@pytest.mark.parametrize(("before", "after"), list(product(S, S)))
def test_only_listed_transitions_are_allowed(before: JarvisState, after: JarvisState) -> None:
    rig = Rig()
    rig.controller._state = before
    if before is after:
        rig.controller.enter(after)
        assert rig.states == []
    elif (before, after) in ALLOWED or after in {S.IDLE, S.ERROR}:
        rig.controller.enter(after)
        assert rig.states == [after] and rig.controller.state is after
    else:
        with pytest.raises(IllegalTransition):
            rig.controller.enter(after)
        assert rig.states == [] and rig.controller.state is before


def test_an_action_shows_from_its_intent_to_its_outcome() -> None:
    rig = Rig()
    rig.controller.enter(S.THINKING)
    rig.controller.record(record("denied"))
    assert rig.states == [S.THINKING]
    rig.controller.record(record("intent"))
    rig.controller.record(record("ok"))
    assert rig.states == [S.THINKING, S.ACTING, S.THINKING]
    assert [r.event for r in rig.actions] == ["denied", "ok"]


def test_calls_without_a_session_do_nothing() -> None:
    controller = Rig().controller
    controller.press(0)
    controller.release(0)
    controller.stop()
    assert controller.submit("hi") is False


def test_requests_are_taken_only_while_idle_or_speaking(
    start: Callable[[Rig], JarvisController],
) -> None:
    conversation = StubConversation()
    controller = start(Rig(conversation))
    wait_for(lambda: controller._conversation)
    taken = []
    for state in S:
        controller._state = state
        if controller.submit(state):
            taken.append(state)
        controller.stop()
    assert taken == [S.IDLE, S.SPEAKING]
    assert conversation.calls.count("cancel") == len(S)


def test_restart_closes_the_session_and_opens_the_next(
    start: Callable[[Rig], JarvisController],
) -> None:
    first, second = StubConversation(), StubConversation()
    rig = Rig(first, second)
    controller = start(rig)
    wait_for(lambda: controller._conversation is first)
    controller.restart()
    wait_for(lambda: controller._conversation is second)
    assert first.closed.is_set() and rig.closed == 1


def test_a_request_during_a_restart_is_not_swallowed(
    start: Callable[[Rig], JarvisController],
) -> None:
    class SlowToClose(StubConversation):
        def run(self, router: Asker) -> None:
            super().run(router)
            time.sleep(0.1)

    first = SlowToClose()
    controller = start(Rig(first, StubConversation()))
    wait_for(lambda: controller._conversation is first)
    controller.restart()
    assert controller.submit("hi") is False and first.calls == []


@pytest.mark.parametrize(
    ("first", "message"),
    [
        (StubConversation(AuditError("disk full")), "actions cannot be recorded. disk full"),
        (ValueError("No Anthropic API key."), "No Anthropic API key."),
    ],
)
def test_a_lasting_problem_waits_for_the_user(
    start: Callable[[Rig], JarvisController],
    first: StubConversation | Exception,
    message: str,
) -> None:
    rig = Rig(first, StubConversation())
    controller = start(rig)
    wait_for(lambda: rig.messages)
    time.sleep(0.05)
    assert rig.opened == 1 and rig.states[-1] == "error" and message in rig.messages[0]
    assert controller.submit("hi") is False
    controller.restart()
    wait_for(lambda: controller._conversation)
    assert rig.states[-1] == "idle"


@pytest.mark.parametrize(
    "failure",
    [AudioDeviceError("unplugged"), RuntimeError("secret detail"), ValueError("secret detail")],
)
def test_a_failure_while_running_reopens_at_once(
    start: Callable[[Rig], JarvisController], failure: Exception
) -> None:
    rig = Rig(StubConversation(failure), StubConversation())
    controller = start(rig)
    wait_for(lambda: controller._conversation is not None and rig.opened == 2)
    assert S.ERROR in rig.states and "secret" not in rig.messages[0]


@pytest.mark.parametrize("failure", [AudioDeviceError("none"), RuntimeError()])
def test_a_failure_to_open_is_not_retried_in_a_loop(
    start: Callable[[Rig], JarvisController], failure: Exception
) -> None:
    rig = Rig(failure, StubConversation())
    start(rig)
    wait_for(lambda: rig.messages)
    time.sleep(0.05)
    assert rig.opened == 1
