"""The card that asks before an action runs."""

import json
import math

from PySide6.QtCore import Qt, QTimer, Slot
from PySide6.QtGui import QCloseEvent, QKeyEvent, QMouseEvent, QShowEvent
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from jarvis.actions import win32
from jarvis.safety.approval import PendingApproval
from jarvis.safety.policy import RiskTier
from jarvis.ui.theme import STYLE, title_of, visible

# A click or key press that was already on its way when the card appeared must not approve.
ARM_MS = 1000
_WIDTH = 480
_MAX_LINES = 9
_TIERS = {
    RiskTier.READ: "Tier 0: only reads",
    RiskTier.LOW: "Tier 1: low risk",
    RiskTier.SENSITIVE: "Tier 2: sensitive",
    RiskTier.FORBIDDEN: "Tier 3: forbidden",
}


def describe_arguments(args_json: str) -> list[tuple[str, str]]:
    """Return every argument as (label, exact value)."""
    rows = []
    for name, value in json.loads(args_json).items():
        label = title_of(name)
        if isinstance(value, dict) and value.keys() == {"id", "app", "title"}:
            text = f"{visible(value['title'])}\n{visible(value['app'])}, window {value['id']}"
        elif isinstance(value, str):
            text = visible(value)
            if len(value) > 100 or "\n" in value or value != value.strip() or not value:
                label += f" ({len(value)} characters)"
        else:
            text = json.dumps(value)
        rows.append((label, text))
    return rows


class _Button(QPushButton):
    """Ignores a key that is held down, such as the Enter that sent the request."""

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.isAutoRepeat():
            event.accept()
        else:
            super().keyPressEvent(event)


