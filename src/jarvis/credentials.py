"""The API key in Windows Credential Manager."""

from typing import Any

_SERVICE, _USER = "Jarvis", "anthropic-api-key"


class CredentialError(ValueError):
    """Credential Manager refused. The message is safe to show to the user."""


def _vault() -> Any:
    # Named directly, because `keyring` could otherwise be set up to use a plain text file.
    from keyring.backends.Windows import WinVaultKeyring

    return WinVaultKeyring()  # type: ignore[no-untyped-call]


def load_api_key() -> str | None:
    try:
        key: str | None = _vault().get_password(_SERVICE, _USER)
    except Exception as exc:
        raise CredentialError(
            f"Could not read the API key from Credential Manager ({type(exc).__name__})."
        ) from exc
    return key


def save_api_key(key: str) -> None:
    key = key.strip()
    if not key or not key.isascii() or not key.isprintable() or " " in key:
        raise CredentialError("That does not look like an API key.")
    try:
        _vault().set_password(_SERVICE, _USER, key)
    except Exception as exc:
        raise CredentialError(
            f"Could not save the API key in Credential Manager ({type(exc).__name__})."
        ) from exc


def delete_api_key() -> None:
    try:
        if _vault().get_password(_SERVICE, _USER) is not None:
            _vault().delete_password(_SERVICE, _USER)
    except Exception as exc:
        raise CredentialError(
            f"Could not remove the API key from Credential Manager ({type(exc).__name__})."
        ) from exc
