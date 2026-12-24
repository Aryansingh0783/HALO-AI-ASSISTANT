"""The text that a window shows, read by the text recognition that is part of Windows.

It is for programs that do not describe their controls. The picture stays in memory.
"""

import ctypes
import math
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import UUID

import numpy as np
import numpy.typing as npt
from pydantic import BaseModel

Picture = npt.NDArray[np.uint8]

# Methods by their place in each interface, after the six that all of them share.
_BUFFERS = (
    "Windows.Security.Cryptography.CryptographicBuffer",
    "320b7e22-3cb0-4cdf-8663-1d28910065eb",
)
_BITMAPS = (
    "Windows.Graphics.Imaging.SoftwareBitmap",
    "df0385db-672f-4a9d-806e-c2442f343e86",
)
_ENGINES = ("Windows.Media.Ocr.OcrEngine", "5bffa85a-3384-3540-9940-699120d428a8")
_GRAY8 = 62
_CREATE_BUFFER, _COPY_FROM_BUFFER, _CREATE_ENGINE, _MAX_SIDE = 9, 9, 10, 6
_RECOGNIZE, _STATUS, _RESULTS = 6, 7, 8
_LINES, _WORDS, _GET_AT, _SIZE, _BOUNDS, _TEXT = 6, 6, 6, 7, 6, 7
_ANGLE, _VALUE = 7, 6
_ASYNC_INFO = "00000036-0000-0000-c000-000000000046"
_STARTED, _COMPLETED = 0, 1
_POLL_S = 0.005
# Words further apart than this, compared with their height, belong to different buttons.
_GAP = 0.8
# Small text is recognised better when it is larger.
_SCALE = 2


class Text(BaseModel):
    """Words that stand together, in pixels from the corner of the picture."""

    text: str
    x: int
    y: int
    width: int
    height: int


class _Rect(ctypes.Structure):
    _fields_ = [(name, ctypes.c_float) for name in ("x", "y", "width", "height")]


def _check(code: int) -> None:
    if code < 0:
        raise OSError(f"text recognition failed: {code & 0xFFFFFFFF:#x}")


def _call(this: Any, place: int, *args: Any) -> None:
    """Call a method of a COM object by its place in the interface."""
    table = ctypes.cast(this, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    kinds = [type(arg) if isinstance(arg, ctypes._SimpleCData) else ctypes.c_void_p for arg in args]
    method = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *kinds)(table[place])
    _check(method(this, *args))


class _Objects:
    """Gets COM objects and releases them all at the end."""

    def __init__(self) -> None:
        self._library = ctypes.WinDLL("combase")
        self._held: list[Any] = []

    def get(self, this: Any, place: int, *args: Any) -> Any:
        found = ctypes.c_void_p()
        _call(this, place, *args, ctypes.byref(found))
        if not found:
            raise OSError("text recognition is not available for the languages of this PC")
        self._held.append(found)
        return found

    def factory(self, name: str, interface: str) -> Any:
        text, found = ctypes.c_void_p(), ctypes.c_void_p()
        _check(
            self._library.WindowsCreateString(
                ctypes.c_wchar_p(name), ctypes.c_uint32(len(name)), ctypes.byref(text)
            )
        )
        try:
            number = (ctypes.c_byte * 16).from_buffer_copy(UUID(interface).bytes_le)
            _check(self._library.RoGetActivationFactory(text, number, ctypes.byref(found)))
        finally:
            self._library.WindowsDeleteString(text)
        self._held.append(found)
        return found

    def cast(self, this: Any, interface: str) -> Any:
        number = (ctypes.c_byte * 16).from_buffer_copy(UUID(interface).bytes_le)
        return self.get(this, 0, number)

    def items(self, vector: Any) -> Iterator[Any]:
        count = ctypes.c_uint32()
        _call(vector, _SIZE, ctypes.byref(count))
        for index in range(count.value):
            yield self.get(vector, _GET_AT, ctypes.c_uint32(index))

    def angle(self, result: Any) -> float:
        found, degrees = ctypes.c_void_p(), ctypes.c_double()
        _call(result, _ANGLE, ctypes.byref(found))
        if found:
            self._held.append(found)
            _call(found, _VALUE, ctypes.byref(degrees))
        return degrees.value

    def text(self, this: Any, place: int) -> str:
        found = ctypes.c_void_p()
        _call(this, place, ctypes.byref(found))
        try:
            read = self._library.WindowsGetStringRawBuffer
            read.restype = ctypes.c_wchar_p
            return read(found, None) or ""
        finally:
            self._library.WindowsDeleteString(found)

    def release(self) -> None:
        for held in reversed(self._held):
            _call(held, 2)
        self._held = []


