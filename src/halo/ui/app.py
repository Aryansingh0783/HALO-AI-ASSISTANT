"""Connects the windows to the controller. The web windows are in `halo.ui.web.desk`."""

import ctypes
import gc
import signal
import sqlite3
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack, contextmanager, suppress
from threading import Thread
from typing import Any, Protocol

from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot
from PySide6.QtWidgets import QApplication, QMessageBox

from halo import preferences
from halo.actions.media import set_speaking_speed_spec
from halo.actions.registry import ToolSpec
from halo.actions.screen import Target
from halo.audio.devices import AudioDeviceError
from halo.audio.hotkey import HotkeyMonitor
from halo.audio.interfaces import SpeechError
from halo.audio.loop import AnnouncedApproval, Announcement, VoiceLoop, is_stop_phrase
from halo.audio.session import open_loop
from halo.brain.fast_path import Assistant
from halo.brain.provider import LLMError
from halo.config import Settings
from halo.controller import Asker, HaloController, HaloState, Line, ToolCall
from halo.safety.approval import ApprovalProvider, CardApprovalProvider
from halo.safety.audit import AuditRecord
from halo.store import Store
from halo.ui.approval_card import ApprovalCard
from halo.ui.crash_log import log_crashes
from halo.ui.instance import Instance
from halo.ui.overlay import Overlay
from halo.ui.settings_dialog import SettingsDialog
from halo.ui.theme import state_icon
from halo.ui.tray import Tray

# What to do without, in this order, when a device or model is missing.
_FALLBACKS: tuple[dict[str, object], ...] = (
    {},
    {"microphone": False},
    {"voice": "off"},
    {"microphone": False, "voice": "off"},
)


class RouterFactory(Protocol):
    def __call__(
        self,
        *,
        settings: Settings,
        approver: ApprovalProvider,
        cancelled: Callable[[], bool],
        on_write: Callable[[AuditRecord], None],
        store: Store | None,
        on_target: Callable[[Target], None],
        extra: Sequence[ToolSpec[Any]],
        extra_secrets: Sequence[str],
    ) -> Assistant: ...


class _Bridge(QObject):
    """Carries calls from the worker thread to the thread that owns the windows."""

    state = Signal(str)
    message = Signal(str)
    action = Signal(object)
    ask = Signal(object)
    answered = Signal(object)
    line = Signal(object)
    target = Signal(object)
    ready = Signal()


class Relay:
    """Passes requests to an assistant that can be replaced while the audio keeps running."""

    def __init__(self, build: Callable[[], Assistant]) -> None:
        self._build = build
        self._assistant: Assistant | None = build()
        self._stale = False

    def refresh(self) -> None:
        """Use the newest settings from the next request on. May be called from any thread."""
        self._stale = True

    @property
    def asked_model(self) -> bool:
        """Whether the last answer came from the model."""
        return self._assistant is not None and self._assistant.asked_model

    def open_chat(self, turns: Sequence[tuple[str, str]]) -> None:
        if self._assistant is not None:
            self._assistant.open_chat(turns)

    def ask(self, text: str) -> str:
        return self._current().ask(text)

    def do(self, text: str, call: ToolCall) -> str:
        return self._current().do(text, call)

    def is_complete(self, text: str) -> bool:
        return self._assistant is not None and self._assistant.is_complete(text)

    def close(self) -> None:
        if self._assistant is not None:
            self._assistant.close()
            self._assistant = None

    def _current(self) -> Assistant:
        if self._assistant is None or self._stale:
            self._stale = False
            self.close()
            try:
                self._assistant = self._build()
            except ValueError as exc:
                raise LLMError(preferences.explain(exc)) from exc
        return self._assistant


def _voice_tools(loop: VoiceLoop) -> list[ToolSpec[Any]]:
    from halo.audio.kokoro import KokoroTTS
    from halo.audio.voicestudio import VoiceStudioTTS

    voice = loop.tts
    if not isinstance(voice, VoiceStudioTTS | KokoroTTS):
        return []

    def prepare() -> None:
        # Without the fixed phrases Halo still works.
        with suppress(SpeechError):
            loop.prepare_phrases()

    def change(speed: float) -> None:
        if "voice_speed" in preferences.fixed_by_environment():
            raise ValueError("fixed by the environment")
        preferences.save({"voice_speed": speed})
        voice.speed = speed
        Thread(target=prepare, name="phrases", daemon=True).start()

    return [set_speaking_speed_spec(lambda: voice.speed, change)]


