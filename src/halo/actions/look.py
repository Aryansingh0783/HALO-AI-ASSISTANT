"""Seeing the screen: a picture of it goes to a model that understands pictures."""

from collections.abc import Callable
from typing import Any, Literal

from pydantic import Field

from halo.actions.desktop import is_off_limits
from halo.actions.registry import ActionResult, ToolParams, ToolSpec
from halo.actions.windows import OSBackend
from halo.brain.provider import LLMError, RequestCancelled
from halo.safety.policy import Refusal, RiskTier

# Takes a PNG picture and a question. Raises LLMError or RequestCancelled.
Look = Callable[[bytes, str], str]


class LookParams(ToolParams):
    question: str = Field(
        min_length=1, max_length=500, description="What to find out, as a full question."
    )
    part: Literal["screen", "window"] = Field(
        default="screen",
        description="window shows only the window in front, with more detail.",
    )


def look_at_screen_spec(backend: OSBackend, look: Look, *, stays_here: bool) -> ToolSpec[Any]:
    def require_nothing_private() -> None:
        if any(is_off_limits(window) and not window.minimized for window in backend.windows()):
            raise Refusal("a private browser window or password manager is open. Minimize it first")

    def run(params: LookParams) -> ActionResult:
        require_nothing_private()
        picture = backend.picture(backend.active_window(), whole_screen=params.part == "screen")
        # One could have opened before the picture was taken.
        require_nothing_private()
        try:
            seen = look(picture, params.question)
        except RequestCancelled:
            return ActionResult(ok=False, message="Cancelled.")
        except LLMError as exc:
            return ActionResult(ok=False, message=str(exc))
        # What is on the screen does not belong in the audit log.
        return ActionResult(ok=True, message="", private=seen)

    return ToolSpec(
        name="look_at_screen",
        description=(
            "See the screen as a picture and get an answer about it: what is shown, a photo, "
            "video, game, chart, error or layout. Use read_screen instead before you click."
        ),
        params=LookParams,
        # Only a picture that leaves this PC asks.
        tier=RiskTier.READ if stays_here else RiskTier.SENSITIVE,
        handler=run,
        unlogged=frozenset({"question"}),
        hides_request=True,
        outside_text=True,
    )
