from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from pydantic import Field, SecretStr, field_validator

import jarvis
from jarvis.actions.registry import ActionRegistry, ActionResult, ToolParams, ToolSpec
from jarvis.safety.approval import ApprovalRequest
from jarvis.safety.audit import AuditError, AuditLogger, AuditRecord
from jarvis.safety.policy import Decision, RiskTier, SafetyPolicy
from tests.conftest import FakeApprover, Rows


class App(ToolParams):
    app: str

    @field_validator("app")
    @classmethod
    def _normalize(cls, value: str) -> str:
        return value.strip().lower()


class Secret(ToolParams):
    value: SecretStr


class Hidden(ToolParams):
    app: str = Field(default="safe", exclude=True)


class FailingAudit(AuditLogger):
    """Fails on the given write, counted from 1."""

    def __init__(self, path: Path, fail_on: int) -> None:
        super().__init__(path)
        self._left = fail_on

    def write(self, record: AuditRecord) -> None:
        self._left -= 1
        if self._left == 0:
            raise AuditError("disk full")
        super().write(record)


class Harness:
    def __init__(self, audit_path: Path) -> None:
        self.approver = FakeApprover()
        self.audit = AuditLogger(audit_path)
        self.overrides = {"t": Decision.ASK}
        self.tier = RiskTier.LOW
        self.params: type[ToolParams] = App
        self.ran: list[Any] = []
        self.handler: Callable[[Any], ActionResult] = self._record

    def _record(self, params: Any) -> ActionResult:
        self.ran.append(params)
        return ActionResult(ok=True, message="done")

    def registry(self) -> ActionRegistry:
        spec = ToolSpec("t", "does things", self.params, self.tier, self.handler)
        return ActionRegistry([spec], SafetyPolicy(self.overrides), self.approver, self.audit)

    def execute(self, args: object, name: str = "t") -> ActionResult:
        return self.registry().execute(name, args, transcript="said")


@pytest.fixture
def harness(audit_path: Path) -> Harness:
    return Harness(audit_path)


def test_approved_call_runs_exactly_what_was_shown(harness: Harness, audit_rows: Rows) -> None:
    assert harness.execute({"app": " NotePad "}).ok
    assert harness.approver.requests == [
        ApprovalRequest(
            tool="t", description="does things", tier=RiskTier.LOW, args_json='{"app": "notepad"}'
        )
    ]
    assert harness.ran[0].model_dump() == {"app": "notepad"}
    intent, outcome = audit_rows()
    assert (intent["event"], outcome["event"]) == ("intent", "ok")
    assert intent["call_id"] == outcome["call_id"]
    for row in (intent, outcome):
        assert (row["args"], row["tier"]) == ({"app": "notepad"}, 1)
        assert (row["decision"], row["approval"]) == ("ask", "approved")


def test_allowed_call_runs_without_a_prompt(harness: Harness, audit_rows: Rows) -> None:
    harness.overrides = {}
    assert harness.execute({"app": "n"}).ok
    assert not harness.approver.requests
    assert [row["event"] for row in audit_rows()] == ["intent", "ok"]


@pytest.mark.parametrize(
    "answer", [False, None, 1, "yes", EOFError(), TimeoutError(), RuntimeError()]
)
def test_anything_but_true_denies(harness: Harness, audit_rows: Rows, answer: object) -> None:
    harness.approver.answer = answer
    result = harness.execute({"app": "n"})
    assert not result.ok and "Not approved" in result.message
    assert not harness.ran
    assert [row["event"] for row in audit_rows()] == ["denied"]


@pytest.mark.parametrize("answer", [True, False])
def test_every_tier_2_call_asks_again(harness: Harness, answer: bool) -> None:
    harness.tier, harness.overrides, harness.approver.answer = RiskTier.SENSITIVE, {}, answer
    registry = harness.registry()
    for _ in range(2):
        registry.execute("t", {"app": "n"}, transcript="said")
    assert len(harness.approver.requests) == 2


@pytest.mark.parametrize(
    ("params", "args"),
    [
        (App, {}),
        (App, {"app": 5}),
        (App, {"app": "n", "extra": 1}),
        (App, '{"app": "n"'),
        (App, None),
        (App, ["n"]),
        (Secret, {"value": "abc"}),
        (Hidden, {"app": "evil"}),
    ],
)
def test_malformed_arguments_never_reach_approval(
    harness: Harness, audit_rows: Rows, params: type[ToolParams], args: object
) -> None:
    harness.params = params
    result = harness.execute(args)
    assert not result.ok and result.message.startswith("Invalid arguments")
    assert "evil" not in result.message
    assert not harness.ran and not harness.approver.requests
    assert [row["event"] for row in audit_rows()] == ["invalid_args"]


def test_rejected_arguments_are_recorded(harness: Harness, audit_rows: Rows) -> None:
    harness.execute({"app": 5})
    (row,) = audit_rows()
    assert (row["args"], row["tier"], row["decision"]) == ({"app": 5}, 1, "ask")


def test_unsuccessful_action_is_recorded_as_failed(harness: Harness, audit_rows: Rows) -> None:
    harness.handler = lambda _: ActionResult(ok=False, message="no")
    assert not harness.execute({"app": "n"}).ok
    assert [row["event"] for row in audit_rows()] == ["intent", "failed"]


