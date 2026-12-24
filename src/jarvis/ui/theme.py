"""Colours, the style sheet and text that is safe to show."""

import re

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap

from jarvis.controller import JarvisState

STATE_COLOURS = {
    JarvisState.IDLE: "#8a94a6",
    JarvisState.LISTENING: "#3ecf8e",
    JarvisState.TRANSCRIBING: "#4da3ff",
    JarvisState.THINKING: "#4da3ff",
    JarvisState.AWAITING_APPROVAL: "#ffb020",
    JarvisState.ACTING: "#b48cff",
    JarvisState.SPEAKING: "#35d0e0",
    JarvisState.ERROR: "#ff6b6b",
}

STYLE = """
#panel { background: #171b22; border: 1px solid #39414f; border-radius: 12px; }
#card { background: #171b22; border: 2px solid #ffb020; border-radius: 12px; }
#panel QWidget, #card QWidget { color: #e8ebf0; font-family: "Segoe UI"; font-size: 13px; }
#card QLabel#title { font-size: 17px; font-weight: 600; }
#panel QLabel#state { font-size: 15px; font-weight: 600; }
QLabel#muted { color: #a5aebd; }
QLabel#warning { color: #ffc65c; font-weight: 600; }
#card QScrollArea, #card QScrollArea > QWidget > QWidget { background: transparent; }
QTextEdit, QPlainTextEdit, QLineEdit#request {
    background: #0f1217; border: 1px solid #39414f; border-radius: 6px; padding: 4px;
    selection-background-color: #2f6fb5;
}
QLineEdit#request:focus { border-color: #4da3ff; }
#panel QPushButton, #card QPushButton {
    background: #2a313d; border: 2px solid #2a313d; border-radius: 6px; padding: 6px 14px;
}
#panel QPushButton:hover, #card QPushButton:hover { background: #364050; }
#panel QPushButton:focus, #card QPushButton:focus { border-color: #ffffff; }
#panel QPushButton#stop { background: #b3292e; border-color: #b3292e; font-weight: 600; }
#panel QPushButton#stop:hover { background: #cc343a; }
#panel QPushButton#stop:focus { border-color: #ffffff; }
#card QPushButton:disabled { color: #7d8696; background: #1f242d; border-color: #1f242d; }
"""


# Blank or ignored when drawn, although Python calls them printable. They could carry hidden text.
_BLANK = re.compile(
    "[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2800\u3164\ufe00-\ufe0f\uffa0"
    "\U0001d159\U000e0000-\U000e0fff]"
)


def visible(text: str) -> str:
    """Spell out characters that would be invisible, or that could disguise the text."""

    def show(c: str) -> str:
        clear = c in "\n\t" or (c.isprintable() and not _BLANK.match(c))
        return c if clear else f"⟨U+{ord(c):04X}⟩"

    return "".join(map(show, text))


def title_of(tool: str) -> str:
    """Turn a tool name such as "open_url" into "Open URL"."""
    words = tool.replace("_", " ")
    words = re.sub(r"\b(url|pc)\b", lambda match: match[0].upper(), words)
    return words[:1].upper() + words[1:]


def state_icon(state: JarvisState) -> QIcon:
    """Draw the Jarvis mark, three arcs around a core, in the colour of the state."""
    icon = QIcon()
    for size in (16, 20, 24, 32, 48, 64, 128, 256):
        icon.addPixmap(_mark(size, state))
    return icon


def _mark(size: int, state: JarvisState) -> QPixmap:
    resting = state is JarvisState.IDLE
    colour = QColor("#5fd0e8" if resting else STATE_COLOURS[state])
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(size / 64, size / 64)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#0e1113"))
    painter.drawRoundedRect(QRectF(0, 0, 64, 64), 15, 15)
    painter.setBrush(colour)
    painter.drawEllipse(QRectF(23, 23, 18, 18))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    pen = QPen(QColor("#eef2f3") if resting else colour, 6.5)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)
    for middle in (90, 210, 330):
        # Qt counts in sixteenths of a degree.
        painter.drawArc(QRectF(11, 11, 42, 42), (middle - 38) * 16, 76 * 16)
    painter.end()
    return pixmap