class Engine(QObject):
    """Runs Halo behind any set of windows, which listen to `_bridge`."""

    has_console = False

    def __init__(
        self, build_router: RouterFactory, settings: Settings, store: Store | None = None
    ) -> None:
        super().__init__()
        self._build_router = build_router
        # The router removes the key from the environment, so it is kept for the next session.
        self._environment_key = settings.anthropic_api_key
        self._settings_dialog: SettingsDialog | None = None
        self._bridge = _Bridge()
        self.tray = Tray(console=self.has_console)
        self._store = store
        self._loop: VoiceLoop | None = None
        self._unsaid: list[Announcement] = []
        self._relay: Relay | None = None
        # Why the running session has no microphone although it is on in the settings.
        self._microphone_problem = ""
        self.controller = HaloController(
            self._open_session,
            on_state=self._bridge.state.emit,
            on_message=self._bridge.message.emit,
            on_action=self._bridge.action.emit,
        )

    @Slot()
    def show_settings(self) -> None:
        if self._settings_dialog is None:
            try:
                dialog = SettingsDialog(key_is_fixed=self._environment_key is not None)
            except ValueError as exc:
                self.notify(preferences.explain(exc))
                return
            dialog.saved.connect(self._settings_saved)
            dialog.destroyed.connect(self._forget_settings_dialog)
            self._settings_dialog = dialog
        self._settings_dialog.show()
        self._settings_dialog.activateWindow()

    def notify(self, message: str) -> None:
        """Show it at once. Only for the thread of the windows."""
        self._bridge.message.emit(message)

    def start(self, *, hidden: bool = False) -> None:
        self.tray.icon.show()
        self.controller.start()

    def come_forward(self) -> None:
        """Show the main window, because the user started Halo once more."""

    def close_windows(self) -> None:
        """Remove windows that would keep the application from quitting."""

    def shut_down(self) -> None:
        self.controller.shut_down()
        self.tray.icon.hide()

    @Slot()
    def _settings_saved(self) -> None:
        self.controller.restart()

    @Slot()
    def _forget_settings_dialog(self) -> None:
        self._settings_dialog = None

    # These run on the worker thread.

    def _show(self, text: str) -> None:
        """What is said and done, as plain lines."""
        self._bridge.message.emit(text)

    def _on_line(self, line: Line) -> None:
        self._bridge.line.emit(line)

    def _on_write(self, record: AuditRecord) -> None:
        self.controller.record(record)

    def _extra_tools(
        self, settings: Settings, cancelled: Callable[[], bool]
    ) -> tuple[Sequence[ToolSpec[Any]], Sequence[str]]:
        """Return more tools, and the keys that they use."""
        return (), ()

    def _opened(self, loop: VoiceLoop, assistant: Assistant) -> None:
        """Called whenever a new assistant is about to answer its first request."""

    def _read_settings(self) -> Settings:
        return self._with_key(Settings())

    def _with_key(self, settings: Settings) -> Settings:
        if settings.anthropic_api_key is None:
            settings = settings.model_copy(update={"anthropic_api_key": self._environment_key})
        return settings

    @contextmanager
    def _open_session(self, controller: HaloController) -> Iterator[tuple[VoiceLoop, Asker]]:
        """Runs on the worker thread."""
        import comtypes

        # The volume and window tools need it on their thread. Repeating it does no harm.
        comtypes.CoInitialize()  # type: ignore[no-untyped-call]
        settings = self._read_settings()
        self._show("Starting...")
        with ExitStack() as stack:
            loop = self._open_loop(settings, controller, stack)
            card = CardApprovalProvider(
                self._bridge.ask.emit, self._bridge.answered.emit, loop.cancelled
            )
            approver = AnnouncedApproval(loop, card)

            def build() -> Assistant:
                now = self._read_settings()
                extra, secrets = self._extra_tools(now, loop.cancelled)
                extra = [*extra, *_voice_tools(loop)]
                assistant = self._build_router(
                    settings=now,
                    approver=approver,
                    cancelled=loop.cancelled,
                    on_write=self._on_write,
                    store=self._store,
                    on_target=self._bridge.target.emit,
                    extra=extra,
                    extra_secrets=secrets,
                )
                self._opened(loop, assistant)
                return assistant

            relay = Relay(build)
            stack.callback(relay.close)
            stack.enter_context(
                HotkeyMonitor(
                    settings.ptt_key,
                    on_press=controller.press,
                    on_release=controller.release,
                    on_escape=controller.stop,
                )
            )
            loop.say_again(self._unsaid)
            self._unsaid = []
            self._loop, self._relay = loop, relay
            stack.callback(self._forget_session)
            self._show(
                f"Ready. Hold {settings.ptt_key} and speak, or type below. Esc stops everything."
            )
            self._bridge.ready.emit()
            yield loop, relay

    def _forget_session(self) -> None:
        if self._loop is not None:
            self._unsaid = self._loop.take_unsaid()
        self._loop = self._relay = None

    def _open_loop(
        self, settings: Settings, controller: HaloController, stack: "ExitStack[bool | None]"
    ) -> VoiceLoop:
        """Go on without the microphone or the voice if they are missing, and say so."""
        problems: list[str] = []
        for fallback in _FALLBACKS:
            try:
                loop = stack.enter_context(
                    open_loop(
                        settings.model_copy(update=fallback),
                        show=self._show,
                        on_state=controller.enter,
                        on_line=self._on_line,
                    )
                )
            except (SpeechError, AudioDeviceError) as exc:
                if str(exc) not in problems:
                    problems.append(str(exc))
                    self._bridge.message.emit(str(exc))
            else:
                lost = settings.microphone and fallback.get("microphone") is False
                self._microphone_problem = " ".join(problems) if lost else ""
                return loop
        raise SpeechError("Could not start.")


