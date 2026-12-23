import json
from pathlib import Path

import pytest

from jarvis import config, credentials, preferences
from jarvis.config import Settings
from jarvis.credentials import (
    CredentialError,
    delete_api_key,
    delete_key,
    load_api_key,
    load_key,
    save_api_key,
    save_key,
)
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


def test_every_service_has_its_own_key(vault: FakeVault) -> None:
    services: tuple[credentials.Service, ...] = (
        "anthropic",
        "openai",
        "compatible",
        "local",
        "google",
        "firecrawl",
    )
    for service in services:
        assert load_key(service) is None
        save_key(service, f"key-{service}")
    assert [load_key(service) for service in services] == [f"key-{name}" for name in services]
    assert load_api_key() == "key-anthropic"
    assert len(vault.passwords) == 6
    delete_key("openai")
    assert load_key("openai") is None and load_key("google") == "key-google"


def test_a_key_is_only_for_the_address_it_was_entered_for(vault: FakeVault) -> None:
    preferences.save({"compatible_url": "https://one.example.com/v1"})
    save_key("compatible", "the-key")
    assert load_key("compatible") == "the-key"
    assert load_key("compatible", "https://one.example.com/other") == "the-key"
    for url in ("https://two.example.com/v1", "https://one.example.com:8443/v1"):
        assert load_key("compatible", url) is None
    preferences.save({"compatible_url": "https://two.example.com/v1"})
    assert load_key("compatible") is None
    save_key("local", "local-key", "http://127.0.0.1:5000/v1")
    assert load_key("local") is None
    assert load_key("local", "http://127.0.0.1:5000/v1") == "local-key"


@pytest.mark.parametrize("entry", ["plain-key", "[]", "{}", '{"key": "x"}', "5"])
def test_a_key_without_its_address_is_not_used(vault: FakeVault, entry: str) -> None:
    vault.passwords["Jarvis", "compatible-api-key"] = entry
    assert load_key("compatible") is None


def test_a_key_that_does_not_fit_is_refused(vault: FakeVault) -> None:
    with pytest.raises(CredentialError, match="does not look like"):
        save_key("openai", "x" * 901)
    with pytest.raises(CredentialError, match="address"):
        save_key("compatible", "key", "not an address")
    assert vault.passwords == {}
