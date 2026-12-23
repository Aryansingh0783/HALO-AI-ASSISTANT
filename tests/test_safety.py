import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from jarvis.safety import approval
from jarvis.safety.approval import ApprovalRequest, CliApprovalProvider, cancellable_input
from jarvis.safety.audit import (
    REDACTED,
    AuditError,
    AuditLogger,
    AuditRecord,
    contains_secret,
    redact_words,
)
from jarvis.safety.policy import Decision, PolicyConfigError, RiskTier, SafetyPolicy
from tests.conftest import FakeConsole

STRICTNESS = [Decision.ALLOW, Decision.ASK, Decision.BLOCK]
REQUEST = ApprovalRequest(
    tool="open_app", description="Opens an app.", tier=RiskTier.LOW, args_json='{"a": 1}'
)


def _record(transcript: str = "x", args: object = None) -> AuditRecord:
    return AuditRecord(call_id="1", event="ok", tool="t", transcript=transcript, args=args)


def _written(path: Path, record: AuditRecord, secrets: tuple[str, ...] = ()) -> dict[str, object]:
    AuditLogger(path, secrets).write(record)
    row: dict[str, object] = json.loads(path.read_text("ascii"))
    return row


@pytest.mark.parametrize(
    ("tier", "expected"),
    [
        (RiskTier.READ, Decision.ALLOW),
        (RiskTier.LOW, Decision.ALLOW),
        (RiskTier.SENSITIVE, Decision.ASK),
        (RiskTier.FORBIDDEN, Decision.BLOCK),
    ],
)
def test_tier_defaults(tier: RiskTier, expected: Decision) -> None:
    assert SafetyPolicy().decide("t", tier) is expected


@pytest.mark.parametrize("tier", RiskTier)
@pytest.mark.parametrize("override", Decision)
def test_override_is_never_looser_than_tier(tier: RiskTier, override: Decision) -> None:
    default = SafetyPolicy().decide("t", tier)
    decided = SafetyPolicy({"t": override}).decide("t", tier)
    assert STRICTNESS.index(decided) == max(STRICTNESS.index(default), STRICTNESS.index(override))


def test_plain_string_override_becomes_a_decision() -> None:
    policy = SafetyPolicy({"t": "block"})  # type: ignore[dict-item]
    assert policy.decide("t", RiskTier.LOW) is Decision.BLOCK


@pytest.mark.parametrize(
    ("overrides", "tier"),
    [
        ({"typo": Decision.BLOCK}, RiskTier.LOW),
        ({"t": Decision.ALLOW}, RiskTier.SENSITIVE),
        ({"t": Decision.ASK}, RiskTier.FORBIDDEN),
    ],
)
def test_unusable_override_is_rejected(overrides: dict[str, Decision], tier: RiskTier) -> None:
    with pytest.raises(PolicyConfigError):
        SafetyPolicy(overrides).check([("t", tier)])


