"""The settings that the settings window saves, in `data/settings.json`."""

import json
import os
from typing import Any

from pydantic import ValidationError
from pydantic_settings import (
    BaseSettings,
    DotEnvSettingsSource,
    EnvSettingsSource,
    PydanticBaseSettingsSource,
)

from jarvis import config
from jarvis.config import Settings, read_saved


def fixed_by_environment() -> set[str]:
    """Return the settings that the environment or .env sets, which win over saved ones."""
    return {*EnvSettingsSource(Settings)(), *DotEnvSettingsSource(Settings)()}


class _Candidate(Settings):
    """Settings as they would be with the given values saved."""

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return env_settings, dotenv_settings, init_settings


def summarize(exc: Exception) -> str:
    """Say what is wrong with the settings, without repeating their values."""
    if not isinstance(exc, ValidationError):
        return str(exc)
    return " ".join(
        f"{error['loc'][0] if error['loc'] else 'Settings'}: {error['msg']}."
        for error in exc.errors(include_input=False, include_url=False, include_context=False)
    )


def explain(exc: Exception) -> str:
    """Also say where to correct it."""
    if not isinstance(exc, ValidationError):
        return str(exc)
    return f"{summarize(exc)} Correct this in {_source_of_problem()}."


def _source_of_problem() -> str:
    try:
        _Candidate()
    except ValueError:
        return "the environment or .env"
    return f"{config.SAVED_PATH}, or remove that file"


def candidate(changes: dict[str, Any]) -> Settings:
    """Return the settings as `changes` would make them. Raises ValueError if they are not valid."""
    merged = {**read_saved(), **changes}
    fixed = fixed_by_environment()
    return _Candidate(**{name: value for name, value in merged.items() if name not in fixed})


def check(changes: dict[str, Any]) -> dict[str, Any]:
    """Return everything to save. Raises ValueError if it is not valid."""
    candidate(changes)
    return {**read_saved(), **changes}


def save(changes: dict[str, Any]) -> None:
    """Add `changes` to the saved settings. Raises ValueError, keeping the old file, if invalid."""
    merged = check(changes)
    path = config.SAVED_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(".part")
    partial.write_text(json.dumps(merged, indent=2), "utf-8")
    os.replace(partial, path)
