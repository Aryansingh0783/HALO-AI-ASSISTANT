"""The API keys in Windows Credential Manager."""

import json
from typing import Any, Literal

from jarvis.services.addresses import origin

Service = Literal["anthropic", "openai", "compatible", "local", "google", "firecrawl"]

_SERVICE = "Jarvis"
_USERS: dict[Service, str] = {
    "anthropic": "anthropic-api-key",
    "openai": "openai-api-key",
    "compatible": "compatible-api-key",
    "local": "local-api-key",
    "google": "google-api-key",
    "firecrawl": "firecrawl-api-key",
}
# The user can change where these go, so they are kept together with the address.
_BOUND: dict[Service, str] = {"compatible": "compatible_url", "local": "local_server_url"}
# Credential Manager holds 2,560 bytes, at two for each character, and the address needs some.
_MAX_KEY = 900


class CredentialError(ValueError):
    """Credential Manager refused. The message is safe to show to the user."""


def _vault() -> Any:
    # Named directly, because `keyring` could otherwise be set up to use a plain text file.
    from keyring.backends.Windows import WinVaultKeyring

    return WinVaultKeyring()  # type: ignore[no-untyped-call]


def _origin(service: Service, url: str | None) -> str:
    """Return who may receive this key: the server at `url`, or else the one in the settings."""
    try:
        if url is None:
            from jarvis.config import Settings

            url = getattr(Settings(), _BOUND[service])
        return origin(url)
    except ValueError as exc:
        raise CredentialError("The address that belongs to the API key is not valid.") from exc


def load_key(service: Service, url: str | None = None) -> str | None:
    """Return the saved key.

    A key for a server that the user chose is returned only for the address it was saved for. That
    address is `url`, or else the one in the settings.
    """
    try:
        saved: str | None = _vault().get_password(_SERVICE, _USERS[service])
    except Exception as exc:
        raise CredentialError(
            f"Could not read the API key from Credential Manager ({type(exc).__name__})."
        ) from exc
    if saved is None or service not in _BOUND:
        return saved
    try:
        entry = json.loads(saved)
        address, key = entry["origin"], entry["key"]
    except (ValueError, TypeError, KeyError):
        return None
    return str(key) if address == _origin(service, url) else None


def save_key(service: Service, key: str, url: str | None = None) -> None:
    """Save a key. `url` is the server it is for, if that is not the one in the settings."""
    key = key.strip()
    if not key or not key.isascii() or not key.isprintable() or " " in key or len(key) > _MAX_KEY:
        raise CredentialError("That does not look like an API key.")
    entry = key
    if service in _BOUND:
        entry = json.dumps({"origin": _origin(service, url), "key": key})
    try:
        _vault().set_password(_SERVICE, _USERS[service], entry)
    except Exception as exc:
        raise CredentialError(
            f"Could not save the API key in Credential Manager ({type(exc).__name__})."
        ) from exc


def delete_key(service: Service) -> None:
    user = _USERS[service]
    try:
        if _vault().get_password(_SERVICE, user) is not None:
            _vault().delete_password(_SERVICE, user)
    except Exception as exc:
        raise CredentialError(
            f"Could not remove the API key from Credential Manager ({type(exc).__name__})."
        ) from exc


def load_api_key() -> str | None:
    return load_key("anthropic")


def save_api_key(key: str) -> None:
    save_key("anthropic", key)


def delete_api_key() -> None:
    delete_key("anthropic")