@pytest.mark.parametrize(
    ("answer", "approved"),
    [("y", True), (" YES ", True), ("", False), ("n", False), ("yeah", False)],
)
def test_cli_approval_needs_an_explicit_yes(
    answer: str, approved: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    provider = CliApprovalProvider(lambda _: answer, lambda: True, lambda: None)
    assert provider.request(REQUEST) is approved
    shown = capsys.readouterr().out
    assert all(part in shown for part in ("open_app", "tier 1", "Opens an app.", '{"a": 1}'))


def test_cli_approval_denies_without_a_terminal() -> None:
    provider = CliApprovalProvider(lambda _: "y", lambda: False, lambda: None)
    assert provider.request(REQUEST) is False


def test_cli_approval_discards_typeahead_before_reading() -> None:
    typed = ["y"]
    provider = CliApprovalProvider(
        lambda _: typed.pop() if typed else "", lambda: True, typed.clear
    )
    assert provider.request(REQUEST) is False


@pytest.mark.parametrize("tty", [True, False])
@pytest.mark.parametrize("pasted", ["y\ry", "\xe0y", "y\0y"])
def test_cli_approval_defaults_guard_the_console(
    monkeypatch: pytest.MonkeyPatch, tty: bool, pasted: str
) -> None:
    console = FakeConsole(pasted)
    waiting: list[bool] = []

    def read(_: str) -> str:
        waiting.append(bool(console.keys or console._half))
        return "y"

    monkeypatch.setattr("sys.stdin", SimpleNamespace(isatty=lambda: tty, fileno=lambda: 0))
    monkeypatch.setattr(approval, "_is_console", lambda _: True)
    monkeypatch.setattr(approval, "msvcrt", console)
    assert CliApprovalProvider(read).request(REQUEST) is tty
    assert waiting == ([False] if tty else [])


def test_the_null_device_is_not_someone_who_can_approve(monkeypatch: pytest.MonkeyPatch) -> None:
    with open("NUL") as null:
        assert null.isatty()
        monkeypatch.setattr("sys.stdin", null)
        assert CliApprovalProvider(lambda _: pytest.fail("asked")).request(REQUEST) is False


@pytest.mark.parametrize(
    ("text", "leak"),
    [
        ("sk-ant-api03-abcdefghijklmnop1234", "abcdefghijklmnop"),
        ("my password is swordfish and more", "swordfish"),
        ("my password is: hunter2", "hunter2"),
        ('{"password": "hunter2"}', "hunter2"),
        ("passphrase: correct horse battery", "battery"),
        ("token=abc123", "abc123"),
        ("Authorization: Bearer abc.def", "abc.def"),
        ("https://user:pw99@host/x", "pw99"),
        ("ghp_" + "a" * 30, "aaaaaa"),
        ("the value is configured-secret", "configured-secret"),
        ("db_password=hunter2", "hunter2"),
        ("client_secret: abc123", "abc123"),
        ("AWS_SECRET_ACCESS_KEY=wJalrXUtn", "wJalrXUtn"),
        ('{"clientSecret": "abc9"}', "abc9"),
        ("AKIAABCDEFGHIJKLMNOP", "ABCDEFGHIJKLMNOP"),
        ("github_pat_" + "a" * 30, "aaaaaa"),
        ("glpat-" + "a" * 20, "aaaaaa"),
        ("sk_" + "live_" + "a" * 24, "aaaaaa"),
        ("xoxb-" + "1" * 12, "111111"),
        ("AIza" + "a" * 35, "aaaaaa"),
        ("pwd=hunter2", "hunter2"),
        ("-----BEGIN PGP PRIVATE KEY BLOCK-----\nlQOY", "lQOY"),
        ("eyJhbGci.eyJzdWIi.c2lnbmF0", "c2lnbmF0"),
        ("session-eyJhbGci.eyJzdWIi.c2lnbmF0", "c2lnbmF0"),
        ("my api key is abc123", "abc123"),
        ("rk_" + "live_" + "a" * 24, "aaaaaa"),
        ("gho_" + "a" * 30, "aaaaaa"),
        ("xoxp-" + "1" * 12, "111111"),
        (
            "-----BEGIN RSA PRIVATE KEY-----\nMIIEow\n-----END RSA PRIVATE KEY-----",
            "MIIEow",
        ),
    ],
)
def test_secrets_are_redacted(tmp_path: Path, text: str, leak: str) -> None:
    row = _written(tmp_path / "a.jsonl", _record(text, {"k": [text]}), ("configured-secret",))
    assert leak not in json.dumps(row)
    assert REDACTED in str(row["transcript"])
    assert contains_secret(text) or "configured-secret" in text


@pytest.mark.parametrize(
    "key",
    ["api_key", "password", "Passwd", "pwd", "passphrase", "secret", "token", "authorization"]
    + ["credential", "cookie"],
)
def test_values_under_secret_keys_are_redacted(tmp_path: Path, key: str) -> None:
    row = _written(tmp_path / "a.jsonl", _record(args={key: "plain", "app": "notepad"}))
    assert row["args"] == {key: REDACTED, "app": "notepad"}


def test_crafted_text_does_not_stall_the_secret_search() -> None:
    start = time.perf_counter()
    assert not contains_secret("eyJ-" * 25_000)
    assert time.perf_counter() - start < 1


def test_ordinary_text_is_kept_and_long_text_is_marked(tmp_path: Path) -> None:
    text = "the secretary says the tokenizer is broken, open notepad"
    assert _written(tmp_path / "a.jsonl", _record(text))["transcript"] == text
    row = _written(tmp_path / "b.jsonl", _record("x" * 501))
    assert row["transcript"] == "x" * 500 + "[truncated]"


def test_secret_is_redacted_before_the_text_is_cut(tmp_path: Path) -> None:
    row = _written(tmp_path / "a.jsonl", _record("x" * 495 + "configured"), ("configured",))
    assert "conf" not in str(row["transcript"])


def test_secret_inside_a_key_is_redacted(tmp_path: Path) -> None:
    record = _record(args={"token=configured": 2})
    assert "configured" not in str(_written(tmp_path / "a.jsonl", record, ("configured",)))


def test_torn_line_and_concurrent_writes_keep_rows_intact(tmp_path: Path) -> None:
    path = tmp_path / "a.jsonl"
    path.write_bytes(b'{"torn')
    logger = AuditLogger(path)

    def write() -> None:
        for _ in range(10):
            logger.write(_record())

    threads = [threading.Thread(target=write) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    lines = path.read_text("ascii").splitlines()
    assert lines[0] == '{"torn'
    assert [json.loads(line)["event"] for line in lines[1:]] == ["ok"] * 40


def test_listeners_get_only_what_was_written_and_redacted(tmp_path: Path) -> None:
    seen: list[AuditRecord] = []
    record = AuditRecord(call_id="1", event="ok", tool="t", transcript="my key is hunter2hunter2")
    AuditLogger(tmp_path / "log.jsonl", ["hunter2hunter2"], seen.append).write(record)
    (tmp_path / "file").write_text("")
    with pytest.raises(AuditError):
        AuditLogger(tmp_path / "file" / "log.jsonl", on_write=seen.append).write(record)
    assert len(seen) == 1 and "hunter2" not in seen[0].model_dump_json()


def test_unwritable_log_raises(tmp_path: Path) -> None:
    (tmp_path / "file").write_text("not a folder")
    with pytest.raises(AuditError):
        AuditLogger(tmp_path / "file" / "a.jsonl").write(_record())


@pytest.mark.parametrize(
    ("keys", "answer"),
    [
        ("y\r", "y"),
        ("no\by\r", "ny"),
        ("\b\by\n", "y"),
        ("\xe0Hy\r", "y"),
        ("\0Cy\r", "y"),
        ("\xe0y\r", ""),
        ("\r", ""),
        ("y", ""),
        ("", ""),
    ],
)
def test_cancellable_input(monkeypatch: pytest.MonkeyPatch, keys: str, answer: str) -> None:
    cancelled = threading.Event()
    monkeypatch.setattr(approval, "msvcrt", FakeConsole(keys, cancelled.set))
    assert cancellable_input(cancelled.is_set)("? ") == answer


def test_a_lone_accented_letter_does_not_block_the_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    cancelled = threading.Event()
    monkeypatch.setattr(approval, "msvcrt", FakeConsole("\xe0", cancelled.set))
    assert cancellable_input(cancelled.is_set)("? ") == ""


def test_cancelling_during_the_final_key_press_denies(monkeypatch: pytest.MonkeyPatch) -> None:
    console = FakeConsole("y\r")
    monkeypatch.setattr(approval, "msvcrt", console)
    assert cancellable_input(lambda: not console.keys)("? ") == ""


def test_ctrl_c_at_the_approval_prompt_interrupts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(approval, "msvcrt", FakeConsole("y\x03"))
    with pytest.raises(KeyboardInterrupt):
        cancellable_input(lambda: False)("? ")


@pytest.mark.parametrize("tier", list(RiskTier))
@pytest.mark.parametrize("override", [None, Decision.ALLOW, Decision.ASK])
def test_read_only_blocks_everything_that_changes_something(
    tier: RiskTier, override: Decision | None
) -> None:
    policy = SafetyPolicy({} if override is None else {"t": override}, read_only=True)
    decided = policy.decide("t", tier)
    if tier is RiskTier.READ:
        assert decided is (override or Decision.ALLOW)
    else:
        assert decided is Decision.BLOCK


@pytest.mark.parametrize(
    "text",
    [
        "Your password is never sent to Jarvis. Then press Next and restart the PC in 5 minutes.",
        "The secret is to rest the dough for 2 hours before you bake it.",
        'api_key = os.environ["OPENAI_KEY_1"]',
        "token = tokens[0]",
        "def login(user, password: str) -> bool:  # version 2",
        "Tokens: 512 used today, 3000 left",
    ],
)
def test_sentences_and_code_stay_whole_in_a_chat(text: str) -> None:
    assert redact_words(text) == text


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        ("My password is hunter2-abc and it works", "My password is [redacted] and it works"),
        ('password="s3cret!word"', 'password="[redacted]'),
        ("use sk-ant-api03-" + "a" * 30 + " here", "use [redacted] here"),
        ("the saved one, abcXYZ, too", "the saved one, [redacted], too"),
    ],
)
def test_only_the_secret_word_goes_from_a_chat(text: str, kept: str) -> None:
    assert redact_words(text, ["abcXYZ"]) == kept


def test_crafted_text_does_not_stall_the_chat_search() -> None:
    start = time.monotonic()
    for text in ("password:" * 20_000, "password is " * 20_000, "token" + "_" * 200_000):
        redact_words(text)
    assert time.monotonic() - start < 5
