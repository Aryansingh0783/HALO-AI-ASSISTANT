"""Speaker volume and media keys."""

from collections.abc import Callable
from typing import Any, Literal

from pydantic import Field

from jarvis.actions.registry import ActionResult, ToolParams, ToolSpec
from jarvis.actions.system import NoParams
from jarvis.actions.windows import OSBackend
from jarvis.safety.policy import RiskTier


def _describe(backend: OSBackend) -> ActionResult:
    volume = backend.volume()
    return ActionResult(
        ok=True,
        message=f"The volume is {volume.percent}%{', but muted' if volume.muted else ''}.",
        data=volume.percent,
    )


def get_volume_spec(backend: OSBackend) -> ToolSpec[Any]:
    def run(_: NoParams) -> ActionResult:
        return _describe(backend)

    return ToolSpec(
        name="get_volume",
        description="Get the speaker volume and whether it is muted.",
        params=NoParams,
        tier=RiskTier.READ,
        handler=run,
    )


def set_volume_spec(backend: OSBackend) -> ToolSpec[Any]:
    class SetVolumeParams(ToolParams):
        percent: int = Field(ge=0, le=100)

    def run(params: SetVolumeParams) -> ActionResult:
        backend.set_volume(params.percent)
        return _describe(backend)

    return ToolSpec(
        name="set_volume",
        description="Set the speaker volume. To change it by some amount, read it first.",
        params=SetVolumeParams,
        tier=RiskTier.LOW,
        handler=run,
    )


def set_mute_spec(backend: OSBackend) -> ToolSpec[Any]:
    class SetMuteParams(ToolParams):
        muted: bool

    def run(params: SetMuteParams) -> ActionResult:
        backend.set_muted(params.muted)
        return _describe(backend)

    return ToolSpec(
        name="set_mute",
        description="Mute or unmute the speakers.",
        params=SetMuteParams,
        tier=RiskTier.LOW,
        handler=run,
    )


def press_media_key_spec(backend: OSBackend) -> ToolSpec[Any]:
    class PressMediaKeyParams(ToolParams):
        key: Literal["play", "pause", "next", "previous", "stop"]

    def run(params: PressMediaKeyParams) -> ActionResult:
        if params.key in {"play", "pause"}:
            # Windows has one key for both, which would start the music when asked to pause it.
            is_playing = backend.is_playing()
            if is_playing is (params.key == "play"):
                state = "Something is already playing." if is_playing else "Nothing is playing."
                return ActionResult(ok=True, message=state)
            backend.press_media_key("play_pause")
            return ActionResult(ok=True, message=f"Pressed {params.key}.")
        backend.press_media_key(params.key)
        # Windows does not report whether a player reacted.
        return ActionResult(ok=True, message=f"Pressed the {params.key} key.")

    return ToolSpec(
        name="press_media_key",
        description="Press a media key to pause, resume or skip what is already open. "
        "It cannot start something new.",
        params=PressMediaKeyParams,
        tier=RiskTier.LOW,
        handler=run,
    )


def set_speaking_speed_spec(
    speed: Callable[[], float], change_speed: Callable[[float], None]
) -> ToolSpec[Any]:
    class SpeakingSpeedParams(ToolParams):
        change: Literal["slower", "faster", "normal"]
        percent: int = Field(default=10, ge=1, le=50, description="How much slower or faster.")

    def run(params: SpeakingSpeedParams) -> ActionResult:
        step = {"slower": -params.percent, "faster": params.percent, "normal": 0}[params.change]
        old = 1.0 if params.change == "normal" else speed()
        new = min(2.0, max(0.5, round(old + step / 100, 2)))
        try:
            change_speed(new)
        except (OSError, ValueError):
            return ActionResult(ok=False, message="The speaking speed could not be changed.")
        return ActionResult(ok=True, message=f"Speaking at {new:.0%} speed now.")

    return ToolSpec(
        name="set_speaking_speed",
        description="Make your own voice speak slower, faster or at normal speed.",
        params=SpeakingSpeedParams,
        tier=RiskTier.LOW,
        handler=run,
    )
