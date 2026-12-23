"""The policy matrix: which tools exist, and what each one may do without being asked."""

import json
from pathlib import Path
from typing import Any

import pytest

from jarvis.actions.catalog import OPTIONAL_TOOLS, build_specs
from jarvis.actions.registry import ActionRegistry
from jarvis.brain.mock import MockLLM
from jarvis.config import PROJECT_ROOT, Settings
from jarvis.safety.audit import AuditLogger
from jarvis.safety.policy import Decision, PolicyConfigError, RiskTier, SafetyPolicy
from jarvis.store import Store
from jarvis.ui.web.panels import code_spec, export_spec, model_tools, windows_settings_spec
from tests.conftest import NOTEPAD, FakeApprover, FakeBackend, Rows

ALLOW, ASK = Decision.ALLOW, Decision.ASK
MATRIX: dict[str, tuple[int, Decision]] = {
    "get_time": (0, ALLOW),
    "get_system_status": (0, ALLOW),
    "get_volume": (0, ALLOW),
    "list_windows": (0, ALLOW),
    "list_apps": (0, ALLOW),
    "open_app": (1, ALLOW),
    "open_url": (1, ASK),
    "open_file": (1, ALLOW),
    "search_files": (1, ALLOW),
    "set_volume": (1, ALLOW),
    "set_mute": (1, ALLOW),
    "press_media_key": (1, ALLOW),
    "focus_window": (1, ALLOW),
    "minimize_window": (1, ALLOW),
    "take_screenshot": (1, ALLOW),
    "write_clipboard": (1, ALLOW),
    "type_text": (2, ASK),
    "close_app": (2, ASK),
    "create_file": (2, ASK),
    "rename_file": (2, ASK),
    "read_clipboard": (2, ASK),
    "lock_pc": (2, ASK),
    "sleep_pc": (2, ASK),
    "restart_pc": (2, ASK),
    "shut_down_pc": (2, ASK),
}
SCREEN = {
    "read_screen": (0, ALLOW),
    "scroll_window": (1, ALLOW),
    "press_shortcut": (1, ALLOW),
    "press_changing_shortcut": (2, ASK),
    "click_control": (2, ASK),
    "fill_control": (2, ASK),
}
ARGUMENTS: dict[str, dict[str, Any]] = {
    "open_app": {"name": "notepad"},
    "open_url": {"url": "https://example.com"},
    "open_file": {"path": "note.txt"},
    "search_files": {"name": "note"},
    "set_volume": {"percent": 30},
    "set_mute": {"muted": True},
    "press_media_key": {"key": "next"},
    "focus_window": {"window": "notepad"},
    "minimize_window": {"window": "notepad"},
    "write_clipboard": {"text": "hi"},
    "type_text": {"window": "notepad", "text": "hi"},
    "close_app": {"window": "notepad"},
    "create_file": {"path": "new.txt"},
    "rename_file": {"path": "note.txt", "new_name": "renamed.txt"},
}


@pytest.fixture
def approver() -> FakeApprover:
    return FakeApprover()


@pytest.fixture
def workspace() -> Path:
    folder = Settings().workspace_dir
    folder.mkdir(parents=True)
    (folder / "note.txt").write_text("x")
    return folder


@pytest.fixture
def registry(
    backend: FakeBackend, approver: FakeApprover, audit_path: Path, workspace: Path
) -> ActionRegistry:
    settings = Settings()
    return ActionRegistry(
        build_specs(backend, settings, lambda: False),
        SafetyPolicy(settings.tool_overrides),
        approver,
        AuditLogger(audit_path),
    )


def test_every_tool_has_its_tier_and_default(backend: FakeBackend) -> None:
    settings = Settings()
    policy = SafetyPolicy(settings.tool_overrides)
    specs = build_specs(backend, settings, lambda: False)
    actual = {s.name: (int(s.tier), policy.decide(s.name, s.tier)) for s in specs}
    assert actual == MATRIX
    assert not any(spec.tier is RiskTier.FORBIDDEN for spec in specs)


def test_screen_tools_exist_only_when_switched_on(backend: FakeBackend) -> None:
    settings = Settings().model_copy(update={"read_screen": True})
    policy = SafetyPolicy(settings.tool_overrides)
    specs = build_specs(backend, settings, lambda: False)
    actual = {s.name: (int(s.tier), policy.decide(s.name, s.tier)) for s in specs}
    assert actual == MATRIX | SCREEN
    assert {s.name for s in specs if s.outside_text} >= SCREEN.keys()


