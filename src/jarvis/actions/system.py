"""Time, system status, lock, sleep, restart and shutdown."""

import re
from collections.abc import Callable
from typing import Any

from jarvis.actions.registry import ActionResult, ToolParams, ToolSpec
from jarvis.actions.windows import OSBackend
from jarvis.safety.policy import RiskTier

_LOCKING = re.compile(r"\b(?:lock\w*|secure|(?:sign|log)\b.*\b(?:out|off))\b", re.I)
_SLEEPING = re.compile(r"\b(?:sleep|standby|stand by|suspend|hibernate|nap)\b", re.I)
_ENDING = re.compile(
    r"\b(?:re-?start\w*|re-?boot\w*|shut\w*|(?:turn|switch|power)\b.*\boff|power(?:ing)? down)\b",
    re.I,
)


class NoParams(ToolParams):
    pass


def get_time_spec(backend: OSBackend) -> ToolSpec[Any]:
    def run(_: NoParams) -> ActionResult:
        now = backend.now()
        return ActionResult(ok=True, message=f"{now:%A} {now.day} {now:%B %Y}, {now:%H:%M}")

    return ToolSpec(
        name="get_time",
        description="Get the current local date and time.",
        params=NoParams,
        tier=RiskTier.READ,
        handler=run,
    )


def get_system_status_spec(backend: OSBackend) -> ToolSpec[Any]:
    def run(_: NoParams) -> ActionResult:
        status = backend.system_status()
        if status.battery is None:
            battery = "No battery detected."
        else:
            power = {True: ", plugged in", False: ", on battery power", None: ""}
            battery = f"Battery {status.battery.percent:.0f}%{power[status.battery.plugged_in]}."
        return ActionResult(
            ok=True,
            message=(
                f"CPU {status.cpu_percent:.0f}% busy. "
                f"Memory {status.memory_percent:.0f}% used, "
                f"{status.memory_available_gb:.1f} GB available. "
                f"System disk {status.disk_percent:.0f}% used, "
                f"{status.disk_free_gb:.1f} GB free. {battery}"
            ),
        )

    return ToolSpec(
        name="get_system_status",
        description="Get CPU, memory, system disk and battery status of this PC.",
        params=NoParams,
        tier=RiskTier.READ,
        handler=run,
    )


def lock_pc_spec(backend: OSBackend) -> ToolSpec[Any]:
    def run(_: NoParams) -> ActionResult:
        backend.lock()
        return ActionResult(ok=True, message="Asked Windows to lock the PC.")

    return ToolSpec(
        name="lock_pc",
        description="Lock the PC, so that signing in is needed to use it.",
        params=NoParams,
        tier=RiskTier.SENSITIVE,
        handler=run,
        asked_with=_LOCKING,
    )


def sleep_pc_spec(backend: OSBackend) -> ToolSpec[Any]:
    def run(_: NoParams) -> ActionResult:
        backend.sleep()
        return ActionResult(ok=True, message="Asked Windows to put the PC to sleep.")

    return ToolSpec(
        name="sleep_pc",
        description="Put the PC to sleep.",
        params=NoParams,
        tier=RiskTier.SENSITIVE,
        handler=run,
        asked_with=_SLEEPING,
    )


def _end_session_spec(
    name: str, description: str, message: str, end: Callable[[], None]
) -> ToolSpec[Any]:
    def run(_: NoParams) -> ActionResult:
        end()
        return ActionResult(ok=True, message=message)

    return ToolSpec(
        name=name,
        description=description,
        params=NoParams,
        tier=RiskTier.SENSITIVE,
        handler=run,
        asked_with=_ENDING,
        irreversible="All programs are closed. Save your work first.",
    )


def restart_pc_spec(backend: OSBackend) -> ToolSpec[Any]:
    return _end_session_spec(
        "restart_pc", "Restart the PC.", "Asked Windows to restart the PC.", backend.restart
    )


def shut_down_pc_spec(backend: OSBackend) -> ToolSpec[Any]:
    return _end_session_spec(
        "shut_down_pc", "Shut down the PC.", "Asked Windows to shut down the PC.", backend.shut_down
    )
