"""Tool specs and the only code path that runs a handler."""

import json
import re
from collections.abc import Callable, Iterable, Mapping, Set
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

from jarvis.safety.approval import ApprovalProvider, ApprovalRequest, ApprovalTimeout
from jarvis.safety.audit import AuditError, AuditLogger, AuditRecord, Event
from jarvis.safety.policy import Decision, Refusal, RiskTier, SafetyPolicy

# Meant for the model, so it is left out of what the user hears.
NO_RETRY = " Do not retry unless the user asks again."


class ToolParams(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ActionResult(BaseModel):
    """`message` is spoken and written to the audit log. `data` only goes to the model."""

    ok: bool
    message: str
    data: JsonValue = None
    # Said after `message`, but not written to the audit log, such as what a reminder is about.
    private: str = ""
    # The arguments were refused, so nothing ran.
    invalid: bool = False


def _mask(args: object, shown: Set[str] = frozenset()) -> object:
    """Replace the arguments that are not in `shown` by their length."""
    if not isinstance(args, Mapping):
        return "[not logged]"
    return {
        key: value
        if key in shown
        else (f"[{len(value)} characters]" if isinstance(value, str) else "[not logged]")
        for key, value in args.items()
    }


@dataclass(frozen=True, slots=True)
class ToolSpec[P: ToolParams]:
    name: str
    description: str
    params: type[P]
    tier: RiskTier
    handler: Callable[[P], ActionResult]
    # Arguments that hold the user's own text. Approval shows them, the audit log only their length.
    unlogged: frozenset[str] = frozenset()
    # Shown on the approval card: what cannot be undone afterwards.
    irreversible: str = ""
    # Whether the result holds text that someone else may have written, such as a window title.
    outside_text: bool = False
    # Whether it needs approval once the model has read such text.
    asks_after_outside_text: bool = True
    # With full control, where nothing asks: words of which the user must have said one, or the
    # model may not do this. Small models sometimes close a program that nobody mentioned.
    asked_with: re.Pattern[str] | None = None

    # Whether the audit log holds only the length of the request, because it repeats such text.
    hides_request: bool = False
    # Whether the model may use it. The others are for the pages and for fixed commands.
    for_model: bool = True

    def loggable(self, args: object) -> object:
        if not self.unlogged:
            return args
        return _mask(args, self.params.model_fields.keys() - self.unlogged)


class ToolSchema(BaseModel):
    name: str
    description: str
    input_schema: dict[str, Any]


def _canonical[P: ToolParams](model: type[P], raw: object) -> tuple[P, str]:
    """Return the arguments rebuilt from the exact JSON that approval displays."""
    parsed = model.model_validate(raw)
    args_json = json.dumps(parsed.model_dump(mode="json"))
    rebuilt = model.model_validate_json(args_json)
    if rebuilt != parsed:
        raise ValueError("arguments do not survive a JSON round trip")
    return rebuilt, args_json


def _explain(exc: Exception) -> str:
    if not isinstance(exc, ValidationError):
        return type(exc).__name__
    errors = exc.errors(include_input=False, include_url=False, include_context=False)
    return "; ".join(f"{'.'.join(map(str, e['loc'])) or 'arguments'}: {e['msg']}" for e in errors)


_ANSWER_WORDS = 3


class ActionRegistry:
    def __init__(
        self,
        specs: Iterable[ToolSpec[Any]],
        policy: SafetyPolicy,
        approver: ApprovalProvider,
        audit: AuditLogger,
        cancelled: Callable[[], bool] = lambda: False,
    ) -> None:
        self._specs: dict[str, ToolSpec[Any]] = {}
        for spec in specs:
            if spec.name in self._specs:
                raise ValueError(f"Duplicate tool: {spec.name}")
            self._specs[spec.name] = spec
        policy.check((spec.name, spec.tier) for spec in self._specs.values())
        self._policy = policy
        self._approver = approver
        self._audit = audit
        self._cancelled = cancelled
        self._tainted = False
        # None until the caller says where a request begins.
        self._refused: set[tuple[str, str]] | None = None
        self._request = ""
        self._followed = True

    def new_request(self, text: str = "", *, answers: bool = False) -> None:
        """Let the model ask again for what the user refused in the last request.

        `answers` says that the text answers a question, so it belongs to what was said before.
        """
        self._refused = set()
        # A short text such as "yes" can belong to it too, but only to the one right before it.
        is_short = len(text.split()) <= _ANSWER_WORDS
        follows = answers or (is_short and not self._followed)
        self._request = f"{self._request} {text}"[-1000:] if follows else text
        self._followed = follows

    def new_conversation(self) -> None:
        """Call this only when the model can no longer see any earlier tool result."""
        self._tainted = False

    @property
    def full_control(self) -> bool:
        return self._policy.full_control and not self._policy.read_only

    def set_read_only(self, read_only: bool) -> None:
        """Block every action that changes something, or allow the usual ones again."""
        self._policy.read_only = read_only

    def offers(self, name: str) -> bool:
        return name in self._specs

    def saw_outside_text(self) -> None:
        """The model now sees earlier text that someone else may have written."""
        self._tainted = True

    def schemas(self) -> list[ToolSchema]:
        return [
            ToolSchema(
                name=spec.name,
                description=spec.description,
                input_schema=spec.params.model_json_schema(),
            )
            for _, spec in sorted(self._specs.items())
            if spec.for_model and self._policy.decide(spec.name, spec.tier) is not Decision.BLOCK
        ]

    def execute(
        self, name: str, raw_args: object, *, transcript: str, from_model: bool = True
    ) -> ActionResult:
        """Run one tool call. Raises AuditError, without running it, if it cannot be recorded.

        `from_model` is False only for fixed commands that the user gave word for word.
        """
        spec = self._specs.get(name)
        record = AuditRecord(
            call_id=uuid4().hex,
            event="intent",
            tool=name,
            transcript=(
                f"[{len(transcript)} characters]" if spec and spec.hides_request else transcript
            ),
            args=spec.loggable(raw_args) if spec else _mask(raw_args),
        )
        if spec is None or (from_model and not spec.for_model):
            return self._finish(record, "unknown_tool", "Unknown tool.")

        tainted = self._tainted and from_model and spec.asks_after_outside_text
        decision = self._policy.decide(spec.name, spec.tier, tainted=tainted)
        record = record.model_copy(update={"tier": spec.tier, "decision": decision})
        if decision is Decision.BLOCK:
            reason = "Blocked by safety policy."
            if self._policy.read_only and spec.tier is not RiskTier.FORBIDDEN:
                reason = "Blocked, because Jarvis is set to read only."
            return self._finish(record, "blocked", reason)
        # Set before anything can fail, because an error message can hold such text too.
        self._tainted |= spec.outside_text

        try:
            params, args_json = _canonical(spec.params, raw_args)
        except Exception as exc:
            result = self._finish(record, "invalid_args", f"Invalid arguments: {_explain(exc)}")
            return result.model_copy(update={"invalid": True})
        if (
            from_model
            and self._policy.full_control
            and spec.asked_with
            and not spec.asked_with.search(f"{self._request} {transcript}")
        ):
            return self._finish(record, "denied", "Not run: the user did not ask for this.")
        if from_model and self._refused and (name, args_json) in self._refused:
            return self._finish(
                record, "denied", "Not run: the user already said no to exactly this."
            )

        approval = "not_required"
        if decision is not Decision.ALLOW:
            request = ApprovalRequest(
                tool=spec.name,
                description=spec.description,
                tier=spec.tier,
                args_json=args_json,
                irreversible=spec.irreversible,
            )
            try:
                approval = "approved" if self._approver.request(request) is True else "denied"
            except ApprovalTimeout:
                approval = "timed_out"
            except Exception as exc:
                approval = f"error:{type(exc).__name__}"
            except BaseException:
                self._finish(record, "interrupted", "Interrupted during approval.")
                raise
        record = record.model_copy(
            update={"args": spec.loggable(json.loads(args_json)), "approval": approval}
        )
        if approval not in {"approved", "not_required"}:
            reason = "Not approved in time." if approval == "timed_out" else "Not approved."
            result = self._finish(record, "denied", reason + NO_RETRY)
            if self._refused is not None:
                self._refused.add((name, args_json))
            return result

        self._audit.write(record)
        # Checked last, because the user may have cancelled during approval or the write.
        if self._cancelled():
            return self._finish(record, "interrupted", "Cancelled before it ran.")
        try:
            result = spec.handler(params)
        except Refusal as exc:
            return self._finish_ran(record, "failed", ActionResult(ok=False, message=str(exc)))
        except Exception as exc:
            failure = ActionResult(ok=False, message=f"{spec.name} failed: {type(exc).__name__}")
            return self._finish_ran(record, "failed", failure, str(exc))
        except BaseException:
            interruption = ActionResult(ok=False, message="Interrupted while running.")
            self._finish_ran(record, "interrupted", interruption)
            raise
        return self._finish_ran(record, "ok" if result.ok else "failed", result)

    def _finish(self, record: AuditRecord, event: Event, message: str) -> ActionResult:
        self._audit.write(record.model_copy(update={"event": event, "detail": message}))
        return ActionResult(ok=False, message=message)

    def _finish_ran(
        self, record: AuditRecord, event: Event, result: ActionResult, detail: str | None = None
    ) -> ActionResult:
        update = {"event": event, "detail": detail or result.message}
        try:
            self._audit.write(record.model_copy(update=update))
        except AuditError:
            # The action already happened, so report its true result or the model may repeat it.
            warning = " (Warning: this outcome could not be written to the audit log.)"
            return result.model_copy(update={"message": result.message + warning})
        return result
