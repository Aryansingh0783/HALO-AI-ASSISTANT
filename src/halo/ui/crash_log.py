"""Writes unexpected errors to a file, because the installed program has no console."""

import logging
import sys
import threading
import traceback
from logging.handlers import RotatingFileHandler
from pathlib import Path
from types import TracebackType

_MAX_BYTES = 500_000
_logger = logging.getLogger("halo.crash")


def _describe(kind: type[BaseException], trace: TracebackType | None) -> str:
    """Leave out the message of the error, which can hold what the user said or typed."""
    places = traceback.extract_tb(trace)
    where = "".join(f"\n  {place.filename}:{place.lineno} {place.name}" for place in places)
    return f"{kind.__module__}.{kind.__qualname__}{where}"


def log_crashes(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        folder / "halo.log", maxBytes=_MAX_BYTES, backupCount=2, encoding="utf-8", delay=True
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    for old in _logger.handlers[:]:
        _logger.removeHandler(old)
        old.close()
    _logger.addHandler(handler)
    _logger.propagate = False
    show, show_thread = sys.excepthook, threading.excepthook

    def on_error(
        kind: type[BaseException], error: BaseException, trace: TracebackType | None
    ) -> None:
        _logger.error("%s", _describe(kind, trace))
        if sys.stderr is not None:
            show(kind, error, trace)

    def on_thread_error(args: threading.ExceptHookArgs) -> None:
        _logger.error("%s", _describe(args.exc_type, args.exc_traceback))
        if sys.stderr is not None:
            show_thread(args)

    sys.excepthook, threading.excepthook = on_error, on_thread_error
