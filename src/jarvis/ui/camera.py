"""Watches the user's hand with the camera, while gestures are on.

Pictures stay in memory for the moment it takes to look at them. Only the points of the hand and
the gestures leave this file.
"""

import time
from collections.abc import Callable
from pathlib import Path
from threading import Event, Lock, Thread
from typing import Any, Literal, Protocol

from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot
from PySide6.QtMultimedia import (
    QCamera,
    QCameraDevice,
    QCameraFormat,
    QMediaCaptureSession,
    QMediaDevices,
    QVideoFrame,
    QVideoSink,
)

from jarvis.vision.frames import READABLE, to_picture
from jarvis.vision.gestures import Gesture, GestureReader
from jarvis.vision.hands import Hand, HandTracker, Picture

CameraState = Literal["off", "starting", "on", "dark", "error"]
Look = Callable[[Picture, float], "Seen"]

# Without a hand in view, looking this often is enough.
_IDLE_S = 0.1
_DARK = 6.0
_DARK_S = 2.0
_RETRY_MS = 10_000
_LOST = "The camera is not available. Close other apps that use it, or plug it in again."


class Seen:
    """What one picture showed. `points` run from 0 to 1 across the picture."""

    __slots__ = ("gesture", "is_dark", "points", "pose")

    def __init__(
        self,
        points: list[list[float]] | None,
        pose: str | None,
        gesture: Gesture | None,
        is_dark: bool,
    ) -> None:
        self.points, self.pose, self.gesture, self.is_dark = points, pose, gesture, is_dark


class Tracker(Protocol):
    def find(self, picture: Picture) -> Hand | None: ...


class Watcher:
    """Turns pictures into gestures."""

    def __init__(self, tracker: Tracker) -> None:
        self._tracker = tracker
        self._reader = GestureReader()
        self._light_at: float | None = None

    def look(self, picture: Picture, now: float) -> Seen:
        # Few pixels are enough to tell a covered camera.
        if self._light_at is None or float(picture[::16, ::16].mean()) > _DARK:
            self._light_at = now
        hand = self._tracker.find(picture)
        height, width = picture.shape[:2]
        gesture = self._reader.read(hand, now, width)
        points = None
        if hand is not None:
            points = [[round(float(x) / width, 3), round(float(y) / height, 3)] for x, y in hand]
        pose = self._reader.pose if hand is not None else None
        return Seen(points, pose, gesture, now - self._light_at > _DARK_S)


class HandCamera(Protocol):
    """What the desk needs of a camera. `Camera` is the real one."""

    seen: Any
    gesture: Any
    changed: Any

    def start(self) -> None: ...

    def stop(self) -> None: ...


