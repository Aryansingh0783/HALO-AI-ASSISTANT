"""Waiting for a model in a way that the user can stop."""

from collections.abc import Callable
from concurrent.futures import Future, wait
from threading import Thread

from jarvis.brain.provider import RequestCancelled


def interruptible[T](call: Callable[[], T], cancelled: Callable[[], bool]) -> T:
    """Run a blocking call so that it can be stopped, as Windows cannot interrupt a socket read.

    An interrupted call finishes in the background and its result is dropped.
    """
    future: Future[T] = Future()

    def run() -> None:
        try:
            future.set_result(call())
        except BaseException as exc:
            future.set_exception(exc)

    Thread(target=run, daemon=True).start()
    while not wait([future], timeout=0.05).done:
        if cancelled():
            raise RequestCancelled
    return future.result()