class ApprovalCard(QWidget):
    """Only a click on the approve button, or Space while it has the focus, approves."""

    def __init__(self) -> None:
        super().__init__(
            None,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint,
        )
        self.setWindowTitle("Jarvis needs approval")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        # Otherwise text typed into another program would land here.
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setStyleSheet(STYLE)
        self._pending: PendingApproval | None = None
        self._boxes: list[QPlainTextEdit] = []

        frame = QFrame(self)
        frame.setObjectName("card")
        self._outer = QVBoxLayout(self)
        self._outer.setContentsMargins(0, 0, 0, 0)
        self._outer.addWidget(frame)
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(18, 14, 18, 16)
        layout.setSpacing(8)

        self.title = self._label("title")
        self.tier = self._label("muted")
        self.description = self._label("muted")
        self.warning = self._label("warning")
        self.countdown = self._label("muted")
        rows = QWidget()
        self.arguments = QVBoxLayout(rows)
        self.arguments.setContentsMargins(0, 0, 0, 0)
        self.arguments.setSpacing(3)
        self._scroll = QScrollArea()
        self._scroll.setWidget(rows)
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.cancel = _Button("Cancel")
        self.cancel.setAutoDefault(True)
        self.cancel.clicked.connect(self._deny)
        self.approve = _Button("Approve once")
        self.approve.setAutoDefault(False)
        self.approve.clicked.connect(self._approve)
        buttons = QHBoxLayout()
        buttons.addWidget(self.countdown, 1)
        buttons.addWidget(self.approve)
        buttons.addWidget(self.cancel)
        for widget in (self.title, self.tier, self.description):
            layout.addWidget(widget)
        layout.addWidget(self._scroll)
        layout.addWidget(self.warning)
        layout.addLayout(buttons)
        self.setFixedWidth(_WIDTH)

        self._arming = QTimer(self)
        self._arming.setSingleShot(True)
        self._arming.setInterval(ARM_MS)
        self._arming.timeout.connect(self._arm)
        self._clock = QTimer(self)
        self._clock.setInterval(200)
        self._clock.timeout.connect(self._tick)

    @staticmethod
    def _label(name: str) -> QLabel:
        label = QLabel()
        label.setObjectName(name)
        label.setWordWrap(True)
        # Never rich text, which could restyle or hide part of what is being approved.
        label.setTextFormat(Qt.TextFormat.PlainText)
        return label

    @Slot(object)
    def ask(self, pending: PendingApproval) -> None:
        self._deny()
        self._pending = pending
        request = pending.request
        self.title.setText(f"Jarvis wants to: {title_of(request.tool)}")
        self.tier.setText(_TIERS[request.tier])
        self.description.setText(request.description)
        self.warning.setText(f"Cannot be undone: {request.irreversible}")
        self.warning.setVisible(bool(request.irreversible))
        self._boxes.clear()
        while item := self.arguments.takeAt(0):
            if old := item.widget():
                old.hide()
                old.deleteLater()
        for label_text, value in describe_arguments(request.args_json):
            label = self._label("muted")
            label.setText(label_text)
            self.arguments.addWidget(label)
            box = self._value_box(label_text, value)
            self.arguments.addWidget(box)
            self._boxes.append(box)
        self._tick()
        self.approve.setEnabled(False)
        self.cancel.setFocus()
        self.show()
        self._fit()
        self.raise_()
        if QApplication.activeWindow() is not None:
            self.activateWindow()

    @Slot(object)
    def answered(self, pending: PendingApproval) -> None:
        """Remove the card, because the question was answered, stopped or timed out."""
        if pending is self._pending:
            self._close()

    def _value_box(self, label: str, value: str) -> QPlainTextEdit:
        box = QPlainTextEdit()
        box.setAccessibleName(label)
        box.setReadOnly(True)
        box.setPlainText(value)
        # Long words such as addresses are broken, so that no part is cut off.
        box.setWordWrapMode(box.wordWrapMode().WrapAtWordBoundaryOrAnywhere)
        box.setTabChangesFocus(True)
        box.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        box.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        return box

    def _fit(self) -> None:
        """Show everything if the screen is tall enough. Otherwise only the arguments scroll.

        Only a visible window has its final fonts and widths, so this runs after `show`.
        """
        area = QApplication.primaryScreen().availableGeometry()
        self._scroll.setFixedHeight(0)
        self._outer.activate()
        others = self._outer.totalHeightForWidth(_WIDTH)
        # Twice, because a scroll bar makes the boxes narrower, and so their text longer.
        for _ in range(2):
            self.arguments.activate()
            for box in self._boxes:
                lines = min(math.ceil(box.document().size().height()), _MAX_LINES)
                edges = box.height() - box.viewport().height()
                # Qt scrolls the last line away unless there is one pixel to spare.
                margins = 2 * math.ceil(box.document().documentMargin()) + 1
                box.setFixedHeight(lines * box.fontMetrics().lineSpacing() + edges + margins)
            rows = self.arguments.totalHeightForWidth(self._scroll.viewport().width())
            self._scroll.setFixedHeight(min(rows, area.height() - others))
            self.resize(_WIDTH, self._outer.totalHeightForWidth(_WIDTH))
            self._outer.activate()
        corner = self.rect()
        corner.moveCenter(area.center())
        self.move(corner.topLeft())

    def _tick(self) -> None:
        if self._pending is not None:
            seconds = math.ceil(self._pending.seconds_left)
            self.countdown.setText(f"Cancelled in {seconds} s if you do nothing.")

    def _arm(self) -> None:
        self.approve.setEnabled(self._pending is not None)

    def _approve(self) -> None:
        # The button is off until then, but a test or an accessibility tool can still press it.
        if self._pending is not None and self.approve.isEnabled():
            self._pending.decide(True)
        self._close()

    def _deny(self) -> None:
        if self._pending is not None:
            self._pending.decide(False)
        self._close()

    def _close(self) -> None:
        self._pending = None
        self._arming.stop()
        self._clock.stop()
        self.approve.setEnabled(False)
        self.hide()

    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802
        super().showEvent(event)
        win32.mark_as_jarvis(int(self.winId()))
        self._arming.start()
        self._clock.start()

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        # Someone who is still clicking has not read it yet.
        if self._arming.isActive():
            self._arming.start()
        super().mousePressEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self._deny()
        else:
            super().keyPressEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        self._deny()
        super().closeEvent(event)
