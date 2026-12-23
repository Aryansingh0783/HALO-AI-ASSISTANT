"""Launching allowlisted apps."""

from collections.abc import Mapping
from typing import Any

from pydantic import Field, field_validator

from jarvis.actions.registry import ActionResult, ToolParams, ToolSpec
from jarvis.actions.windows import OSBackend
from jarvis.config import normalize_alias
from jarvis.safety.policy import RiskTier


def open_app_spec(backend: OSBackend, allowed_apps: Mapping[str, str]) -> ToolSpec[Any]:
    choices = ", ".join(sorted(allowed_apps)) or "none"

    class OpenAppParams(ToolParams):
        name: str = Field(max_length=64, description=f"One of: {choices}")

        # Checked during validation so that an unlisted app never reaches approval.
        @field_validator("name")
        @classmethod
        def _require_allowed(cls, value: str) -> str:
            alias = normalize_alias(value)
            if alias not in allowed_apps:
                raise ValueError(f"not an allowed app; allowed apps: {choices}")
            return alias

    def run(params: OpenAppParams) -> ActionResult:
        try:
            backend.launch(allowed_apps[params.name])
        except OSError as exc:
            code = exc.winerror or exc.errno
            return ActionResult(
                ok=False, message=f"Windows could not start {params.name} (error {code})."
            )
        # A launched stub can hand over to another process, so a window is not guaranteed.
        return ActionResult(ok=True, message=f"Asked Windows to start {params.name}.")

    return ToolSpec(
        name="open_app",
        description=f"Open an app on this PC. Allowed apps: {choices}.",
        params=OpenAppParams,
        tier=RiskTier.LOW,
        handler=run,
    )
