"""Notes that Jarvis keeps on this PC when the user asks for it."""

from typing import Any

from pydantic import Field, JsonValue, field_validator

from jarvis.actions.registry import ActionResult, ToolParams, ToolSpec
from jarvis.actions.text import plain_text
from jarvis.safety.audit import contains_secret
from jarvis.safety.policy import RiskTier
from jarvis.store import MAX_NOTE, Store

# The local model gets at most 5,000 characters of a tool result.
_MAX_RECALL = 3_500


def save_memory_spec(store: Store) -> ToolSpec[Any]:
    class SaveMemoryParams(ToolParams):
        text: str = Field(
            min_length=1, max_length=MAX_NOTE, description="The fact, as one full sentence."
        )

        @field_validator("text")
        @classmethod
        def _require_text(cls, value: str) -> str:
            text = plain_text(value).strip()
            if not text or len(text.encode()) > MAX_NOTE:
                raise ValueError("must hold some text, and at most 4 KB")
            return text

    def run(params: SaveMemoryParams) -> ActionResult:
        if contains_secret(params.text):
            return ActionResult(
                ok=False, message="Not saved, as it seems to hold a password or key."
            )
        store.save_note(params.text)
        return ActionResult(ok=True, message="Saved to memory.")

    return ToolSpec(
        name="save_memory",
        description=(
            "Remember a fact for later conversations. Use it only when the user asks you to "
            "remember something."
        ),
        params=SaveMemoryParams,
        tier=RiskTier.LOW,
        handler=run,
        unlogged=frozenset({"text"}),
        hides_request=True,
    )


def edit_memory_spec(store: Store) -> ToolSpec[Any]:
    """Only for the Memory page, like the next one. The model is never offered them."""

    class EditMemoryParams(ToolParams):
        note: int = Field(ge=1)
        text: str = Field(min_length=1, max_length=MAX_NOTE)

        @field_validator("text")
        @classmethod
        def _check(cls, value: str) -> str:
            return plain_text(value).strip()

    def run(params: EditMemoryParams) -> ActionResult:
        if contains_secret(params.text):
            return ActionResult(
                ok=False, message="Not saved, as it seems to hold a password or key."
            )
        try:
            found = store.edit_note(params.note, params.text)
        except ValueError as exc:
            return ActionResult(ok=False, message=str(exc))
        return ActionResult(ok=found, message="Changed." if found else "Memory not found")

    return ToolSpec(
        name="edit_memory",
        description="Change one note.",
        params=EditMemoryParams,
        tier=RiskTier.LOW,
        handler=run,
        unlogged=frozenset({"text"}),
        for_model=False,
    )


def forget_memory_spec(store: Store) -> ToolSpec[Any]:
    class ForgetMemoryParams(ToolParams):
        note: int = Field(ge=1)

    def run(params: ForgetMemoryParams) -> ActionResult:
        if not store.remove_note(params.note):
            return ActionResult(ok=False, message="Memory not found")
        return ActionResult(ok=True, message="Removed from memory.")

    return ToolSpec(
        name="forget_memory",
        description="Remove one note.",
        params=ForgetMemoryParams,
        tier=RiskTier.LOW,
        handler=run,
        irreversible="The note cannot be brought back.",
        for_model=False,
    )


def recall_memory_spec(store: Store) -> ToolSpec[Any]:
    class RecallMemoryParams(ToolParams):
        query: str = Field(
            default="", max_length=200, description="Words to look for. Empty for the newest notes."
        )

    def run(params: RecallMemoryParams) -> ActionResult:
        notes: list[JsonValue] = []
        room = _MAX_RECALL
        for note in store.find_notes(params.query)[:12]:
            body = note["body"][:room]
            notes.append({"saved": note["at"][:10], "note": body})
            room -= len(body)
            if room <= 0:
                break
        if not notes:
            return ActionResult(ok=True, message="There is no matching note.")
        # The notes go into `data`, which is not written to the audit log.
        return ActionResult(
            ok=True,
            message=f"Found {len(notes)} saved note{'s' * (len(notes) != 1)}.",
            data=notes,
        )

    return ToolSpec(
        name="recall_memory",
        description="Look up what the user asked you to remember earlier.",
        params=RecallMemoryParams,
        tier=RiskTier.READ,
        handler=run,
        unlogged=frozenset({"query"}),
        hides_request=True,
        # A note can hold text from a web page or another program.
        outside_text=True,
    )
