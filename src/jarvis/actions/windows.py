"""Windows access used by tools, behind an interface that tests can fake."""

import os
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Protocol

import psutil
from pydantic import BaseModel

from jarvis.config import system_directory

_GB = 1024**3


class BatteryStatus(BaseModel):
    percent: float
    plugged_in: bool | None


class SystemStatus(BaseModel):
    cpu_percent: float
    memory_percent: float
    memory_available_gb: float
    disk_percent: float
    disk_free_gb: float
    battery: BatteryStatus | None


class OSBackend(Protocol):
    def now(self) -> datetime: ...

    def system_status(self) -> SystemStatus: ...

    def launch(self, executable: str) -> None:
        """Start the program, or raise OSError."""


class WindowsBackend:
    def now(self) -> datetime:
        return datetime.now().astimezone()

    def system_status(self) -> SystemStatus:
        memory = psutil.virtual_memory()
        disk = psutil.disk_usage(system_directory().anchor)
        battery = psutil.sensors_battery()
        return SystemStatus(
            # Without an interval, the first reading is a meaningless 0.
            cpu_percent=psutil.cpu_percent(interval=0.2),
            memory_percent=memory.percent,
            memory_available_gb=memory.available / _GB,
            disk_percent=disk.percent,
            disk_free_gb=disk.free / _GB,
            battery=battery
            and BatteryStatus(percent=battery.percent, plugged_in=battery.power_plugged),
        )

    def launch(self, executable: str) -> None:
        # Naming the executable explicitly prevents any PATH or current-directory search.
        subprocess.Popen(  # noqa: S603
            [executable],
            executable=executable,
            cwd=Path.home(),
            env={k: v for k, v in os.environ.items() if not k.upper().startswith("ANTHROPIC_")},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
        )
