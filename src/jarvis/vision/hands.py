"""Finds the 21 points of one hand with the MediaPipe hand models."""

import math
from pathlib import Path

import numpy as np
import onnxruntime
from numpy.typing import NDArray

from jarvis.audio.models import ModelFile, missing_files

PALM_FILE = "palm_detection_mediapipe_2023feb.onnx"
HAND_FILE = "handpose_estimation_mediapipe_2023feb.onnx"
HAND_FILES = (
    ModelFile(
        path=PALM_FILE,
        source=f"opencv/palm_detection_mediapipe/resolve/233e619dcea1759bf6de707b9b904fe30881ea55/{PALM_FILE}",
        size=3_905_734,
        sha256="78ff51c38496b7fc8b8ebdb6cc8c1abb02fa6c38427c6848254cdaba57fcce7c",
    ),
    ModelFile(
        path=HAND_FILE,
        source=f"opencv/handpose_estimation_mediapipe/resolve/4b2a0b446e5cf2f11fb6b2c7251091c035d2c1f7/{HAND_FILE}",
        size=4_099_621,
        sha256="db0898ae717b76b075d9bf563af315b29562e11f8df5027a1ef07b02bef6d81c",
    ),
)

# RGB, as height x width x 3.
Picture = NDArray[np.uint8]
# One row of x and y for each point, in pixels of the picture. Row 0 is the wrist, then come four
# for each finger from the thumb on, each from the palm to the tip.
Hand = NDArray[np.float32]

_PALM_SIZE = 192
_HAND_SIZE = 224
_MIN_PALM = 0.6
_MIN_HAND = 0.6
# Points that hardly move when the fingers bend.
_STEADY = (0, 1, 2, 3, 5, 6, 9, 10, 13, 14, 17, 18)


class _Box:
    """A turned square around a hand, in pixels of the picture."""

    def __init__(self, x: float, y: float, size: float, angle: float) -> None:
        self.x, self.y, self.size = x, y, size
        cos, sin = math.cos(angle), math.sin(angle)
        # Turns what stands upright in the square into the picture.
        self.turn = np.array([[cos, -sin], [sin, cos]], np.float32)

    def to_picture(self, points: NDArray[np.float32]) -> NDArray[np.float32]:
        """`points` run from 0 to 1 across the square."""
        moved = (points - 0.5) * self.size @ self.turn.T + (self.x, self.y)
        return moved.astype(np.float32)


class HandTracker:
    """Follows one hand from picture to picture. Not for use by several threads at once."""

    def __init__(self, models_dir: Path) -> None:
        self._palm = _open(models_dir / PALM_FILE)
        self._hand = _open(models_dir / HAND_FILE)
        self._anchors = _make_anchors()
        steps = (np.arange(_HAND_SIZE, dtype=np.float32) + 0.5) / _HAND_SIZE
        self._grid = np.stack(np.meshgrid(steps, steps), axis=-1).reshape(-1, 2)
        self._last: Hand | None = None

    def forget(self) -> None:
        self._last = None

    def find(self, picture: Picture) -> Hand | None:
        box = _box_of_hand(self._last) if self._last is not None else None
        self._last = self._read_hand(picture, box) if box else None
        if self._last is None and (box := self._find_palm(picture)):
            self._last = self._read_hand(picture, box)
        return self._last

    def _find_palm(self, picture: Picture) -> _Box | None:
        height, width = picture.shape[:2]
        side = max(height, width)
        left, top = (side - width) / 2, (side - height) / 2
        steps = (np.arange(_PALM_SIZE) + 0.5) * side / _PALM_SIZE
        columns, rows = np.floor(steps - left).astype(int), np.floor(steps - top).astype(int)
        down, across = (rows >= 0) & (rows < height), (columns >= 0) & (columns < width)
        square = np.zeros((_PALM_SIZE, _PALM_SIZE, 3), np.float32)
        chosen = picture[np.ix_(rows[down], columns[across])]
        square[np.ix_(down, across)] = chosen / np.float32(255)

        boxes, scores = self._palm.run(None, {self._palm.get_inputs()[0].name: square[None]})
        best = int(np.argmax(scores[0, :, 0]))
        if 1 / (1 + math.exp(-float(np.clip(scores[0, best, 0], -50, 50)))) < _MIN_PALM:
            return None
        values = boxes[0, best] / _PALM_SIZE
        offset = np.array((left, top))
        middle = (values[:2] + self._anchors[best]) * side - offset
        size = float(max(values[2:4])) * side
        points = (values[4:].reshape(7, 2) + self._anchors[best]) * side - offset
        # From the wrist to the start of the middle finger.
        angle = _angle(points[0], points[2])
        x = float(middle[0]) + 0.5 * size * math.sin(angle)
        y = float(middle[1]) - 0.5 * size * math.cos(angle)
        return _Box(x, y, 2.6 * size, angle) if size > 1 else None

    def _read_hand(self, picture: Picture, box: _Box) -> Hand | None:
        places = box.to_picture(self._grid) - 0.5
        crop = _sample(picture, places).reshape(1, _HAND_SIZE, _HAND_SIZE, 3) / np.float32(255)
        points, found, *_ = self._hand.run(None, {self._hand.get_inputs()[0].name: crop})
        if float(found[0, 0]) < _MIN_HAND:
            return None
        flat = points[0].reshape(21, 3)[:, :2].astype(np.float32) / _HAND_SIZE
        return box.to_picture(flat)