class Camera(QObject):
    """The camera of the PC. Call it on the thread that owns the windows."""

    # A `Seen`, a gesture, and the new state with what to tell the user.
    seen = Signal(object)
    gesture = Signal(str)
    changed = Signal(str, str)

    _looked = Signal(object, object)
    _failed = Signal(object, str)

    def __init__(self, models_dir: Path) -> None:
        super().__init__()
        self._models_dir = models_dir
        self._state: CameraState = "off"
        self._wanted = False
        self._camera: QCamera | None = None
        self._session: QMediaCaptureSession | None = None
        self._sink: QVideoSink | None = None
        self._worker: _Worker | None = None
        self._retry = QTimer(self, singleShot=True, interval=_RETRY_MS)
        self._retry.timeout.connect(self._look_again)
        self._devices = QMediaDevices(self)
        self._devices.videoInputsChanged.connect(self._look_again)
        queued = Qt.ConnectionType.QueuedConnection
        self._looked.connect(self._on_looked, queued)
        self._failed.connect(self._on_failed, queued)

    def start(self) -> None:
        self._wanted = True
        if self._camera is not None:
            return
        device = QMediaDevices.defaultVideoInput()
        if device.isNull():
            self._set("error", "No camera was found.")
            return
        self._set("starting", "")
        self._worker = _Worker(
            self._models_dir,
            lambda worker, seen: self._looked.emit(worker, seen),
            lambda worker, message: self._failed.emit(worker, message),
        )
        self._camera = QCamera(device, self)
        if chosen := _best_format(device):
            self._camera.setCameraFormat(chosen)
        self._sink = QVideoSink(self)
        self._session = QMediaCaptureSession(self)
        self._session.setCamera(self._camera)
        self._session.setVideoSink(self._sink)
        self._sink.videoFrameChanged.connect(self._on_frame)
        self._camera.errorOccurred.connect(self._on_error)
        self._camera.start()

    def stop(self) -> None:
        self._wanted = False
        self._retry.stop()
        self._close()
        self._set("off", "")

    def _close(self) -> None:
        if self._worker is not None:
            self._worker.stop()
            self._worker = None
        if self._camera is not None:
            self._camera.stop()
        for part in (self._session, self._camera, self._sink):
            if part is not None:
                part.deleteLater()
        self._session = self._camera = self._sink = None

    def _set(self, state: CameraState, message: str) -> None:
        if state != self._state or message:
            self._state = state
            self.changed.emit(state, message)

    @Slot(QVideoFrame)
    def _on_frame(self, frame: QVideoFrame) -> None:
        if self._worker is not None and self.sender() is self._sink:
            self._worker.offer(frame)

    @Slot()
    def _on_error(self) -> None:
        if self._camera is not None and self.sender() is self._camera:
            self._close()
            self._set("error", _LOST)
            # Nothing tells when another app lets go of the camera.
            self._retry.start()

    @Slot()
    def _look_again(self) -> None:
        """A camera was plugged in or out, or could not be used a moment ago."""
        if self._wanted:
            self._close()
            self.start()

    @Slot(object, object)
    def _on_looked(self, worker: object, seen: Seen) -> None:
        if worker is not self._worker:
            return
        state: CameraState = "dark" if seen.is_dark else "on"
        if state != self._state:
            hint = "The picture is black. Open the cover of the camera, or turn on a light."
            self._set(state, hint if seen.is_dark else "")
        self.seen.emit(seen)
        if seen.gesture is not None:
            self.gesture.emit(seen.gesture)

    @Slot(object, str)
    def _on_failed(self, worker: object, message: str) -> None:
        if worker is self._worker:
            self._close()
            self._set("error", message)


class _Worker:
    """Looks at the newest picture on its own thread, and skips those that it has no time for."""

    def __init__(
        self,
        models_dir: Path,
        on_seen: Callable[["_Worker", Seen], None],
        on_failure: Callable[["_Worker", str], None],
    ) -> None:
        self._models_dir = models_dir
        self._on_seen = on_seen
        self._on_failure = on_failure
        self._frame: QVideoFrame | None = None
        self._lock = Lock()
        self._arrived = Event()
        self._stopped = Event()
        Thread(target=self._run, name="hands", daemon=True).start()

    def offer(self, frame: QVideoFrame) -> None:
        with self._lock:
            if not self._stopped.is_set():
                self._frame = frame
        self._arrived.set()

    def stop(self) -> None:
        self._stopped.set()
        with self._lock:
            self._frame = None
        self._arrived.set()

    def _run(self) -> None:
        try:
            watcher = Watcher(HandTracker(self._models_dir))
            while not self._stopped.is_set():
                self._arrived.wait()
                self._arrived.clear()
                with self._lock:
                    frame, self._frame = self._frame, None
                picture = to_picture(frame) if frame is not None else None
                if picture is None:
                    continue
                seen = watcher.look(picture, time.perf_counter())
                if self._stopped.is_set():
                    return
                self._on_seen(self, seen)
                if seen.points is None:
                    self._stopped.wait(_IDLE_S)
        except Exception as exc:
            # Whatever a driver or model does, only the gestures may end.
            self._on_failure(self, f"Hand tracking stopped ({type(exc).__name__}).")


def _best_format(device: QCameraDevice) -> QCameraFormat | None:
    """About 640 pixels wide and 30 pictures a second, which is plenty for a hand."""

    def cost(option: QCameraFormat) -> tuple[bool, bool, int, float]:
        size, unknown = option.resolution(), option.pixelFormat() not in READABLE
        return (
            unknown,
            option.maxFrameRate() < 24,
            abs(size.width() - 640),
            abs(option.maxFrameRate() - 30),
        )

    return min(device.videoFormats(), key=cost, default=None)