def test_memory_tools_exist_only_with_a_store(backend: FakeBackend, tmp_path: Path) -> None:
    store = Store(tmp_path / "store.db")
    specs = build_specs(backend, Settings(), lambda: False, store=store)
    assert len({s.name for s in specs} - MATRIX.keys()) == 2
    store.close()


@pytest.mark.parametrize("tool", [name for name, (tier, _) in SCREEN.items() if tier == 2])
def test_using_a_control_cannot_be_allowed_without_asking(
    backend: FakeBackend, audit_path: Path, tool: str
) -> None:
    settings = Settings().model_copy(update={"read_screen": True})
    specs = build_specs(backend, settings, lambda: False)
    with pytest.raises(PolicyConfigError, match="looser"):
        ActionRegistry(specs, SafetyPolicy({tool: ALLOW}), FakeApprover(), AuditLogger(audit_path))


@pytest.mark.parametrize("tool", MATRIX)
def test_every_tool_works_through_the_registry(
    registry: ActionRegistry, approver: FakeApprover, audit_rows: Rows, tool: str
) -> None:
    result = registry.execute(tool, ARGUMENTS.get(tool, {}), transcript="said")
    assert result.ok, result.message
    assert len(approver.requests) == (MATRIX[tool][1] is ASK)
    assert [row["event"] for row in audit_rows()] == ["intent", "ok"]


@pytest.mark.parametrize(
    "tool", [name for name, (_, decision) in MATRIX.items() if decision is ASK]
)
def test_a_denied_tool_changes_nothing(
    registry: ActionRegistry,
    approver: FakeApprover,
    backend: FakeBackend,
    workspace: Path,
    audit_rows: Rows,
    tool: str,
) -> None:
    approver.answer = False
    assert not registry.execute(tool, ARGUMENTS.get(tool, {}), transcript="said").ok
    assert backend.effects == []
    assert [path.name for path in workspace.iterdir()] == ["note.txt"]
    assert [row["event"] for row in audit_rows()] == ["denied"]


@pytest.mark.parametrize(
    "tool", ["shell", "uninstall", "delete_file", "send_message", "run", "registry"]
)
def test_forbidden_actions_do_not_exist(
    registry: ActionRegistry, audit_rows: Rows, tool: str
) -> None:
    assert not registry.execute(tool, {}, transcript="said").ok
    assert [row["event"] for row in audit_rows()] == ["unknown_tool"]


def test_schemas_ask_the_model_for_plain_values(registry: ActionRegistry) -> None:
    for schema in registry.schemas():
        for field in schema.input_schema["properties"].values():
            assert field["type"] in {"string", "integer", "boolean"}
            assert "$ref" not in json.dumps(field)


@pytest.mark.parametrize("tool", ["type_text", "close_app"])
def test_approval_shows_the_exact_window(
    registry: ActionRegistry, approver: FakeApprover, tool: str
) -> None:
    registry.execute(tool, ARGUMENTS[tool], transcript="said")
    shown = json.loads(approver.requests[0].args_json)
    assert shown["window"] == {"id": NOTEPAD.id, "app": "notepad.exe", "title": NOTEPAD.title}


def test_what_cannot_be_undone_is_marked(backend: FakeBackend) -> None:
    settings = Settings().model_copy(update={"llm_provider": "anthropic"})
    marked = {
        spec.name for spec in build_specs(backend, settings, lambda: False) if spec.irreversible
    }
    assert marked == {
        "close_app",
        "create_file",
        "open_url",
        "read_clipboard",
        "restart_pc",
        "shut_down_pc",
        "type_text",
        "write_clipboard",
    }


def test_the_approval_request_carries_the_warning(
    registry: ActionRegistry, approver: FakeApprover
) -> None:
    registry.execute("close_app", {"window": "notepad"}, transcript="t")
    assert "unsaved work" in approver.requests[0].irreversible


