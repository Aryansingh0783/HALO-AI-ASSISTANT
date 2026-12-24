import _winapi
import json
from pathlib import Path

import pytest
from pydantic import ValidationError
from pydantic_settings import SettingsError

from jarvis.config import PROJECT_ROOT, Settings, system_directory
from jarvis.safety.policy import Decision

SHIPPED = {"open_url": Decision.ASK, "play_video": Decision.ASK, "play_on_spotify": Decision.ASK}


def _use_env_file(monkeypatch: pytest.MonkeyPatch, path: Path, text: str) -> None:
    path.write_text(text, "utf-8")
    monkeypatch.setitem(Settings.model_config, "env_file", path)


def test_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JARVIS_DATA_DIR")
    settings = Settings()
    notepad = Path(settings.allowed_apps["notepad"])
    assert notepad == system_directory() / "notepad.exe"
    assert settings.policy_overrides() == SHIPPED
    assert settings.anthropic_api_key is None
    assert settings.audit_path == PROJECT_ROOT / "data" / "audit.jsonl"


def test_env_file_in_the_current_directory_is_ignored(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.undo()
    assert Settings.model_config["env_file"] == PROJECT_ROOT / ".env"


def test_empty_environment_value_falls_through(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _use_env_file(monkeypatch, tmp_path / ".env", "ANTHROPIC_API_KEY=from-file\n")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    key = Settings().anthropic_api_key
    assert key is not None and key.get_secret_value() == "from-file"


def test_key_is_not_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-private")
    assert "sk-private" not in repr(Settings())


def test_overrides_merge_with_the_shipped_ones(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVIS_TOOL_OVERRIDES", '{"get_time": "ask"}')
    assert Settings().policy_overrides() == {**SHIPPED, "get_time": Decision.ASK}


@pytest.mark.parametrize(
    "path",
    [
        "calc.exe",
        "C:calc.exe",
        "/Windows/calc.exe",
        "//server/share/a.exe",
        r"\\\\?\\C:\\a.exe",
        "C:/a/../b.exe",
        "C:/a.exe:x.exe",
        "C:/a.bat",
        "C:/a.exe /c x",
        "",
    ],
)
def test_unsafe_executable_paths_are_rejected(monkeypatch: pytest.MonkeyPatch, path: str) -> None:
    monkeypatch.setenv("JARVIS_ALLOWED_APPS", f'{{"a": "{path}"}}')
    with pytest.raises(ValidationError):
        Settings()


def test_app_names_are_normalized(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVIS_ALLOWED_APPS", '{" VS  Code ": "C:/x/Code.exe"}')
    assert Settings().allowed_apps == {"vs code": r"C:\x\Code.exe"}


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("JARVIS_ALLOWED_APPS", '{"A": "C:/a.exe", "a": "C:/b.exe"}'),
        ("JARVIS_ALLOWED_APPS", '{" ": "C:/a.exe"}'),
        ("JARVIS_ALLOWED_APPS", "not json"),
        ("JARVIS_TOOL_OVERRIDES", '{"open_app": "sometimes"}'),
        ("JARVIS_DATA_DIR", "relative"),
        ("JARVIS_PTT_KEY", "a"),
        ("JARVIS_PTT_KEY", "escape"),
        ("JARVIS_PTT_KEY", "pause"),
        ("JARVIS_STT_ENGINE", "cloud"),
        ("JARVIS_FILE_ROOTS", '["Documents"]'),
        ("JARVIS_FILE_ROOTS", '["C:/"]'),
        ("JARVIS_FILE_ROOTS", '["C:Documents"]'),
        ("JARVIS_FILE_ROOTS", '["//server/share"]'),
        ("JARVIS_FILE_ROOTS", '["C:/Users/a/../b"]'),
        ("JARVIS_FILE_ROOTS", '["C:/Users/a/AppData/Local"]'),
        ("JARVIS_FILE_ROOTS", '["C:/Users/a/.ssh"]'),
    ],
)
def test_bad_values_fail(monkeypatch: pytest.MonkeyPatch, name: str, value: str) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises((ValidationError, SettingsError)):
        Settings()


def test_a_link_into_a_blocked_folder_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "AppData" / "x"
    target.mkdir(parents=True)
    _winapi.CreateJunction(str(target), str(tmp_path / "link"))
    monkeypatch.setenv("JARVIS_FILE_ROOTS", json.dumps([str(tmp_path / "link")]))
    with pytest.raises(ValidationError):
        Settings()


def test_file_folders(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert Settings().file_roots == []
    assert Settings().workspace_dir == tmp_path / "data" / "files"
    monkeypatch.setenv("JARVIS_FILE_ROOTS", '["C:/Users/a/Documents"]')
    assert Settings().file_roots == [Path("C:/Users/a/Documents")]


def test_voice_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    assert (Settings().ptt_key, Settings().input_device) == ("right ctrl", None)
    monkeypatch.setenv("JARVIS_PTT_KEY", "Scroll  Lock")
    monkeypatch.setenv("JARVIS_INPUT_DEVICE", "3")
    monkeypatch.setenv("JARVIS_OUTPUT_DEVICE", "Speakers, MME")
    settings = Settings()
    assert settings.ptt_key == "scroll lock"
    assert (settings.input_device, settings.output_device) == (3, "Speakers, MME")


def test_misspelled_env_file_key_fails(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    text = 'JARVIS_TOOL_OVERIDES={"open_app": "block"}\nANTROPIC_API_KEY=sk-private\n'
    _use_env_file(monkeypatch, tmp_path / ".env", text)
    with pytest.raises(ValidationError) as error:
        Settings()
    assert "sk-private" not in str(error.value)


def test_example_env_file_is_valid(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    lines = (PROJECT_ROOT / ".env.example").read_text("utf-8").splitlines()
    enabled = [
        line.removeprefix("# ") for line in lines if "=" in line and "JARVIS_DATA" not in line
    ]
    _use_env_file(monkeypatch, tmp_path / ".env", "\n".join(enabled))
    assert Settings().policy_overrides() == SHIPPED


def test_the_model_runs_on_this_pc_unless_chosen_otherwise(monkeypatch: pytest.MonkeyPatch) -> None:
    assert Settings().model_is_local
    monkeypatch.setenv("JARVIS_LLM_PROVIDER", "anthropic")
    assert not Settings().model_is_local
    monkeypatch.setenv("JARVIS_OLLAMA_MODEL", "gpt-oss:120b-cloud")
    with pytest.raises(ValueError, match="runs on this PC"):
        Settings()


def test_other_models_can_be_chosen(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings()
    assert settings.llm_provider == "ollama"
    assert (settings.read_screen, settings.read_only, settings.local_only) == (False,) * 3
    monkeypatch.setenv("JARVIS_LLM_PROVIDER", "local_server")
    monkeypatch.setenv("JARVIS_LOCAL_SERVER_URL", "http://localhost:8080/v1/models")
    settings = Settings()
    assert settings.model_is_local and settings.local_server_url == "http://localhost:8080/v1"
    for provider in ("openai", "compatible"):
        monkeypatch.setenv("JARVIS_LLM_PROVIDER", provider)
        assert not Settings().model_is_local


@pytest.mark.parametrize("provider", ["anthropic", "openai", "compatible"])
def test_device_only_refuses_online_models(monkeypatch: pytest.MonkeyPatch, provider: str) -> None:
    monkeypatch.setenv("JARVIS_LOCAL_ONLY", "true")
    assert Settings().local_only
    monkeypatch.setenv("JARVIS_LLM_PROVIDER", provider)
    with pytest.raises(ValidationError, match="Device only is on, so the model has to run on"):
        Settings()


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("LLM_PROVIDER", "gemini"),
        ("LOCAL_SERVER_URL", "http://192.168.1.5:1234/v1"),
        ("LOCAL_SERVER_URL", "https://example.com/v1"),
        ("LOCAL_SERVER_MODEL", "gpt-oss:120b-cloud"),
        ("LOCAL_SERVER_MODEL", "two words"),
        ("COMPATIBLE_URL", "http://openrouter.ai/api/v1"),
        ("COMPATIBLE_URL", "https://127.0.0.1/v1"),
        ("COMPATIBLE_URL", "https://me:pw@example.com/v1"),
        ("COMPATIBLE_MODEL", "../x"),
        ("OPENAI_MODEL", "-x"),
        ("THEME", "omarchy"),
        ("TIMEZONE", "../../x y"),
        ("DISPLAY_NAME", "x" * 33),
        ("DISPLAY_NAME", "a\x07b"),
        ("DISPLAY_NAME", "a\u202eb"),
    ],
)
def test_bad_new_values_fail(monkeypatch: pytest.MonkeyPatch, name: str, value: str) -> None:
    monkeypatch.setenv(f"JARVIS_{name}", value)
    with pytest.raises(ValidationError):
        Settings()


def test_a_name_may_use_any_script() -> None:
    settings = Settings(display_name=" \u0646\u06cc\u200c\u0645\u0627 ", timezone="Europe/Paris")
    assert settings.display_name == "\u0646\u06cc\u200c\u0645\u0627"
