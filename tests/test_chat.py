import io
import os
from collections.abc import Callable, Iterable
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from halo import cli, credentials
from halo.actions import windows
from halo.actions.system import get_time_spec
from halo.actions.windows import WindowsBackend
from halo.brain import anthropic_provider, ollama_provider
from halo.brain.fast_path import Assistant
from halo.brain.provider import LLMError
from halo.safety import approval
from halo.safety.audit import AuditError
from halo.store import Store
from tests.conftest import FakeApprover, FakeBackend, Rows


def _lines(lines: Iterable[str | BaseException]) -> Callable[[str], str]:
    source = iter(lines)

    def read(_: str) -> str:
        line = next(source, EOFError())
        if isinstance(line, BaseException):
            raise line
        return line

    return read


class StubRouter(Assistant):
    def __init__(self, *outcomes: str | BaseException) -> None:
        self.outcomes = list(outcomes)
        self.asked: list[str] = []
        self.resets = 0

    def ask(self, text: str) -> str:
        self.asked.append(text)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    def reset(self) -> None:
        self.resets += 1


@pytest.mark.usefixtures("opening_asks")
@pytest.mark.parametrize(
    ("approved", "launches", "events", "reply"),
    [
        (True, 1, ["intent", "ok"], "Opening notepad."),
        (False, 0, ["denied"], "Not approved."),
    ],
)
def test_open_notepad_end_to_end(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    audit_rows: Rows,
    approved: bool,
    launches: int,
    events: list[str],
    reply: str,
) -> None:
    launched: list[str] = []
    monkeypatch.setenv("HALO_ALLOWED_APPS", '{"notepad": "C:/distinct/n.exe"}')
    monkeypatch.setattr(WindowsBackend, "launch", lambda self, path: launched.append(path))
    monkeypatch.setattr(approval, "CliApprovalProvider", lambda: FakeApprover(approved))
    monkeypatch.setattr("builtins.input", _lines(["open notepad", "exit"]))
    assert cli.main(["chat", "--mock"]) == 0
    assert launched == [r"C:\distinct\n.exe"] * launches
    assert [row["event"] for row in audit_rows()] == events
    assert reply in capsys.readouterr().out


def test_configured_key_never_reaches_the_audit_log(
    monkeypatch: pytest.MonkeyPatch, audit_path: Path
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "plain-configured-key")
    monkeypatch.setattr("builtins.input", _lines(["time plain-configured-key"]))
    assert cli.main(["chat", "--mock"]) == 0
    log = audit_path.read_text("ascii")
    assert "[redacted]" in log and "plain-configured-key" not in log


def test_the_saved_key_is_used_unless_the_environment_has_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keys: list[str] = []

    def client(key: str) -> object:
        keys.append(key)
        raise ValueError("no network in tests")

    monkeypatch.setenv("HALO_LLM_PROVIDER", "anthropic")
    credentials.save_api_key("saved-key-1234")
    monkeypatch.setattr(anthropic_provider, "build_client", client)
    assert cli.main(["chat"]) == 1
    monkeypatch.setenv("ANTHROPIC_API_KEY", "environment-key")
    assert cli.main(["chat"]) == 1
    assert keys == ["saved-key-1234", "environment-key"]


def test_undecodable_redirected_input_is_replaced(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = io.BytesIO("say \u201chi\u201d".encode())
    stdin = io.TextIOWrapper(raw, encoding="cp1252", errors="surrogateescape")
    monkeypatch.setattr("sys.stdin", stdin)
    cli.main([])
    assert stdin.read().encode("utf-8")


def test_block_from_the_environment_reaches_the_registry(
    monkeypatch: pytest.MonkeyPatch, audit_rows: Rows
) -> None:
    approver = FakeApprover()
    monkeypatch.setenv("HALO_TOOL_OVERRIDES", '{"open_app": "block"}')
    monkeypatch.setattr(WindowsBackend, "launch", FakeBackend.launch)
    monkeypatch.setattr(approval, "CliApprovalProvider", lambda: approver)
    monkeypatch.setattr("builtins.input", _lines(["open notepad"]))
    assert cli.main(["chat", "--mock"]) == 0
    assert not approver.requests
    assert [row["event"] for row in audit_rows()] == ["blocked"]


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        ("ANTHROPIC_AUTH_TOKEN", "token-for-another-tool", "No Anthropic API key"),
        ("HALO_TOOL_OVERRIDES", '{"open_ap": "block"}', "unknown tool"),
        ("HALO_ALLOWED_APPS", "not json", "allowed_apps"),
    ],
)
def test_unusable_setup_exits_with_a_reason(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    name: str,
    value: str,
    message: str,
) -> None:
    monkeypatch.setenv("HALO_LLM_PROVIDER", "anthropic")
    monkeypatch.setenv(name, value)
    if "TOKEN" not in name:
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    assert cli.main(["chat"]) == 1
    assert message in capsys.readouterr().err


def test_repl_commands_do_not_reach_the_model() -> None:
    router = StubRouter()
    assert cli._repl(router, _lines(["", "  ", "/new", "EXIT"])) == 0
    assert router.asked == [] and router.resets == 1


@pytest.mark.parametrize("end", [EOFError(), KeyboardInterrupt()])
def test_repl_ends_cleanly(end: BaseException) -> None:
    assert cli._repl(StubRouter(), _lines([end])) == 0


