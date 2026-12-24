"""Tool specs and the only code path that runs a handler."""

import json
import re
from collections import deque
from collections.abc import Callable, Iterable, Mapping, Set
from dataclasses import dataclass
from typing import Any, Literal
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
    # With full control: whether this call is asked about each time, because it is final.
    is_final: Callable[[P], bool] = lambda _: False
    # With full control: what the call is about. After outside text it runs without asking only if
    # the user named that. "" means that it can do no harm, None that it always asks then.
    subject: Callable[[P], str | None] = lambda _: None
    # How the user must have named it: one word of it, most of its words, or its web address.
    named_by: Literal["a word", "most words", "the site"] = "a word"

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


_RECENT_REQUESTS = 3
_WORD = re.compile(r"[^\W_]{3,}")
# Words that name nothing in particular.
_COMMON = frozenset(
    re.split(
        " ",
        "the and for you your can could would will this that with from into have what please just"
        " open close window app file page click press exe com www",
    )
)


_SECOND_LEVEL = frozenset({"ac", "co", "com", "edu", "gov", "net", "org"})
# Anybody can get a name on these.
_SHARED_HOSTS = frozenset(
    re.split(
        " ",
        "github.io gitlab.io vercel.app netlify.app pages.dev workers.dev web.app firebaseapp.com"
        " blogspot.com wordpress.com herokuapp.com glitch.me surge.sh replit.app onrender.com",
    )
)
# A shorter name could be part of any other word.
_MIN_JOINED = 5


def _words(text: str) -> set[str]:
    return set(_WORD.findall(text.casefold())) - _COMMON


def _site(host: str) -> tuple[str, str]:
    """Return the name that the owner of a site registered, and an ending that must be named too.

    "mail.google.com" gives "google" and "", because nobody says the usual endings.
    """
    parts = host.casefold().split(".")
    if len(parts) < 2:
        return host, ""
    if ".".join(parts[-2:]) in _SHARED_HOSTS and len(parts) > 2:
        return parts[-3], parts[-2]
    ending = parts[-1]
    if len(parts) > 2 and len(ending) == 2 and parts[-2] in _SECOND_LEVEL:
        parts.pop()
    return parts[-2], "" if len(ending) == 2 or ending in _SECOND_LEVEL else ending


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
        self._requests: deque[str] = deque(maxlen=_RECENT_REQUESTS)
        # None until the caller says where a request begins.
        self._refused: set[tuple[str, str]] | None = None

    def new_request(self, text: str) -> None:
        """Let the model ask again for what the user refused in the last request."""
        self._refused = set()
        self._requests.append(text)

    def new_conversation(self) -> None:
        """Call this only when the model can no longer see any earlier tool result."""
        self._tainted = False
        self._requests.clear()

    def set_read_only(self, read_only: bool) -> None:
        """Block every action that changes something, or allow the usual ones again."""
        self._policy.read_only = read_only

    def offers(self, name: str) -> bool:
        return name in self._specs

    def _is_named(self, spec: ToolSpec[Any], params: Any) -> bool:
        """Whether the user's own words name what this call is about."""
        subject = spec.subject(params)
        if subject is None:
            return False
        said = " ".join(self._requests)
        if not subject:
            return True
        if spec.named_by == "the site":
            site, ending = _site(subject)
            site = site.replace("-", "")
            # "WhatsApp" is often heard as "what's app".
            joined = re.sub(r"[\W_]+", "", said.casefold())
            heard = len(site) >= _MIN_JOINED and site in joined
            spoken = re.findall(r"[^\W_]+", said.casefold())
            return (heard or site in spoken) and (not ending or ending in spoken)
        about = _words(subject)
        named = about & _words(said)
        if spec.named_by == "most words":
            return len(named) * 2 > len(about)
        return bool(named)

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
            if self._policy.decide(spec.name, spec.tier) is not Decision.BLOCK
        ]

    def execute(
        self, name: str, raw_args: object, *, transcript: str, from_model: bool = True
    ) -> ActionResult:
        """Run one tool call. Raises AuditError, without running it, if it cannot be recorded.

        `from_model` is False only for fixed commands that the user gave word for word.
        """
        if not self._requests or self._requests[-1] != transcript:
            self._requests.append(transcript)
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
        if self._policy.full_control:
            asks = tainted and not self._is_named(spec, params)
            decision = self._policy.decide(
                spec.name, spec.tier, tainted=asks, final=spec.is_final(params)
            )
            record = record.model_copy(update={"decision": decision})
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