def test_unknown_tool_is_audited_without_its_text(harness: Harness, audit_rows: Rows) -> None:
    assert not harness.execute({"content": "dear diary", "n": 1}, name="append_file").ok
    assert not harness.execute("dear diary", name="shell").ok
    assert [(row["event"], row["tool"], row["args"]) for row in audit_rows()] == [
        ("unknown_tool", "append_file", {"content": "[10 characters]", "n": "[not logged]"}),
        ("unknown_tool", "shell", "[not logged]"),
    ]


@pytest.mark.parametrize(
    ("tier", "overrides"),
    [(RiskTier.FORBIDDEN, {}), (RiskTier.LOW, {"t": Decision.BLOCK})],
)
def test_blocked_tool_is_hidden_and_never_runs(
    harness: Harness, audit_rows: Rows, tier: RiskTier, overrides: dict[str, Decision]
) -> None:
    harness.tier, harness.overrides = tier, overrides
    assert harness.registry().schemas() == []
    assert not harness.execute({"app": "n"}).ok
    assert not harness.ran and not harness.approver.requests
    assert [row["event"] for row in audit_rows()] == ["blocked"]


def test_no_action_without_an_intent_record(harness: Harness, audit_path: Path) -> None:
    harness.audit = FailingAudit(audit_path, fail_on=1)
    with pytest.raises(AuditError):
        harness.execute({"app": "n"})
    assert not harness.ran


def test_unrecorded_denial_raises(harness: Harness, audit_path: Path) -> None:
    harness.audit = FailingAudit(audit_path, fail_on=1)
    harness.approver.answer = False
    with pytest.raises(AuditError):
        harness.execute({"app": "n"})


def test_lost_outcome_record_keeps_the_true_result(harness: Harness, audit_path: Path) -> None:
    harness.audit = FailingAudit(audit_path, fail_on=2)
    result = harness.execute({"app": "n"})
    assert result.ok and "could not be written" in result.message
    assert len(harness.ran) == 1


def test_handler_error_text_stays_out_of_the_reply(harness: Harness, audit_rows: Rows) -> None:
    def fail(_: Any) -> ActionResult:
        raise OSError("private path")

    harness.handler = fail
    result = harness.execute({"app": "n"})
    assert not result.ok and "private path" not in result.message
    assert audit_rows()[1]["event"] == "failed" and audit_rows()[1]["detail"] == "private path"


def test_interrupt_is_audited_and_propagates(harness: Harness, audit_rows: Rows) -> None:
    def interrupt(_: Any) -> ActionResult:
        raise KeyboardInterrupt

    harness.handler = interrupt
    with pytest.raises(KeyboardInterrupt):
        harness.execute({"app": "n"})
    harness.approver.answer = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        harness.execute({"app": "n"})
    assert [row["event"] for row in audit_rows()] == ["intent", "interrupted", "interrupted"]


def test_control_characters_cannot_spoof_the_prompt(harness: Harness) -> None:
    harness.execute({"app": "n\n\x1b[2K\u202e"})
    shown = harness.approver.requests[0].args_json
    assert shown.isascii() and shown.isprintable()


def test_duplicate_tool_is_rejected(harness: Harness) -> None:
    spec = ToolSpec("t", "d", App, RiskTier.LOW, harness.handler)
    with pytest.raises(ValueError, match="Duplicate"):
        ActionRegistry([spec, spec], SafetyPolicy(), harness.approver, harness.audit)


def test_only_the_registry_calls_handlers() -> None:
    root = Path(jarvis.__file__).parent
    callers = [p.name for p in root.rglob("*.py") if ".handler(" in p.read_text("utf-8")]
    assert callers == ["registry.py"]


@pytest.mark.parametrize("tier", [RiskTier.READ, RiskTier.SENSITIVE])
def test_cancelling_at_the_last_moment_runs_nothing(
    audit_path: Path, audit_rows: Rows, tier: RiskTier
) -> None:
    ran: list[object] = []

    def handler(params: ToolParams) -> ActionResult:
        ran.append(params)
        return ActionResult(ok=True, message="ran")

    spec = ToolSpec(name="t", description="d", params=ToolParams, tier=tier, handler=handler)
    registry = ActionRegistry(
        [spec], SafetyPolicy(), FakeApprover(), AuditLogger(audit_path), audit_path.exists
    )
    assert registry.execute("t", {}, transcript="").ok is False
    assert ran == []
    assert [row["event"] for row in audit_rows()] == ["intent", "interrupted"]


@pytest.mark.parametrize(
    "args", [{"app": "private", "ap": "private"}, {"app": ["private"]}, "private"]
)
def test_rejected_private_arguments_are_not_logged(audit_path: Path, args: object) -> None:
    spec = ToolSpec(
        "t", "d", App, RiskTier.LOW, lambda _: ActionResult(ok=True, message=""), frozenset({"app"})
    )
    registry = ActionRegistry([spec], SafetyPolicy(), FakeApprover(), AuditLogger(audit_path))
    assert not registry.execute("t", args, transcript="said").ok
    assert "private" not in audit_path.read_text("ascii")
