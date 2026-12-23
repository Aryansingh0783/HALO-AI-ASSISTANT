"""Settings from the environment and the project's .env file."""

import ctypes
from pathlib import Path, PureWindowsPath
from typing import Annotated

from pydantic import AfterValidator, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from jarvis.safety.policy import Decision

PROJECT_ROOT = Path(__file__).resolve().parents[2]
_SHIPPED_OVERRIDES = {"open_app": Decision.ASK}


def system_directory() -> Path:
    buffer = ctypes.create_unicode_buffer(260)
    if not ctypes.windll.kernel32.GetSystemDirectoryW(buffer, len(buffer)):
        raise ctypes.WinError()
    return Path(buffer.value)


def normalize_alias(name: str) -> str:
    return " ".join(name.casefold().split())


def _check_executable(value: str) -> str:
    path = PureWindowsPath(value)
    is_drive_path = len(path.drive) == 2 and path.drive[0].isalpha() and bool(path.root)
    has_stream = ":" in value[2:]
    if not is_drive_path or has_stream or ".." in path.parts or path.suffix.lower() != ".exe":
        raise ValueError("must be an absolute local path to an .exe file")
    return str(path)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="JARVIS_",
        # Anchored to the project so a .env in the current directory cannot change the allowlist.
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="forbid",
        frozen=True,
        hide_input_in_errors=True,
    )

    anthropic_api_key: SecretStr | None = Field(default=None, validation_alias="ANTHROPIC_API_KEY")
    llm_model: str = "claude-opus-5-6"
    data_dir: Path = PROJECT_ROOT / "data"
    allowed_apps: dict[str, Annotated[str, AfterValidator(_check_executable)]] = Field(
        default_factory=lambda: {"notepad": str(system_directory() / "notepad.exe")}
    )
    tool_overrides: dict[str, Decision] = Field(default_factory=dict, validate_default=True)

    @property
    def audit_path(self) -> Path:
        return self.data_dir / "audit.jsonl"

    @field_validator("data_dir")
    @classmethod
    def _require_absolute(cls, value: Path) -> Path:
        if not value.is_absolute():
            raise ValueError("must be an absolute path")
        return value

    @field_validator("allowed_apps")
    @classmethod
    def _normalize_aliases(cls, value: dict[str, str]) -> dict[str, str]:
        apps = {normalize_alias(alias): path for alias, path in value.items()}
        if "" in apps or len(apps) != len(value):
            raise ValueError("app names must be non-empty and unique")
        return apps

    @field_validator("tool_overrides")
    @classmethod
    def _keep_shipped_overrides(cls, value: dict[str, Decision]) -> dict[str, Decision]:
        return {**_SHIPPED_OVERRIDES, **value}
