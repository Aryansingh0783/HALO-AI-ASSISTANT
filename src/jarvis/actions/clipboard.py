"""Reading and writing clipboard text."""

from typing import Any

from pydantic import Field, field_validator

from jarvis.actions.registry import ActionResult, ToolParams, ToolSpec
from jarvis.actions.system import NoParams
from jarvis.actions.text import plain_text
from jarvis.actions.windows import OSBackend
from jarvis.safety.audit import contains_secret
from jarvis.safety.policy import RiskTier

_MAX_READ = 4000


def read_clipboard_spec(backend: OSBackend, *, model_is_local: bool) -> ToolSpec[Any]:
    def run(_: NoParams) -> ActionResult:
        # Password managers mark what they copy.
        if backend.is_clipboard_private() or contains_secret(text := backend.read_clipboard()):
            return ActionResult(
                ok=False, message="Not read, as the clipboard seems to hold a password or key."
            )
        if not text:
            return ActionResult(ok=True, message="There is no text on the clipboard.")
        cut = f", of which these are the first {_MAX_READ}" if len(text) > _MAX_READ else ""
        # The text goes into `data`, which is not written to the audit log.
        return ActionResult(
            ok=True,
            message=f"The clipboard holds {len(text)} characters{cut}.",
            data=text[:_MAX_READ],
        )

    return ToolSpec(
        name="read_clipboard",
        description="Read the text on the clipboard. It is then sent to the AI model.",
        params=NoParams,
        tier=RiskTier.SENSITIVE,
        handler=run,
        subject=lambda _: "",
        outside_text=True,
        irreversible=(
            "" if model_is_local else "The text leaves this PC and cannot be taken back."
        ),
    )


def write_clipboard_spec(backend: OSBackend) -> ToolSpec[Any]:
    class WriteClipboardParams(ToolParams):
        text: str = Field(min_length=1, max_length=4000)

        @field_validator("text")
        @classmethod
        def _require_text(cls, value: str) -> str:
            return plain_text(value)

    def run(params: WriteClipboardParams) -> ActionResult:
        backend.write_clipboard(params.text)
        return ActionResult(ok=True, message=f"Copied {len(params.text)} characters.")

    return ToolSpec(
        name="write_clipboard",
        description="Put text on the clipboard, replacing what is there.",
        params=WriteClipboardParams,
        tier=RiskTier.LOW,
        handler=run,
        subject=lambda params: params.text,
        named_by="most words",
        irreversible="What is on the clipboard now is lost.",
        unlogged=frozenset({"text"}),
    )
