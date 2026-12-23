import json
from pathlib import Path

import pytest

from jarvis import config, credentials, preferences
from jarvis.config import Settings
from jarvis.credentials import CredentialError, delete_api_key, load_api_key, save_api_key
from tests.conftest import FakeVault


def test_saved_settings_are_used_and_added_to() -> None:
    preferences.save({"voice": "off"})
    preferences.save({"llm_model": "claude-haiku-5-5"})
    settings = Settings()
    assert (settings.voice, settings.llm_model) == ("off", "claude-haiku-5-5")
    assert not config.SAVED_PATH.with_suffix(".part").exists()


def test_the_environment_wins_over_saved_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    preferences.save({"voice": "off", "allowed_apps": {"paint": r"C:\x\mspaint.exe"}})
    monkeypatch.setenv("JARVIS_VOICE", "john")
    monkeypatch.setenv("JARVIS_ALLOWED_APPS", json.dumps({"calc": r"C:\x\calc.exe"}))
    settings = Settings()
    assert settings.voice == "john" and list(settings.allowed_apps) == ["calc"]
    assert {"voice", "allowed_apps"} <= preferences.fixed_by_environment()


@pytest.mark.parametrize(
    "bad",
    [
        {"voice": "loud"},
        {"allowed_apps": {"x": "relative.exe"}},
        {"file_roots": ["C:\\Users\\someone\\AppData"]},
        {"no_such_setting": 1},
    ],
)
def test_invalid_settings_are_not_saved(bad: dict[str, object]) -> None:
    preferences.save({"voice": "off"})
    before = config.SAVED_PATH.read_bytes()
    with pytest.raises(ValueError):
        preferences.save(bad)
    assert config.SAVED_PATH.read_bytes() == before


@pytest.mark.parametrize("text", ["{", "[]", '{"no_such_setting": 1}'])
def test_a_damaged_file_is_an_error_and_not_ignored(text: str) -> None:
    config.SAVED_PATH.write_text(text)
    with pytest.raises(ValueError):
        Settings()


@pytest.mark.parametrize(
    "misplaced",
    [{"tool_overrides": {"open_url": "allow"}}, {"anthropic_api_key": "x"}],
)
def test_the_policy_and_the_key_cannot_come_from_the_file(misplaced: dict[str, object]) -> None:
    config.SAVED_PATH.write_text(json.dumps(misplaced))
    with pytest.raises(ValueError, match=".env"):
        Settings()


def test_the_key_is_kept_in_the_vault_only(vault: FakeVault, tmp_path: Path) -> None:
    assert load_api_key() is None
    save_api_key(" sk-ant-test \n")
    assert load_api_key() == "sk-ant-test"
    assert list(vault.passwords) == [("Jarvis", "anthropic-api-key")]
    assert not any(b"sk-ant" in path.read_bytes() for path in tmp_path.rglob("*") if path.is_file())
    delete_api_key()
    delete_api_key()
    assert vault.passwords == {}


@pytest.mark.parametrize("key", ["", "  ", "two words", "sk-ключ", "a\x00b"])
def test_what_cannot_be_a_key_is_refused(vault: FakeVault, key: str) -> None:
    with pytest.raises(CredentialError):
        save_api_key(key)
    assert vault.passwords == {}


def test_vault_errors_do_not_repeat_the_key(monkeypatch: pytest.MonkeyPatch) -> None:
    class Broken:
        def __getattr__(self, name: str) -> object:
            raise OSError("sk-ant-test")

    monkeypatch.setattr(credentials, "_vault", Broken)
    for call in (load_api_key, delete_api_key, lambda: save_api_key("sk-ant-test")):
        with pytest.raises(CredentialError) as error:
            call()
        assert "sk-ant" not in str(error.value)