def test_jarvis_cannot_touch_its_own_data_through_a_wider_folder(
    backend: FakeBackend, audit_path: Path, tmp_path: Path
) -> None:
    settings = Settings().model_copy(update={"file_roots": [tmp_path]})
    (settings.data_dir / "log.txt").parent.mkdir(parents=True)
    (settings.data_dir / "log.txt").write_text("x")
    (tmp_path / "ok.txt").write_text("x")
    registry = ActionRegistry(
        build_specs(backend, settings, lambda: False),
        SafetyPolicy(),
        FakeApprover(),
        AuditLogger(audit_path),
    )

    def attempt(tool: str, path: Path) -> bool:
        return registry.execute(tool, {"path": str(path)}, transcript="said").ok

    assert attempt("open_file", tmp_path / "ok.txt")
    assert not attempt("open_file", settings.data_dir / "log.txt")
    assert not attempt("create_file", settings.data_dir / "new.txt")
    project = settings.model_copy(update={"file_roots": [PROJECT_ROOT.parent]})
    (create,) = (s for s in build_specs(backend, project, lambda: False) if s.name == "create_file")
    with pytest.raises(ValueError, match="may be used"):
        create.params(path=str(PROJECT_ROOT / "src" / "new.txt"))


@pytest.mark.parametrize("tool", ["restart_pc", "shut_down_pc"])
def test_restart_and_shutdown_cannot_be_allowed_without_asking(
    backend: FakeBackend, audit_path: Path, tool: str
) -> None:
    with pytest.raises(PolicyConfigError, match="looser"):
        ActionRegistry(
            build_specs(backend, Settings(), lambda: False),
            SafetyPolicy({tool: ALLOW}),
            FakeApprover(),
            AuditLogger(audit_path),
        )


OUTSIDE_TEXT = {
    "list_apps",
    "list_windows",
    "search_files",
    "read_clipboard",
    "focus_window",
    "minimize_window",
    "close_app",
    "type_text",
}


@pytest.mark.parametrize("tool", MATRIX)
def test_text_from_outside_makes_the_model_ask_before_acting(
    registry: ActionRegistry, approver: FakeApprover, tool: str
) -> None:
    def set_volume(*, from_model: bool = True) -> int:
        before = len(approver.requests)
        registry.execute("set_volume", {"percent": 1}, transcript="t", from_model=from_model)
        return len(approver.requests) - before

    registry.execute(tool, ARGUMENTS.get(tool, {}), transcript="t")
    assert set_volume() == (tool in OUTSIDE_TEXT)
    assert set_volume(from_model=False) == 0
    before = len(approver.requests)
    registry.execute("get_time", {}, transcript="t")
    assert len(approver.requests) == before
    registry.new_conversation()
    assert set_volume() == 0


def test_an_error_message_can_hold_text_from_outside_too(
    registry: ActionRegistry, approver: FakeApprover
) -> None:
    assert not registry.execute("focus_window", {"window": "nothing like it"}, transcript="t").ok
    registry.execute("set_volume", {"percent": 1}, transcript="t")
    assert len(approver.requests) == 1


def test_the_clipboard_warning_depends_on_where_the_model_runs(backend: FakeBackend) -> None:
    def warning(provider: str) -> str:
        settings = Settings().model_copy(update={"llm_provider": provider})
        specs = build_specs(backend, settings, lambda: False)
        return next(spec.irreversible for spec in specs if spec.name == "read_clipboard")

    assert warning("ollama") == "" and "leaves this PC" in warning("anthropic")


def test_other_words_for_a_refused_action_do_not_ask_again(
    registry: ActionRegistry, approver: FakeApprover
) -> None:
    approver.answer = False
    registry.new_request()
    registry.execute("close_app", {"window": "notepad"}, transcript="t")
    registry.execute("close_app", {"window": str(NOTEPAD.id)}, transcript="t")
    assert len(approver.requests) == 1
    registry.execute("close_app", {"window": "notepad"}, transcript="t", from_model=False)
    registry.new_request()
    registry.execute("close_app", {"window": "notepad"}, transcript="t")
    assert len(approver.requests) == 3


def test_every_tool_that_can_be_missing_is_known(
    backend: FakeBackend, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An override for such a tool must not stop Jarvis from starting."""

    def names(**changes: object) -> set[str]:
        settings = Settings().model_copy(update=changes)
        store = Store(tmp_path / "a.db") if changes else None
        specs = build_specs(backend, settings, lambda: False, store=store)
        if store:
            store.close()
        return {spec.name for spec in specs}

    keys = {"firecrawl": "a", "google": "b"}
    pages = {
        spec.name
        for spec in (
            *model_tools(keys, lambda _: None, lambda *_: None, lambda: False),
            code_spec(MockLLM([]), lambda _: None),
            export_spec(b""),
            windows_settings_spec(lambda _: None),
        )
    }
    assert (names(read_screen=True) - names()) | pages == OPTIONAL_TOOLS