class HaloApp(Engine):
    """The plain windows, for a PC that cannot show the web ones."""

    def __init__(self, build_router: RouterFactory, settings: Settings) -> None:
        super().__init__(build_router, settings)
        self.overlay = Overlay()
        self.card = ApprovalCard()

        queued = Qt.ConnectionType.QueuedConnection
        self._bridge.state.connect(self.overlay.set_state, queued)
        self._bridge.state.connect(self.tray.set_state, queued)
        self._bridge.message.connect(self.overlay.add_message, queued)
        self._bridge.action.connect(self.overlay.add_action, queued)
        self._bridge.ask.connect(self.card.ask, queued)
        self._bridge.answered.connect(self.card.answered, queued)

        self.overlay.submitted.connect(self._submit)
        self.overlay.stop_requested.connect(self.controller.stop)
        self.overlay.settings_requested.connect(self.show_settings)
        self.tray.toggle_requested.connect(self._toggle_overlay)
        self.tray.stop_requested.connect(self.controller.stop)
        self.tray.settings_requested.connect(self.show_settings)

    def notify(self, message: str) -> None:
        self.overlay.add_message(message)

    def start(self, *, hidden: bool = False) -> None:
        self.overlay.setVisible(not hidden)
        super().start()

    def come_forward(self) -> None:
        self.overlay.show()
        self.overlay.activateWindow()

    @Slot(str)
    def _submit(self, text: str) -> None:
        if is_stop_phrase(text):
            self.controller.stop()
        elif not self.controller.submit(text):
            # The text stays, so that it can be sent later.
            if self.controller.state is HaloState.ERROR:
                self.overlay.add_message("Trying again. Send it once more when Halo is ready.")
                if not self.controller.opening:
                    self.controller.restart()
            else:
                self.overlay.add_message("Halo is busy. Wait, or press Stop first.")
            return
        self.overlay.request.clear()

    @Slot()
    def _toggle_overlay(self) -> None:
        self.overlay.setVisible(not self.overlay.isVisible())


def _open_web_windows(build_router: RouterFactory, settings: Settings) -> Engine | None:
    """Return None, after saying why, if this PC cannot show the web windows."""
    try:
        from halo.ui.web.desk import open_desk

        return open_desk(build_router, settings)
    except (ImportError, OSError, sqlite3.Error) as exc:
        print(f"Using the plain windows ({type(exc).__name__}: {exc}).", file=sys.stderr)
        return None


def _collect_garbage() -> None:
    """Do what Python would do by itself, but on this thread.

    Python collects on whichever thread is running. A Qt object that dies on another thread holds
    a lock of Qt while it waits for Python, which can stop both threads for good.
    """
    for generation in (2, 1, 0):
        if gc.get_count()[generation] > gc.get_threshold()[generation] > 0:
            gc.collect(generation)
            return


def run_ui(build_router: RouterFactory, *, hidden: bool = False) -> int:
    """Show the windows until the user quits. Raises ValueError if the settings are unusable."""
    with suppress(ImportError):
        # Qt only accepts it before the application exists.
        from halo.ui.web.scheme import register_scheme

        register_scheme()
    app = QApplication(["Halo"])
    try:
        settings = Settings()
    except ValueError as exc:
        QMessageBox.critical(None, "Halo cannot start", preferences.explain(exc))
        raise
    instance = Instance(settings.data_dir)
    if not instance.claim():
        return 0
    log_crashes(settings.data_dir / "logs")
    app.setQuitOnLastWindowClosed(False)
    app.setWindowIcon(state_icon(HaloState.IDLE))
    # Without a name of its own, the taskbar can show the icon of Python.
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Halo.Assistant")
    halo = _open_web_windows(build_router, settings) or HaloApp(build_router, settings)

    def leave() -> None:
        halo.close_windows()
        app.quit()

    halo.tray.quit_requested.connect(leave)
    instance.on("show", halo.come_forward)
    instance.on("quit", leave)

    gc.disable()
    # Python handles Ctrl+C only while its own code runs, which this timer also makes sure of.
    signal.signal(signal.SIGINT, lambda *_: leave())
    ticker = QTimer()
    ticker.timeout.connect(_collect_garbage)
    ticker.start(200)

    halo.start(hidden=hidden)
    try:
        return app.exec()
    finally:
        halo.shut_down()
        instance.release()
        gc.enable()