@contextmanager
def _objects() -> Iterator[_Objects]:
    objects = _Objects()
    try:
        yield objects
    finally:
        objects.release()


def join_words(words: list[Text]) -> list[Text]:
    """Join the words of one line, but keep neighbouring buttons apart."""
    joined: list[Text] = []
    for word in words:
        last = joined[-1] if joined else None
        if last and word.x - (last.x + last.width) <= _GAP * max(last.height, word.height):
            top = min(last.y, word.y)
            joined[-1] = Text(
                text=f"{last.text} {word.text}",
                x=last.x,
                y=top,
                width=word.x + word.width - last.x,
                height=max(last.y + last.height, word.y + word.height) - top,
            )
        else:
            joined.append(word)
    return joined


def turn_back(text: Text, angle: float, width: int, height: int) -> Text:
    """Return where the text really is in a picture of this size.

    Tilted artwork makes Windows straighten the whole picture by `angle` degrees around its middle.
    The places that it gives belong to that straightened picture.
    """
    turn = math.radians(angle)
    x = text.x + (text.width - width) / 2
    y = text.y + (text.height - height) / 2
    return text.model_copy(
        update={
            "x": round((width - text.width) / 2 + x * math.cos(turn) - y * math.sin(turn)),
            "y": round((height - text.height) / 2 + x * math.sin(turn) + y * math.cos(turn)),
        }
    )


def recognize(picture: Picture, deadline: float) -> list[Text]:
    """Return the text in a grey picture. Needs a thread that has COM started.

    Raises OSError if Windows cannot do it, and TimeoutError after `deadline`.
    """
    with _objects() as objects:
        engines = objects.factory(*_ENGINES)
        most = ctypes.c_uint32()
        _call(engines, _MAX_SIDE, ctypes.byref(most))
        scale = _SCALE if max(picture.shape) * _SCALE <= most.value else 1
        large = picture.repeat(scale, axis=0).repeat(scale, axis=1)
        height, width = large.shape
        if max(height, width) > most.value:
            raise OSError("the window is too large for text recognition")
        data = large.tobytes()
        buffer = objects.get(
            objects.factory(*_BUFFERS), _CREATE_BUFFER, ctypes.c_uint32(len(data)), data
        )
        bitmap = objects.get(
            objects.factory(*_BITMAPS),
            _COPY_FROM_BUFFER,
            buffer,
            ctypes.c_int32(_GRAY8),
            ctypes.c_int32(width),
            ctypes.c_int32(height),
        )
        job = objects.get(objects.get(engines, _CREATE_ENGINE), _RECOGNIZE, bitmap)
        info = objects.cast(job, _ASYNC_INFO)
        status = ctypes.c_int32()
        while True:
            _call(info, _STATUS, ctypes.byref(status))
            if status.value != _STARTED:
                break
            if time.monotonic() > deadline:
                raise TimeoutError("text recognition took too long")
            time.sleep(_POLL_S)
        if status.value != _COMPLETED:
            raise OSError("text recognition failed")
        found: list[Text] = []
        result = objects.get(job, _RESULTS)
        angle = objects.angle(result)
        for line in objects.items(objects.get(result, _LINES)):
            words = []
            for word in objects.items(objects.get(line, _WORDS)):
                box = _Rect()
                _call(word, _BOUNDS, ctypes.byref(box))
                words.append(
                    Text(
                        text=objects.text(word, _TEXT),
                        x=round(box.x / scale),
                        y=round(box.y / scale),
                        width=round(box.width / scale),
                        height=round(box.height / scale),
                    )
                )
            found += join_words(words)
        height, width = picture.shape
        return [turn_back(text, angle, width, height) for text in found]


def read_picture(left: int, top: int, picture: Picture, deadline: float) -> list[Text]:
    """Return the text in a picture of a window with this corner, in physical screen pixels."""
    return [
        text.model_copy(update={"x": text.x + left, "y": text.y + top})
        for text in recognize(picture, deadline)
    ]
