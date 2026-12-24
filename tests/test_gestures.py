"""Gestures from points, and pictures from arrays. No camera and no model files."""

import math
from pathlib import Path

import numpy as np
import pytest
from PySide6.QtMultimedia import QVideoFrameFormat

from jarvis.ui.camera import Camera, Watcher
from jarvis.vision.frames import convert
from jarvis.vision.gestures import GestureReader, pose_of
from jarvis.vision.hands import (
    HAND_FILES,
    Hand,
    Picture,
    _box_of_hand,
    _make_anchors,
    _sample,
    missing_hand_files,
)
from tests.hands import WIDTH, make_hand

STEP = 1 / 15


class Player:
    """Shows a reader one hand after another."""

    def __init__(self) -> None:
        self.reader = GestureReader()
        self.now = 100.0
        self.made: list[str] = []

    def show(self, hand: Hand | None, seconds: float = STEP) -> None:
        for _ in range(max(1, round(seconds / STEP))):
            self.now += STEP
            if gesture := self.reader.read(hand, self.now, WIDTH):
                self.made.append(gesture)

    def move(self, start: float, end: float, seconds: float = 0.3, down: float = 0) -> None:
        steps = max(1, round(seconds / STEP))
        for step in range(1, steps + 1):
            part = step / steps
            self.show(make_hand("open", start + (end - start) * part, 240 + down * part))


@pytest.mark.parametrize("pose", ["open", "fist", "thumbs_up"])
@pytest.mark.parametrize("turn", [-20, 0, 20])
def test_poses_are_told_apart(pose: str, turn: float) -> None:
    assert pose_of(make_hand(pose, turn=turn)) == pose


@pytest.mark.parametrize("turn", [90, 180, -90, 50])
def test_a_thumb_that_does_not_point_up_means_nothing(turn: float) -> None:
    assert pose_of(make_hand("thumbs_up", turn=turn)) == "other"


@pytest.mark.parametrize("pose", ["fist", "thumbs_up"])
def test_a_held_pose_counts_once(pose: str) -> None:
    player = Player()
    player.show(make_hand(pose), 0.3)
    assert player.made == []
    player.show(make_hand(pose), 5)
    assert player.made == [pose]
    player.show(None, 1)
    player.show(make_hand(pose), 2)
    assert player.made == [pose, pose]


def test_a_blurred_picture_does_not_count_a_pose_twice() -> None:
    player = Player()
    for _ in range(6):
        player.show(make_hand("fist"), 0.6)
        player.show(None, 0.15)
    assert player.made == ["fist"]


@pytest.mark.parametrize("turn", [90, 180, -90])
def test_a_resting_closed_hand_is_no_fist(turn: float) -> None:
    assert pose_of(make_hand("fist", turn=turn)) == "other"


def test_ending_a_thumbs_up_with_a_closed_hand_is_no_fist() -> None:
    player = Player()
    player.show(make_hand("thumbs_up"), 0.8)
    player.show(make_hand("fist", turn=90), 0.5)
    player.show(make_hand("fist"), 3)
    assert player.made == ["thumbs_up"]
    player.show(make_hand("open"), 0.6)
    player.show(make_hand("fist"), 2)
    assert player.made == ["thumbs_up", "fist"]


def test_a_pose_that_comes_and_goes_is_not_held() -> None:
    player = Player()
    for _ in range(12):
        player.show(make_hand("fist"), 0.2)
        player.show(make_hand("fist", turn=90), 0.2)
    assert player.made == []


def test_another_hand_is_no_swipe() -> None:
    player = Player()
    player.show(make_hand("open", 200), 0.5)
    player.show(make_hand("open", 440), 1)
    assert player.made == []


def test_a_small_hand_far_away_is_ignored() -> None:
    player = Player()
    player.show(make_hand("fist", size=20), 3)
    assert player.made == []


@pytest.mark.parametrize(("end", "wanted"), [(440, "swipe_left"), (200, "swipe_right")])
def test_a_swipe_is_named_as_the_user_sees_it(end: float, wanted: str) -> None:
    player = Player()
    player.show(make_hand("open", 320), 0.5)
    player.move(320, end)
    assert player.made == [wanted]


def test_moving_the_hand_back_or_into_view_is_no_swipe() -> None:
    player = Player()
    player.move(620, 320)
    assert player.made == []
    player.show(make_hand("open", 320), 0.4)
    player.move(320, 160)
    player.show(make_hand("open", 160), 0.4)
    player.move(160, 320)
    player.show(make_hand("open", 320), 0.4)
    player.move(320, 160)
    assert player.made == ["swipe_right", "swipe_right"]


