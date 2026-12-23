"""Speaker volume and media keys."""

from typing import Any

from pydantic import Field

from jarvis.actions.registry import ActionResult, ToolParams, ToolSpec
from jarvis.actions.system import NoParams
from jarvis.actions.windows import MediaKey, OSBackend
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
        key: MediaKey

    def run(params: PressMediaKeyParams) -> ActionResult:
        backend.press_media_key(params.key)
        # Windows does not report whether a player reacted.
        return ActionResult(ok=True, message=f"Pressed the {params.key.replace('_', '/')} key.")

    return ToolSpec(
        name="press_media_key",
        description="Press a media key to control the music or video that is playing.",
        params=PressMediaKeyParams,
        tier=RiskTier.LOW,
        handler=run,
    )
