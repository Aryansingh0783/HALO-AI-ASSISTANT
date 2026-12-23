"""Connects the windows to the controller."""

import signal
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from typing import Protocol

from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot
from PySide6.QtWidgets import QApplication, QMessageBox

from jarvis import preferences
from jarvis.audio.devices import AudioDeviceError
from jarvis.audio.hotkey import HotkeyMonitor
from jarvis.audio.interfaces import SpeechError
from jarvis.audio.loop import AnnouncedApproval, VoiceLoop, is_stop_phrase
from jarvis.audio.session import open_loop
from jarvis.brain.fast_path import Assistant
from jarvis.config import Settings
from jarvis.controller import Asker, JarvisController, JarvisState
from jarvis.safety.approval import ApprovalProvider, CardApprovalProvider
from jarvis.safety.audit import AuditRecord
from jarvis.ui.approval_card import ApprovalCard
from jarvis.ui.overlay import Overlay
from jarvis.ui.settings_dialog import SettingsDialog
from jarvis.ui.theme import state_icon
from jarvis.ui.tray import Tray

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
    ) -> Assistant: ...


class _Bridge(QObject):
    """Carries calls from the worker thread to the thread that owns the windows."""

    state = Signal(str)
    message = Signal(str)
    action = Signal(object)
    ask = Signal(object)
    answered = Signal(object)


class JarvisApp(QObject):
    def __init__(self, build_router: RouterFactory, settings: Settings) -> None:
        super().__init__()
        self._build_router = build_router
        # The router removes the key from the environment, so it is kept for the next session.
        self._environment_key = settings.anthropic_api_key
        self._settings_dialog: SettingsDialog | None = None
        self._bridge = _Bridge()
        self.overlay = Overlay()
        self.card = ApprovalCard()
        self.tray = Tray()
        self.controller = JarvisController(
            self._open_session,
            on_state=self._bridge.state.emit,
            on_message=self._bridge.message.emit,
            on_action=self._bridge.action.emit,
        )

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

    def start(self) -> None:
        self.tray.icon.show()
        self.overlay.show()
        self.controller.start()

    def shut_down(self) -> None:
        self.controller.shut_down()
        self.tray.icon.hide()

    @Slot(str)
    def _submit(self, text: str) -> None:
        if is_stop_phrase(text):
            self.controller.stop()
        elif not self.controller.submit(text):
            # The text stays, so that it can be sent later.
            if self.controller.state is JarvisState.ERROR:
                self.overlay.add_message("Trying again. Send it once more when Jarvis is ready.")
                self.controller.restart()
            else:
                self.overlay.add_message("Jarvis is busy. Wait, or press Stop first.")
            return
        self.overlay.request.clear()

    @Slot()
    def _toggle_overlay(self) -> None:
        self.overlay.setVisible(not self.overlay.isVisible())

    @Slot()
    def show_settings(self) -> None:
        if self._settings_dialog is None:
            try:
                dialog = SettingsDialog(key_is_fixed=self._environment_key is not None)
            except ValueError as exc:
                self.overlay.add_message(preferences.explain(exc))
                return
            dialog.saved.connect(self.controller.restart)
            dialog.destroyed.connect(self._forget_settings_dialog)
            self._settings_dialog = dialog
        self._settings_dialog.show()
        self._settings_dialog.activateWindow()

    @Slot()
    def _forget_settings_dialog(self) -> None:
        self._settings_dialog = None

    @contextmanager
    def _open_session(self, controller: JarvisController) -> Iterator[tuple[VoiceLoop, Asker]]:
        """Runs on the worker thread."""
        import comtypes

        # The volume and window tools need it on their thread. Repeating it does no harm.
        comtypes.CoInitialize()  # type: ignore[no-untyped-call]
        settings = Settings()
        if settings.anthropic_api_key is None:
            settings = settings.model_copy(update={"anthropic_api_key": self._environment_key})
        show = self._bridge.message.emit
        show("Starting...")
        with ExitStack() as stack:
            loop = self._open_loop(settings, controller, stack)
            card = CardApprovalProvider(
                self._bridge.ask.emit, self._bridge.answered.emit, loop.cancelled
            )
            router = self._build_router(
                settings=settings,
                approver=AnnouncedApproval(loop, card),
                cancelled=loop.cancelled,
                on_write=controller.record,
            )
            stack.callback(router.close)
            stack.enter_context(
                HotkeyMonitor(
                    settings.ptt_key,
                    on_press=controller.press,
                    on_release=controller.release,
                    on_escape=controller.stop,
                )
            )
            show(f"Ready. Hold {settings.ptt_key} and speak, or type below. Esc stops everything.")
            yield loop, router

    def _open_loop(
        self, settings: Settings, controller: JarvisController, stack: "ExitStack[bool | None]"
    ) -> VoiceLoop:
        """Go on without the microphone or the voice if they are missing, and say so."""
        problems: list[str] = []
        for fallback in _FALLBACKS:
            try:
                loop = stack.enter_context(
                    open_loop(
                        settings.model_copy(update=fallback),
                        show=self._bridge.message.emit,
                        on_state=controller.enter,
                    )
                )
            except (SpeechError, AudioDeviceError) as exc:
                if str(exc) not in problems:
                    problems.append(str(exc))
                    self._bridge.message.emit(str(exc))
            else:
                return loop
        raise SpeechError("Could not start.")


def run_ui(build_router: RouterFactory) -> int:
    """Show the windows until the user quits. Raises ValueError if the settings are unusable."""
    app = QApplication(["Jarvis"])
    try:
        settings = Settings()
    except ValueError as exc:
        QMessageBox.critical(None, "Jarvis cannot start", preferences.explain(exc))
        raise
    app.setQuitOnLastWindowClosed(False)
    app.setWindowIcon(state_icon(JarvisState.IDLE))
    jarvis = JarvisApp(build_router, settings)
    jarvis.tray.quit_requested.connect(app.quit)

    # Python handles Ctrl+C only while its own code runs, which this timer makes sure of.
    signal.signal(signal.SIGINT, lambda *_: app.quit())
    ticker = QTimer()
    ticker.timeout.connect(lambda: None)
    ticker.start(200)

    jarvis.start()
    try:
        return app.exec()
    finally:
        jarvis.shut_down()