def test_repl_survives_cancel_and_model_errors(capsys: pytest.CaptureFixture[str]) -> None:
    router = StubRouter(KeyboardInterrupt(), LLMError("offline"), "Hello.")
    assert cli._repl(router, _lines(["a", "b", "c"])) == 0
    output = capsys.readouterr()
    assert "Cancelled." in output.out and "Hello." in output.out and "offline" in output.err


def test_repl_stops_when_actions_cannot_be_recorded(capsys: pytest.CaptureFixture[str]) -> None:
    router = StubRouter(AuditError("disk full"), "unreachable")
    assert cli._repl(router, _lines(["a", "b"])) == 1
    assert router.asked == ["a"] and "disk full" in capsys.readouterr().err


def test_model_text_cannot_control_the_terminal(capsys: pytest.CaptureFixture[str]) -> None:
    cli._repl(StubRouter("a\x1b[2J\rb\u202ec\nd"), _lines(["x"]))
    assert "a[2Jbc\nd" in capsys.readouterr().out


def test_tests_do_not_touch_the_project_data_folder(audit_path: Path) -> None:
    from halo.config import PROJECT_ROOT, Settings

    assert Settings().audit_path == audit_path
    assert PROJECT_ROOT not in audit_path.parents


def test_the_local_model_is_used_without_reading_the_saved_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[str] = []

    class Local:
        def __init__(self, model: str, **_: object) -> None:
            calls.append(model)

        def preload(self, *_: object) -> None:
            calls.append("preload")

        def complete(self, **_: object) -> object:
            raise LLMError("Ollama is not running.")

        def close(self) -> None:
            calls.append("close")

    monkeypatch.setattr(ollama_provider, "OllamaProvider", Local)
    monkeypatch.setattr(credentials, "_vault", lambda: pytest.fail("the key was read"))
    monkeypatch.setattr(anthropic_provider, "build_client", lambda _: pytest.fail("not local"))
    monkeypatch.setattr("builtins.input", _lines(["hello", "exit"]))
    assert cli.main(["chat"]) == 0
    assert calls == ["qwen3:8b", "qwen3-vl:4b-instruct", "preload", "close", "close"]
    assert "Ollama is not running." in capsys.readouterr().err


def test_the_local_model_gets_its_settings_and_can_be_stopped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    given: list[dict[str, object]] = []

    def local(model: str, **options: object) -> object:
        given.append({"model": model, **options})
        return SimpleNamespace(preload=lambda *_: None, close=lambda: None)

    def stop() -> bool:
        return False

    monkeypatch.setattr(ollama_provider, "OllamaProvider", local)
    monkeypatch.setenv("HALO_OLLAMA_KEEP_MINUTES", "7")
    assistant = cli._build_router(mock=False, cancelled=stop)
    assert given == [
        {"model": "qwen3:8b", "keep_loaded_minutes": 7, "cancelled": stop},
        # Looks at the screen, and makes room again soon.
        {"model": "qwen3-vl:4b-instruct", "keep_loaded_minutes": 2, "cancelled": stop},
    ]
    assert assistant._router._max_context_tokens == ollama_provider.MAX_CONVERSATION_TOKENS


def test_the_key_of_the_chosen_service_never_reaches_the_audit_log(
    monkeypatch: pytest.MonkeyPatch, audit_path: Path
) -> None:
    credentials.save_key("openai", "plain-openai-key")
    monkeypatch.setenv("HALO_LLM_PROVIDER", "openai")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "plain-anthropic-key")
    registry = cli._build_router(mock=False, extra_secrets=["plain-firecrawl-key"])._registry
    keys = "plain-openai-key plain-anthropic-key plain-firecrawl-key"
    registry.execute("get_time", {}, transcript=keys)
    log = audit_path.read_text("ascii")
    assert log.count("[redacted]") >= 2 and "plain-" not in log


def test_no_key_is_left_for_the_apps_that_halo_opens(monkeypatch: pytest.MonkeyPatch) -> None:
    names = ["OPENAI_API_KEY", "FIRECRAWL_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"]
    for name in names:
        monkeypatch.setenv(name, "x")
    cli._build_router(mock=True)
    assert not set(names) & os.environ.keys()


def test_a_server_on_this_pc_gets_the_smaller_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HALO_LLM_PROVIDER", "local_server")
    monkeypatch.setenv("HALO_LOCAL_SERVER_MODEL", "some-model")
    assistant = cli._build_router(mock=False)
    assert assistant._router._max_context_tokens == ollama_provider.MAX_CONVERSATION_TOKENS


def test_read_only_blocks_every_change(
    monkeypatch: pytest.MonkeyPatch, backend: FakeBackend, audit_rows: Rows
) -> None:
    monkeypatch.setenv("HALO_READ_ONLY", "true")
    monkeypatch.setattr(windows, "WindowsBackend", lambda: backend)
    assistant = cli._build_router(mock=True)
    assert "read only" in assistant.ask("volume 30")
    assert "40%" in assistant.ask("volume")
    assert backend.effects == [] and audit_rows()[0]["event"] == "blocked"


def test_the_memory_and_further_tools_are_offered(tmp_path: Path) -> None:
    store = Store(tmp_path / "notes.sqlite")
    names = {tool["name"] for tool in cli._build_router(mock=True)._router.tools}
    assert not {"save_memory", "recall_memory"} & names
    extra = replace(get_time_spec(FakeBackend()), name="more")
    assistant = cli._build_router(mock=True, store=store, extra=[extra])
    names = {tool["name"] for tool in assistant._router.tools}
    assert {"save_memory", "recall_memory", "more"} <= names
    store.close()
