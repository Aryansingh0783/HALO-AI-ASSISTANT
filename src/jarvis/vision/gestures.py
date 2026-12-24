"""Tells from the points of a hand what the user means."""

import math
from collections import deque
from typing import Literal

import numpy as np

from jarvis.vision.hands import Hand

Pose = Literal["thumbs_up", "fist", "open", "other"]
Gesture = Literal["thumbs_up", "fist", "swipe_left", "swipe_right"]

# How long a pose must be held. A fist takes longer, because a resting hand looks like one.
_HOLD_S: dict[Pose, float] = {"thumbs_up": 0.4, "fist": 0.8}
# Shorter gaps, such as one blurred picture, do not count.
_GAP_S = 0.3
_THUMB_LEAN = math.radians(35)
# A hand that hangs or lies on its side is only resting.
_FIST_LEAN = math.radians(45)
# A swipe is this many palm lengths sideways, within this time.
_SWIPE_LENGTH = 1.5
_SWIPE_S = 0.5
# The hand must first be still for a moment. Otherwise moving it into view would be a swipe.
_CALM_S = 0.2
_CALM_LENGTH = 0.25
# Moving the hand back is not a swipe in the other direction.
_WAY_BACK_S = 1.5
# Hands far away, such as someone else's, as a part of the picture's width.
_MIN_PALM = 0.05


def pose_of(hand: Hand) -> Pose:
    def length(a: int, b: int) -> float:
        return math.dist(hand[a], hand[b])

    palm = length(0, 9)
    reach = [length(0, tip) / max(length(0, tip - 2), 1e-6) for tip in (8, 12, 16, 20)]
    if all(ratio > 1.1 for ratio in reach):
        return "open"
    if not all(ratio < 1.0 for ratio in reach):
        return "other"
    across, up = hand[4][0] - hand[2][0], hand[2][1] - hand[4][1]
    is_out = length(2, 4) > 0.45 * palm and length(4, 6) > 0.45 * palm
    if is_out:
        is_highest = hand[4][1] < min(float(hand[i][1]) for i in range(21) if i not in (3, 4))
        points_up = abs(math.atan2(float(across), float(up))) < _THUMB_LEAN
        return "thumbs_up" if is_highest and points_up else "other"
    lean = math.atan2(float(hand[9][0] - hand[0][0]), float(hand[0][1] - hand[9][1]))
    return "fist" if abs(lean) < _FIST_LEAN else "other"


class GestureReader:
    """Follows one hand. Every gesture counts once, until the hand does something else."""

    def __init__(self) -> None:
        self.pose: Pose | None = None
        self._since = 0.0
        self._seen = -math.inf
        self._done = False
        # A closed hand right after a thumbs up is only the end of it.
        self._relaxes = False
        # When, where across and down, and the length of the palm.
        self._trail: deque[tuple[float, float, float, float]] = deque()
        self._ready = False
        self._last_swipe: tuple[float, Gesture | None] = (-math.inf, None)

    def read(self, hand: Hand | None, now: float, width: int) -> Gesture | None:
        """`now` is in seconds, and `width` that of the picture."""
        if hand is not None and math.dist(hand[0], hand[9]) < _MIN_PALM * width:
            hand = None
        pose = pose_of(hand) if hand is not None else None
        if pose == self.pose:
            self._seen = now
        elif now - self._seen > _GAP_S:
            self.pose, self._since, self._seen, self._done = pose, now, now, False
            if pose is None or pose == "open":
                self._relaxes = False
        elif pose is not None:
            self._since = now
        if hand is not None and pose == "open" and (swipe := self._read_swipe(hand, now)):
            return swipe
        if self._trail and now - self._trail[-1][0] > _GAP_S:
            self._trail.clear()
            self._ready = False
        hold = _HOLD_S.get(pose) if pose is not None and pose == self.pose else None
        if hold is None or self._done or now - self._since < hold:
            return None
        self._done = True
        if pose == "thumbs_up":
            self._relaxes = True
            return "thumbs_up"
        return None if self._relaxes else "fist"

    def _read_swipe(self, hand: Hand, now: float) -> Gesture | None:
        x, y = (float(value) for value in np.mean(hand[[0, 5, 9, 13, 17]], axis=0))
        size = math.dist(hand[0], hand[9])
        trail = self._trail
        # A jump within one picture is another hand.
        jumped = trail and math.dist(trail[-1][1:3], (x, y)) > _SWIPE_LENGTH * size
        if jumped or (trail and now - trail[-1][0] > _GAP_S):
            trail.clear()
            self._ready = False
        trail.append((now, x, y, size))
        while now - trail[0][0] > _SWIPE_S:
            trail.popleft()

        if not self._ready:
            calm_since = now
            for step in reversed(trail):
                if math.dist(step[1:3], (x, y)) >= _CALM_LENGTH * size:
                    break
                calm_since = step[0]
            self._ready = now - calm_since >= _CALM_S
            return None
        for _, old_x, old_y, _ in trail:
            across, down = x - old_x, y - old_y
            if abs(across) < _SWIPE_LENGTH * size or abs(across) < 2 * abs(down):
                continue
            # The camera faces the user, so their right is on the left of its picture.
            swipe: Gesture = "swipe_right" if across < 0 else "swipe_left"
            self._ready = False
            trail.clear()
            at, last = self._last_swipe
            if now - at < _WAY_BACK_S and swipe != last:
                return None
            self._last_swipe = now, swipe
            return swipe
        return None
