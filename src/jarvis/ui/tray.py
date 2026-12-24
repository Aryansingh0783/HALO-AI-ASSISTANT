"""The tray icon and its menu."""

from PySide6.QtCore import QObject, Signal, Slot
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from jarvis.controller import JarvisState
from jarvis.ui.theme import state_icon


class Tray(QObject):
    console_requested = Signal()
    toggle_requested = Signal()
    stop_requested = Signal()
    settings_requested = Signal()
    quit_requested = Signal()

    def __init__(self, *, console: bool = False) -> None:
        super().__init__()
        self.menu = QMenu()
        if console:
            self.menu.addAction("Open console").triggered.connect(self.console_requested)
        for text, signal in (
            ("Show or hide Jarvis", self.toggle_requested),
            ("Stop everything", self.stop_requested),
            ("Settings...", self.settings_requested),
            ("Quit", self.quit_requested),
        ):
            self.menu.addAction(text).triggered.connect(signal)
        self.icon = QSystemTrayIcon(self)
        self.icon.setContextMenu(self.menu)
        self.icon.activated.connect(self._on_activated)
        self.set_state(JarvisState.IDLE)

    @Slot(str)
    def set_state(self, state: str) -> None:
        self.icon.setIcon(state_icon(JarvisState(state)))
        self.icon.setToolTip(f"Jarvis: {state}")

    def show_message(self, text: str) -> None:
        """Show it as a Windows notification, for when no window of Jarvis is in sight."""
        self.icon.showMessage("Jarvis", text, state_icon(JarvisState.IDLE), 10_000)

    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason is QSystemTrayIcon.ActivationReason.Trigger:
            self.toggle_requested.emit()
