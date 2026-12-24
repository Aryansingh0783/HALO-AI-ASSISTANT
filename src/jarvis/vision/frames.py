"""Reads the pictures of a camera.

Qt can convert them too, but it uses the graphics card for that. On a thread that ends later, its
clean-up can wait forever while it holds a lock of Windows, and then no new thread can start.
"""

import numpy as np
from numpy.typing import NDArray
from PySide6.QtGui import QImage
from PySide6.QtMultimedia import QVideoFrame, QVideoFrameFormat

from jarvis.vision.hands import Picture

_Format = QVideoFrameFormat.PixelFormat
Plane = NDArray[np.uint8]

READABLE = (
    _Format.Format_YUYV,
    _Format.Format_UYVY,
    _Format.Format_NV12,
    _Format.Format_YUV420P,
    _Format.Format_YUV422P,
    _Format.Format_Jpeg,
)


def to_picture(frame: QVideoFrame) -> Picture | None:
    """Return a copy as RGB, or None if it is empty. Raises ValueError for an unknown format."""
    kind, width, height = frame.pixelFormat(), frame.width(), frame.height()
    if not frame.map(QVideoFrame.MapMode.ReadOnly):
        return None
    try:
        planes = [np.frombuffer(frame.bits(i), np.uint8) for i in range(frame.planeCount())]
        lines = [frame.bytesPerLine(i) for i in range(frame.planeCount())]
        if kind == _Format.Format_Jpeg:
            return _of_image(QImage.fromData(planes[0].tobytes()))
        return convert(kind, planes, lines, width, height)
    finally:
        frame.unmap()


def convert(
    kind: QVideoFrameFormat.PixelFormat,
    planes: list[Plane],
    lines: list[int],
    width: int,
    height: int,
) -> Picture:
    # Odd sizes would need more care, and no camera has them.
    width, height = width // 2 * 2, height // 2 * 2

    def rows(plane: int, count: int, length: int) -> Plane:
        return planes[plane][: lines[plane] * count].reshape(count, lines[plane])[:, :length]

    if kind in (_Format.Format_YUYV, _Format.Format_UYVY):
        packed = rows(0, height, 2 * width)
        first = 0 if kind == _Format.Format_YUYV else 1
        light, color = packed[:, first::2], packed[:, 1 - first :: 2]
        return _to_rgb(light, color[:, 0::2], color[:, 1::2])
    light = rows(0, height, width)
    if kind == _Format.Format_NV12:
        color = rows(1, height // 2, width)
        return _to_rgb(
            light, *(part.repeat(2, axis=0) for part in (color[:, 0::2], color[:, 1::2]))
        )
    if kind in (_Format.Format_YUV420P, _Format.Format_YUV422P):
        step = 2 if kind == _Format.Format_YUV420P else 1
        blue, red = (rows(i, height // step, width // 2).repeat(step, axis=0) for i in (1, 2))
        return _to_rgb(light, blue, red)
    raise ValueError(f"unknown picture format {kind.name}")


def _to_rgb(light: Plane, blue: Plane, red: Plane) -> Picture:
    """`blue` and `red` have half as many columns as `light`."""
    y = (light.astype(np.float32) - 16) * 1.164
    u = blue.repeat(2, axis=1).astype(np.float32) - 128
    v = red.repeat(2, axis=1).astype(np.float32) - 128
    colors = np.stack((y + 1.596 * v, y - 0.392 * u - 0.813 * v, y + 2.017 * u), axis=-1)
    return np.asarray(np.clip(colors + 0.5, 0, 255), np.uint8)


def _of_image(image: QImage) -> Picture | None:
    image = image.convertToFormat(QImage.Format.Format_RGB888)
    if image.isNull():
        return None
    height, width = image.height(), image.width()
    rows = np.frombuffer(image.constBits(), np.uint8).reshape(height, image.bytesPerLine())
    return rows[:, : width * 3].reshape(height, width, 3).copy()
