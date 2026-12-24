"""Hands made of points, for tests without a camera."""

import math

import numpy as np

from jarvis.vision.hands import Hand

WIDTH = 640
_OPEN = [
    *((0, 0), (-0.28, -0.22), (-0.5, -0.45), (-0.66, -0.68), (-0.8, -0.88)),
    *((-0.3, -0.95), (-0.36, -1.35), (-0.39, -1.6), (-0.41, -1.82)),
    *((-0.05, -1.0), (-0.06, -1.45), (-0.06, -1.75), (-0.06, -2.0)),
    *((0.18, -0.95), (0.22, -1.35), (0.25, -1.62), (0.27, -1.83)),
    *((0.38, -0.82), (0.48, -1.1), (0.54, -1.3), (0.6, -1.48)),
]
# The back of the hand to the camera, with the fingers rolled in.
_FIST = [
    *((0, 0), (-0.28, -0.22), (-0.42, -0.5), (-0.35, -0.75), (-0.15, -0.8)),
    *((-0.3, -0.95), (-0.34, -1.2), (-0.3, -0.95), (-0.27, -0.75)),
    *((-0.05, -1.0), (-0.06, -1.27), (-0.05, -1.0), (-0.04, -0.75)),
    *((0.18, -0.95), (0.2, -1.2), (0.18, -0.95), (0.16, -0.72)),
    *((0.38, -0.82), (0.42, -1.05), (0.38, -0.85), (0.33, -0.65)),
]
# A forearm from the side, with the thumb straight up.
_THUMBS_UP = [
    *((0, 0), (0.25, -0.3), (0.5, -0.6), (0.55, -0.95), (0.57, -1.25)),
    *((0.95, -0.35), (1.25, -0.3), (1.0, -0.2), (0.8, -0.22)),
    *((1.0, -0.05), (1.28, -0.02), (1.0, 0.05), (0.8, 0.0)),
    *((0.95, 0.2), (1.2, 0.23), (0.95, 0.27), (0.78, 0.22)),
    *((0.85, 0.42), (1.05, 0.45), (0.86, 0.47), (0.72, 0.42)),
]


def make_hand(pose: str, x: float = 320, y: float = 240, size: float = 60, turn: float = 0) -> Hand:
    points = np.array({"open": _OPEN, "fist": _FIST, "thumbs_up": _THUMBS_UP}[pose])
    angle = math.radians(turn)
    turned = np.array([[math.cos(angle), -math.sin(angle)], [math.sin(angle), math.cos(angle)]])
    return np.asarray(points @ turned.T * size + (x, y), np.float32)
