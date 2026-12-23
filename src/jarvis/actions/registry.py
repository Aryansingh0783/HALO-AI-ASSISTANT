"""Tool specs and the only code path that runs a handler."""

import json
from collections.abc import Callable, Iterable, Mapping, Set
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

from jarvis.safety.approval import ApprovalProvider, ApprovalRequest, ApprovalTimeout
from jarvis.safety.audit import AuditError, AuditLogger, AuditRecord, Event
from jarvis.safety.policy import Decision, Refusal, RiskTier, SafetyPolicy


class ToolParams(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ActionResult(BaseModel):
    """`message` is spoken and written to the audit log. `data` only goes to the model."""

    ok: bool
    message: str
    data: JsonValue = None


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

    def schemas(self) -> list[ToolSchema]:
        return [
            ToolSchema(
                name=spec.name,
                description=spec.description,
                input_schema=spec.params.model_json_schema(),
            )
            for _, spec in sorted(self._specs.items())
            if self._policy.decide(spec.name, spec.tier) is not Decision.BLOCK
        ]

    def execute(self, name: str, raw_args: object, *, transcript: str) -> ActionResult:
        """Run one tool call. Raises AuditError, without running it, if it cannot be recorded."""
        spec = self._specs.get(name)
        record = AuditRecord(
            call_id=uuid4().hex,
            event="intent",
            tool=name,
            transcript=transcript,
            args=spec.loggable(raw_args) if spec else _mask(raw_args),
        )
        if spec is None:
            return self._finish(record, "unknown_tool", "Unknown tool.")

        decision = self._policy.decide(spec.name, spec.tier)
        record = record.model_copy(update={"tier": spec.tier, "decision": decision})
        if decision is Decision.BLOCK:
            return self._finish(record, "blocked", "Blocked by safety policy.")

        try:
            params, args_json = _canonical(spec.params, raw_args)
        except Exception as exc:
            return self._finish(record, "invalid_args", f"Invalid arguments: {_explain(exc)}")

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
            return self._finish(
                record, "denied", f"{reason} Do not retry unless the user asks again."
            )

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