def missing_hand_files(models_dir: Path) -> list[ModelFile]:
    return missing_files(models_dir, HAND_FILES)


def _open(path: Path) -> onnxruntime.InferenceSession:
    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = 2
    # Otherwise its threads keep a processor core busy between pictures.
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    return onnxruntime.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])


def _make_anchors() -> NDArray[np.float32]:
    """The middle of every place where the palm model looks, from 0 to 1."""
    layers = []
    for cells, repeats in ((24, 2), (12, 6)):
        steps = (np.arange(cells, dtype=np.float32) + 0.5) / cells
        grid = np.stack(np.meshgrid(steps, steps), axis=-1).reshape(-1, 2)
        layers.append(np.repeat(grid, repeats, axis=0))
    return np.concatenate(layers)


def _angle(start: NDArray[np.float32], end: NDArray[np.float32]) -> float:
    """How far the line is turned clockwise from pointing up."""
    return math.atan2(float(end[0] - start[0]), float(start[1] - end[1]))


def _box_of_hand(hand: Hand) -> _Box | None:
    fingers = (hand[6] + 2 * hand[10] + hand[14]) / 4
    angle = _angle(hand[0], fingers)
    box = _Box(0, 0, 1, angle)
    upright = hand[list(_STEADY)] @ box.turn
    low, high = upright.min(axis=0), upright.max(axis=0)
    width, height = high - low
    middle = (low + high) / 2 - (0, 0.1 * height)
    x, y = box.turn @ middle
    size = 2.0 * float(max(width, height))
    return _Box(float(x), float(y), size, angle) if math.isfinite(size) and size > 8 else None


def _sample(picture: Picture, places: NDArray[np.float32]) -> NDArray[np.float32]:
    """The colours at `places`, mixed from the four pixels around each. Black outside."""
    height, width = picture.shape[:2]
    corner = np.floor(places)
    part = places - corner
    x, y = corner[:, 0].astype(int), corner[:, 1].astype(int)
    inside = (x >= 0) & (x < width - 1) & (y >= 0) & (y < height - 1)
    x, y, part = x[inside], y[inside], part[inside]
    flat = picture.reshape(-1, 3)
    at = y * width + x
    right, down = part[:, :1], part[:, 1:]
    result = np.zeros((len(places), 3), np.float32)
    result[inside] = (flat[at] * (1 - right) + flat[at + 1] * right) * (1 - down) + (
        flat[at + width] * (1 - right) + flat[at + width + 1] * right
    ) * down
    return result