def test_slow_and_downward_movements_are_no_swipes() -> None:
    player = Player()
    player.show(make_hand("open", 320), 0.5)
    player.move(320, 500, seconds=3)
    player.show(make_hand("open", 500), 0.5)
    player.move(500, 400, down=150)
    assert player.made == []


class FakeTracker:
    def __init__(self, hand: Hand | None) -> None:
        self.hand = hand

    def find(self, picture: Picture) -> Hand | None:
        return self.hand


def test_only_points_leave_the_watcher() -> None:
    picture = np.full((360, WIDTH, 3), 90, np.uint8)
    seen = Watcher(FakeTracker(make_hand("open"))).look(picture, 1.0)
    assert seen.points is not None and len(seen.points) == 21
    assert seen.points[0] == [0.5, 0.667]
    assert not seen.is_dark and seen.gesture is None


def test_a_covered_camera_is_noticed() -> None:
    watcher = Watcher(FakeTracker(None))
    black = np.zeros((360, WIDTH, 3), np.uint8)
    assert not watcher.look(black, 1.0).is_dark
    assert watcher.look(black, 3.5).is_dark
    assert not watcher.look(black + 90, 3.6).is_dark


def test_the_box_turns_with_the_hand() -> None:
    upright, turned = _box_of_hand(make_hand("open")), _box_of_hand(make_hand("open", turn=90))
    assert upright is not None and turned is not None
    assert upright.size == pytest.approx(turned.size, rel=0.01)
    # The top left corner of the square moves to the top right.
    corner = turned.to_picture(np.zeros((1, 2), np.float32))[0]
    assert corner[0] > turned.x and corner[1] < turned.y
    assert _box_of_hand(np.zeros((21, 2), np.float32)) is None


def test_colours_are_mixed_and_black_outside() -> None:
    picture = np.zeros((4, 4, 3), np.uint8)
    picture[1, 2] = 200
    places = np.array([[2, 1], [1.5, 1], [2, 1.5], [-1, 0], [9, 9]], np.float32)
    assert _sample(picture, places)[:, 0].tolist() == [200, 100, 100, 0, 0]


def test_there_is_one_anchor_for_each_answer_of_the_model() -> None:
    anchors = _make_anchors()
    assert anchors.shape == (2016, 2)
    assert anchors[0].tolist() == anchors[1].tolist()
    assert math.isclose(anchors[-1][0], 11.5 / 12, rel_tol=1e-6)


def test_the_files_are_pinned(tmp_path: Path) -> None:
    assert missing_hand_files(tmp_path) == list(HAND_FILES)
    for file in HAND_FILES:
        assert "/main/" not in file.url and len(file.sha256) == 64


@pytest.mark.parametrize("name", ["YUYV", "UYVY", "NV12", "YUV420P", "YUV422P"])
def test_every_picture_format_gives_the_same_colours(name: str) -> None:
    # A red picture, 4 x 4, in lines with 2 bytes too many.
    light, blue, red = 81, 90, 240

    def plane(row: list[int], rows: int) -> np.ndarray[tuple[int, ...], np.dtype[np.uint8]]:
        return np.array([*row, 0, 0] * rows, np.uint8)

    planes = {
        "YUYV": [plane([light, blue, light, red] * 2, 4)],
        "UYVY": [plane([blue, light, red, light] * 2, 4)],
        "NV12": [plane([light] * 4, 4), plane([blue, red] * 2, 2)],
        "YUV420P": [plane([light] * 4, 4), plane([blue] * 2, 2), plane([red] * 2, 2)],
        "YUV422P": [plane([light] * 4, 4), plane([blue] * 2, 4), plane([red] * 2, 4)],
    }[name]
    lines = {"YUYV": [10], "UYVY": [10], "NV12": [6, 6]}.get(name, [6, 4, 4])
    kind = getattr(QVideoFrameFormat.PixelFormat, f"Format_{name}")
    picture = convert(kind, planes, lines, 4, 4)
    assert picture.shape == (4, 4, 3)
    assert np.abs(picture.astype(int) - (254, 0, 0)).max() <= 1


def test_a_busy_camera_is_tried_again(qt: object, monkeypatch: pytest.MonkeyPatch) -> None:
    starts: list[bool] = []
    camera = Camera(Path("unused"))
    monkeypatch.setattr(camera, "start", lambda: starts.append(True))
    camera._wanted = True
    camera._retry.start()
    camera._retry.timeout.emit()
    assert starts == [True]
    camera.stop()
    assert not camera._retry.isActive()
    camera._retry.timeout.emit()
    assert starts == [True]
