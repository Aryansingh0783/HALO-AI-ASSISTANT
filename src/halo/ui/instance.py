"""Lets only one Halo run for each data folder, and passes orders to it."""

import hashlib
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Literal

import psutil
from PySide6.QtCore import QLockFile, QObject, Slot
from PySide6.QtNetwork import QLocalServer, QLocalSocket

Order = Literal["show", "quit"]
_WAIT_MS = 2000
_MAX_ORDER = 16


def _name(data_dir: Path) -> str:
    folder = str(data_dir.resolve()).casefold().encode()
    return f"Halo-{hashlib.sha256(folder).hexdigest()[:16]}"


def _lock(data_dir: Path) -> QLockFile:
    data_dir.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(data_dir / "halo.lock"))
    # It then belongs to the other Halo for as long as that runs, however long that is.
    lock.setStaleLockTime(0)
    return lock


def send(data_dir: Path, order: Order) -> bool:
    """Return whether a running Halo got the order."""
    socket = QLocalSocket()
    socket.connectToServer(_name(data_dir))
    if not socket.waitForConnected(_WAIT_MS):
        return False
    socket.write(order.encode())
    sent = socket.waitForBytesWritten(_WAIT_MS)
    socket.waitForReadyRead(_WAIT_MS)
    socket.abort()
    return sent


def quit_running(data_dir: Path, wait_s: float = 45) -> bool:
    """Ask a running Halo to quit. Return whether none runs any more."""
    deadline = time.monotonic() + wait_s
    if not data_dir.is_dir():
        return True
    lock = _lock(data_dir)
    pid = 0
    while not lock.tryLock(100):
        # Read here, because the lock of one that crashed can name a number in use again.
        pid = int(str(lock.getLockInfo()[0])) or pid
        if time.monotonic() > deadline:
            return False
        send(data_dir, "quit")
        time.sleep(0.3)
    lock.unlock()
    # Its files are free only once the process has ended.
    try:
        if pid and pid != os.getpid():
            psutil.Process(pid).wait(max(0.1, deadline - time.monotonic()))
    except psutil.NoSuchProcess:
        return True
    except psutil.TimeoutExpired:
        return False
    return True


class Instance(QObject):
    """The one that runs. Other programs of the same user can only show or end it."""

    def __init__(self, data_dir: Path) -> None:
        super().__init__()
        self._data_dir = data_dir
        self._lock = _lock(data_dir)
        self._server = QLocalServer(self)
        self._server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self._server.newConnection.connect(self._on_connection)
        self._orders: dict[bytes, Callable[[], object]] = {}

    def claim(self) -> bool:
        """Return False if Halo already runs. It is then shown."""
        if not self._lock.tryLock(100):
            send(self._data_dir, "show")
            return False
        self._server.listen(_name(self._data_dir))
        return True

    def on(self, order: Order, act: Callable[[], object]) -> None:
        self._orders[order.encode()] = act

    def release(self) -> None:
        self._server.close()
        self._lock.unlock()

    @Slot()
    def _on_connection(self) -> None:
        while (socket := self._server.nextPendingConnection()) is not None:
            socket.disconnected.connect(socket.deleteLater)
            socket.readyRead.connect(self._on_order)
            if socket.bytesAvailable():
                self._read(socket)

    @Slot()
    def _on_order(self) -> None:
        socket = self.sender()
        if isinstance(socket, QLocalSocket):
            self._read(socket)

    def _read(self, socket: QLocalSocket) -> None:
        act = self._orders.get(bytes(socket.read(_MAX_ORDER).data()))
        socket.write(b"ok")
        socket.flush()
        if act is not None:
            act()
