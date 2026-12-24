"""What Jarvis is doing, and the one thread that does it."""

from collections.abc import Callable
from contextlib import AbstractContextManager
from enum import StrEnum
from threading import Event, Lock, Thread
from typing import Literal, Protocol

from pydantic import BaseModel

from jarvis.audio.devices import AudioDeviceError
from jarvis.safety.audit import AuditError, AuditRecord


class JarvisState(StrEnum):
    IDLE = "idle"
    LISTENING = "listening"
    TRANSCRIBING = "transcribing"
    THINKING = "thinking"
    AWAITING_APPROVAL = "awaiting approval"
    ACTING = "acting"
    SPEAKING = "speaking"
    ERROR = "error"


# Besides these, every state can end in IDLE (finished or stopped) or ERROR.
_NEXT: dict[JarvisState, set[JarvisState]] = {
    JarvisState.IDLE: {JarvisState.LISTENING, JarvisState.THINKING, JarvisState.SPEAKING},
    JarvisState.LISTENING: {JarvisState.TRANSCRIBING},
    JarvisState.TRANSCRIBING: {JarvisState.THINKING},
    JarvisState.THINKING: {
        JarvisState.AWAITING_APPROVAL,
        JarvisState.ACTING,
        JarvisState.SPEAKING,
    },
    JarvisState.AWAITING_APPROVAL: {JarvisState.THINKING, JarvisState.ACTING},
    # Normally THINKING, but the other two if the action's outcome could not be recorded.
    JarvisState.ACTING: {
        JarvisState.THINKING,
        JarvisState.AWAITING_APPROVAL,
        JarvisState.SPEAKING,
    },
    JarvisState.SPEAKING: set(),
    JarvisState.ERROR: set(),
}


class Line(BaseModel):
    """One event of a request. Every request ends with "end", whatever else happened."""

    request: str
    kind: Literal["request", "answer", "error", "notice", "end", "call_ended"]
    text: str = ""
    spoken: bool = False
    # What answered: the name of the model, or "" for an instant command.
    via: str = ""


# A tool and its arguments, for something that the user pressed instead of asking for it.
ToolCall = tuple[str, dict[str, object]]


class IllegalTransition(RuntimeError):
    """A state was entered that cannot follow the current one."""


class Asker(Protocol):
    def ask(self, text: str) -> str: ...

    def do(self, text: str, call: ToolCall) -> str: ...

    def is_complete(self, text: str) -> bool: ...


class Conversation(Protocol):
    """The part of the voice loop that the controller uses. Only `run` blocks."""

    def press(self, at: float) -> None: ...

    def release(self, at: float) -> None: ...

    def submit(self, text: str, request: str = "", call: ToolCall | None = None) -> None: ...

    def cancel(self) -> None: ...

    def close(self) -> None: ...

    def run(self, router: Asker) -> None: ...


Session = AbstractContextManager[tuple[Conversation, Asker]]


class JarvisController:
    """Runs one session at a time on a worker thread. The other methods may be called anywhere.

    The callbacks run on the worker thread.
    """

    def __init__(
        self,
        open_session: Callable[["JarvisController"], Session],
        *,
        on_state: Callable[[JarvisState], None],
        on_message: Callable[[str], None],
        on_action: Callable[[AuditRecord], None],
    ) -> None:
        self._open_session = open_session
        self._on_state = on_state
        self._on_message = on_message
        self._on_action = on_action
        self._state = JarvisState.IDLE
        self._conversation: Conversation | None = None
        self._opening = False
        self._lock = Lock()
        self._restart = Event()
        self._quit = Event()
        self._thread = Thread(target=self._work, name="jarvis", daemon=True)

    @property
    def state(self) -> JarvisState:
        return self._state

    @property
    def opening(self) -> bool:
        """Whether a session is about to open, so that a restart would only delay it."""
        return self._opening or self._restart.is_set()

    def start(self) -> None:
        self._thread.start()

    def restart(self) -> None:
        """Stop what is running, then open a new session with the current settings."""
        with self._lock:
            self._restart.set()
            if self._conversation is not None:
                self._conversation.close()
                # Closing takes a moment, and a request sent meanwhile would be lost.
                self._conversation = None

    def shut_down(self, timeout: float = 5) -> None:
        self._quit.set()
        self.restart()
        self._thread.join(timeout)

    def press(self, at: float) -> None:
        if conversation := self._conversation:
            conversation.press(at)

    def release(self, at: float) -> None:
        if conversation := self._conversation:
            conversation.release(at)

    def submit(self, text: str, request: str = "", call: ToolCall | None = None) -> bool:
        """Answer a typed request, cutting off speech. Returns False if Jarvis is busy."""
        with self._lock:
            ready = self._state in {JarvisState.IDLE, JarvisState.SPEAKING}
            if self._conversation is None or not ready:
                return False
            self._conversation.submit(text, request, call)
            return True

    def stop(self) -> None:
        """Emergency stop: cancel speech, the running action and the requests that wait."""
        if conversation := self._conversation:
            conversation.cancel()

    def enter(self, state: JarvisState) -> None:
        with self._lock:
            if state is self._state:
                return
            if state not in _NEXT[self._state] | {JarvisState.IDLE, JarvisState.ERROR}:
                raise IllegalTransition(f"{self._state} -> {state}")
            self._state = state
        self._on_state(state)

    def record(self, record: AuditRecord) -> None:
        """Follow the audit log, where an "intent" is written just before an action runs."""
        if record.event == "intent":
            self.enter(JarvisState.ACTING)
            return
        if self._state is JarvisState.ACTING:
            self.enter(JarvisState.THINKING)
        self._on_action(record)

    def _work(self) -> None:
        while not self._quit.is_set():
            self._opening = True
            self._restart.clear()
            # Checked again, because a quit just before the line above would be lost.
            if self._quit.is_set():
                return
            if not self._run_session():
                self._restart.wait()

    def _run_session(self) -> bool:
        """Return whether to open the next session without waiting for `restart`."""
        opened = False
        try:
            with self._open_session(self) as (conversation, asker):
                opened = True
                with self._lock:
                    if self._restart.is_set():
                        return True
                    self._conversation = conversation
                self._opening = False
                self.enter(JarvisState.IDLE)
                conversation.run(asker)
            return True
        except AuditError as exc:
            self._fail(f"Stopping, because actions cannot be recorded. {exc}")
            return False
        except AudioDeviceError as exc:
            self._fail(str(exc))
            return opened
        except Exception as exc:
            # While opening, a ValueError is about the settings and says what to do.
            setup_problem = isinstance(exc, ValueError) and not opened
            self._fail(
                str(exc) if setup_problem else f"Something went wrong ({type(exc).__name__})."
            )
            return opened
        finally:
            self._conversation = None

    def _fail(self, message: str) -> None:
        self._opening = False
        self.enter(JarvisState.ERROR)
        self._on_message(message)
