from pathlib import Path

import pytest
from pydantic import ValidationError
from pydantic_settings import SettingsError

from jarvis.config import PROJECT_ROOT, Settings, system_directory
from jarvis.safety.policy import Decision


def _use_env_file(monkeypatch: pytest.MonkeyPatch, path: Path, text: str) -> None:
    path.write_text(text, "utf-8")
    monkeypatch.setitem(Settings.model_config, "env_file", path)


def test_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JARVIS_DATA_DIR")
    settings = Settings()
    notepad = Path(settings.allowed_apps["notepad"])
    assert notepad == system_directory() / "notepad.exe"
    assert settings.tool_overrides == {"open_app": Decision.ASK}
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
    assert Settings().tool_overrides == {"open_app": Decision.ASK, "get_time": Decision.ASK}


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
    ],
)
def test_bad_values_fail(monkeypatch: pytest.MonkeyPatch, name: str, value: str) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises((ValidationError, SettingsError)):
        Settings()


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
    assert Settings().tool_overrides == {"open_app": Decision.ASK}
