"""The small always-on-top window: state, transcript, activity and emergency stop."""

from datetime import datetime

from PySide6.QtCore import Qt, Signal, Slot
from PySide6.QtGui import QCloseEvent, QColor, QMouseEvent, QShowEvent, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from jarvis.actions import win32
from jarvis.controller import JarvisState
from jarvis.safety.audit import AuditRecord
from jarvis.ui.theme import STATE_COLOURS, STYLE, title_of, visible

_MAX_LINES = 500
_MARGIN = 16
_COLOURS = {"You": "#8fc3ff", "Jarvis": "#e8ebf0"}
_NOTICE = "#a5aebd"
_OUTCOMES = {
    "ok": ("done", "#3ecf8e"),
    "failed": ("failed", "#ff8080"),
    "interrupted": ("stopped", "#ffc65c"),
    "denied": ("not approved", "#ffc65c"),
    "blocked": ("blocked", "#ff8080"),
    "invalid_args": ("refused", "#ff8080"),
    "unknown_tool": ("refused", "#ff8080"),
}


class _Log(QTextEdit):
    def __init__(self, name: str) -> None:
        super().__init__()
        self.setReadOnly(True)
        self.setAccessibleName(name)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.document().setMaximumBlockCount(_MAX_LINES)

    def add(self, *parts: tuple[str, str]) -> None:
        """Append one line of (text, colour) parts, as plain text."""
        cursor = QTextCursor(self.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        if not self.document().isEmpty():
            cursor.insertBlock()
        for text, colour in parts:
            style = QTextCharFormat()
            style.setForeground(QColor(colour))
            cursor.insertText(visible(text), style)
        self.verticalScrollBar().setValue(self.verticalScrollBar().maximum())


class Overlay(QWidget):
    submitted = Signal(str)
    stop_requested = Signal()
    settings_requested = Signal()

    def __init__(self) -> None:
        super().__init__(
            None,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint,
        )
        self.setWindowTitle("Jarvis")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setStyleSheet(STYLE)

        panel = QFrame(self)
        panel.setObjectName("panel")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(panel)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(14, 10, 14, 14)
        layout.setSpacing(8)

        self.state = QLabel()
        self.state.setObjectName("state")
        settings = QPushButton("Settings")
        settings.clicked.connect(self.settings_requested)
        hide = QPushButton("Hide")
        hide.setToolTip("Jarvis keeps running. Click its tray icon to bring this window back.")
        hide.clicked.connect(self.hide)
        header = QHBoxLayout()
        header.addWidget(self.state, 1)
        header.addWidget(settings)
        header.addWidget(hide)
        layout.addLayout(header)

        self.transcript = _Log("Conversation")
        self.activity = _Log("Activity")
        self.activity.setFixedHeight(110)
        heading = QLabel("Activity")
        heading.setObjectName("muted")
        layout.addWidget(self.transcript, 1)
        layout.addWidget(heading)
        layout.addWidget(self.activity)

        self.request = QLineEdit()
        self.request.setObjectName("request")
        self.request.setPlaceholderText("Type a request and press Enter")
        self.request.setAccessibleName("Request")
        self.request.returnPressed.connect(self._submit)
        self.stop = QPushButton("Stop")
        self.stop.setObjectName("stop")
        self.stop.setToolTip("Stops speech and actions at once. Esc does the same in any program.")
        self.stop.clicked.connect(self.stop_requested)
        footer = QHBoxLayout()
        footer.addWidget(self.request, 1)
        footer.addWidget(self.stop)
        layout.addLayout(footer)

        self.resize(400, 480)
        area = QApplication.primaryScreen().availableGeometry()
        self.move(area.right() - self.width() - _MARGIN, area.bottom() - self.height() - _MARGIN)
        self.set_state(JarvisState.IDLE)

    @Slot(str)
    def set_state(self, state: str) -> None:
        colour = STATE_COLOURS[JarvisState(state)]
        self.state.setText(f"● {state.capitalize()}")
        self.state.setStyleSheet(f"color: {colour};")

    @Slot(str)
    def add_message(self, message: str) -> None:
        speaker, _, text = message.partition(": ")
        if speaker in _COLOURS and text:
            self.transcript.add((f"{speaker}: ", _COLOURS[speaker]), (text, "#e8ebf0"))
        else:
            self.transcript.add((message, _NOTICE))

    @Slot(object)
    def add_action(self, record: AuditRecord) -> None:
        outcome, colour = _OUTCOMES.get(record.event, (record.event, _NOTICE))
        self.activity.add(
            (f"{datetime.now():%H:%M:%S}  {title_of(record.tool)}: ", "#e8ebf0"),
            (outcome, colour),
            (f". {record.detail or ''}", "#a5aebd"),
        )

    def _submit(self) -> None:
        if text := self.request.text().strip():
            self.submitted.emit(text)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and (window := self.windowHandle()):
            window.startSystemMove()

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802
        super().showEvent(event)
        win32.mark_as_jarvis(int(self.winId()))

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        # Alt+F4 only hides it. Quitting is in the tray menu.
        event.ignore()
        self.hide()
