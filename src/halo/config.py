"""Settings from the environment, the project's .env file and the settings window."""

import ctypes
import json
import os
import re
import sys
from pathlib import Path, PureWindowsPath
from typing import Annotated, Any, Literal, Self

from pydantic import (
    AfterValidator,
    Field,
    SecretStr,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic_settings import (
    BaseSettings,
    InitSettingsSource,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    SettingsError,
)

from halo.actions.text import is_plain_line
from halo.audio.hotkey import PTT_KEYS
from halo.safety.policy import Decision
from halo.safety.sandbox import is_sensitive, parse_path
from halo.services.addresses import loopback_base, public_base


def _installed_home(program: Path) -> Path:
    """Return the data folder that was chosen in the installer, which updates never touch."""
    try:
        chosen = Path((program / "data-folder.txt").read_text("utf-8-sig").strip())
    except (OSError, UnicodeDecodeError):
        chosen = Path()
    if chosen.is_absolute() and not chosen.is_relative_to(program):
        return chosen
    return Path(os.environ["LOCALAPPDATA"]) / "Halo"


IS_PACKAGED = bool(getattr(sys, "frozen", False))
# The folder of the program, which the file tools cannot reach.
PROJECT_ROOT = Path(sys.executable).parent if IS_PACKAGED else Path(__file__).resolve().parents[2]
DATA_HOME = _installed_home(PROJECT_ROOT) if IS_PACKAGED else PROJECT_ROOT / "data"
ENV_PATH = (DATA_HOME if IS_PACKAGED else PROJECT_ROOT) / ".env"
# Written by the settings window. The file tools cannot reach it.
SAVED_PATH = DATA_HOME / "settings.json"
# An address can carry data out, so text that tricks the model must not be able to open one.
_SHIPPED_OVERRIDES = {
    "open_url": Decision.ASK,
    "play_video": Decision.ASK,
    "play_on_spotify": Decision.ASK,
}
_MODEL_NAME = re.compile(r"[\w@][\w.:/+@-]{0,179}", re.ASCII)
LOCAL_PROVIDERS = frozenset({"ollama", "local_server"})
DEVICE_ONLY = (
    "Device only is on, so the model has to run on this PC. "
    "Choose a local model, or turn Device only off."
)


def system_directory() -> Path:
    buffer = ctypes.create_unicode_buffer(260)
    if not ctypes.windll.kernel32.GetSystemDirectoryW(buffer, len(buffer)):
        raise ctypes.WinError()
    return Path(buffer.value)


def normalize_alias(name: str) -> str:
    return " ".join(name.casefold().split())


def is_cloud_name(model: str) -> bool:
    """Whether Ollama uses this kind of name for models that run on its own servers."""
    return model.strip().lower().endswith((":cloud", "-cloud"))


def is_model_name(value: str) -> bool:
    return _MODEL_NAME.fullmatch(value) is not None and ".." not in value


def _check_executable(value: str) -> str:
    path = PureWindowsPath(value)
    is_drive_path = len(path.drive) == 2 and path.drive[0].isalpha() and bool(path.root)
    has_stream = ":" in value[2:]
    if not is_drive_path or has_stream or ".." in path.parts or path.suffix.lower() != ".exe":
        raise ValueError("must be an absolute local path to an .exe file")
    return str(path)


def read_saved() -> dict[str, Any]:
    """Return what the settings window saved. Raises SettingsError if it is damaged."""
    path = SAVED_PATH
    try:
        saved = json.loads(path.read_text("utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise SettingsError(f"Could not read {path}. Repair or remove it.") from exc
    if not isinstance(saved, dict):
        raise SettingsError(f"Could not read {path}. Repair or remove it.")
    # The window never writes these. A key does not belong in a file, and a policy change must not
    # come from the one place that a mistake in the window could reach.
    if misplaced := {"tool_overrides", "anthropic_api_key", "ANTHROPIC_API_KEY"} & saved.keys():
        raise SettingsError(f"Remove {', '.join(sorted(misplaced))} from {path}. Use .env instead.")
    return saved


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="HALO_",
        # Anchored to the project so a .env in the current directory cannot change the allowlist.
        env_file=ENV_PATH,
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="forbid",
        frozen=True,
        hide_input_in_errors=True,
    )

    anthropic_api_key: SecretStr | None = Field(default=None, validation_alias="ANTHROPIC_API_KEY")
    # Never switched automatically, because "ollama" promises that requests stay on this PC.
    llm_provider: Literal["ollama", "local_server", "anthropic", "openai", "compatible"] = "ollama"
    ollama_model: str = Field(default="qwen3:8b", min_length=1)
    # Looks at pictures of the screen for models in Ollama that cannot.
    vision_model: str = Field(default="qwen3-vl:4b-instruct", min_length=1)
    # How long the models for answers and speech keep their graphics memory after a request. Loading
    # them again takes up to 20 s.
    ollama_keep_minutes: int = Field(default=60, ge=1, le=1440)
    llm_model: str = Field(default="claude-opus-5-6", min_length=1)
    # Another server on this PC with the Chat Completions API, such as LM Studio.
    local_server_url: Annotated[str, AfterValidator(loopback_base)] = "http://127.0.0.1:1234/v1"
    local_server_model: str = ""
    # What "on this PC" means while an online model is chosen.
    local_kind: Literal["ollama", "local_server"] = "ollama"
    openai_model: str = "gpt-4.1-mini"
    # An online service with the Chat Completions API.
    compatible_url: Annotated[str, AfterValidator(public_base)] = "https://openrouter.ai/api/v1"
    compatible_model: str = "openai/gpt-4.1-mini"
    # Refuses every model that does not run on this PC.
    local_only: bool = False
    # Offers the tools that read and use the controls of the window in front.
    read_screen: bool = False
    # Blocks every action that changes something.
    read_only: bool = False
    # Nothing asks for approval, also not buying, sending or shutting down, and no window is off
    # limits: see docs/THREAT_MODEL.md. Also offers the tools for the window in front.
    full_control: bool = False
    # How fast Halo speaks. 1 is normal.
    voice_speed: float = Field(default=1.0, ge=0.5, le=2.0)
    data_dir: Path = DATA_HOME
    # Programs that are not in the Start menu, or that need another name. Installed apps are found
    # without it.
    allowed_apps: dict[str, Annotated[str, AfterValidator(_check_executable)]] = Field(
        default_factory=lambda: {"notepad": str(system_directory() / "notepad.exe")}
    )
    # Folders whose files Halo may use, besides its own `workspace_dir`.
    file_roots: list[Path] = Field(default_factory=list)
    tool_overrides: dict[str, Decision] = Field(default_factory=dict)
    ptt_key: str = "right ctrl"
    # A device number, or part of a name, from `halo devices`. The default is the Windows one.
    input_device: int | str | None = None
    output_device: int | str | None = None
    stt_engine: Literal["parakeet", "whisper"] = "parakeet"
    # Off means that the app window never opens the microphone.
    microphone: bool = True
    # Listens for "Hey Halo" all the time. Other speech is recognised on this PC and forgotten.
    wake_word: bool = False
    # Watches for hand gestures with the camera. Pictures are looked at on this PC and forgotten.
    gestures: bool = False
    # "voicestudio" uses the VoiceStudio app on this PC, and "lewis" while that is not running.
    voice: Literal["george", "fable", "lewis", "daniel", "voicestudio", "off"] = "lewis"
    voicestudio_url: Annotated[str, AfterValidator(loopback_base)] = "http://127.0.0.1:3900/v1"
    # The id or name of a voice in VoiceStudio. Empty means a calm British man.
    voicestudio_voice: str = Field(default="", max_length=100)
    start_muted: bool = False
    onboarded: bool = False
    display_name: str = Field(default="", max_length=32)
    # A name such as Europe/Paris, or "local" for the time zone of Windows.
    timezone: str = Field(default="local", min_length=1, max_length=64)
    # Where the weather is for. Empty means that Halo never asks for any.
    weather_city: str = Field(default="", max_length=80)
    theme: Literal["system", "light", "dark"] = "system"

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        # Left out rather than overridden, because pydantic would combine two app lists.
        fixed = {*env_settings(), *dotenv_settings()}
        saved = {name: value for name, value in read_saved().items() if name not in fixed}
        return (
            init_settings,
            env_settings,
            dotenv_settings,
            InitSettingsSource(settings_cls, saved),
        )

    @property
    def model_is_local(self) -> bool:
        return self.llm_provider in LOCAL_PROVIDERS

    @property
    def audit_path(self) -> Path:
        return self.data_dir / "audit.jsonl"

    @property
    def latency_path(self) -> Path:
        return self.data_dir / "latency.jsonl"

    @property
    def models_dir(self) -> Path:
        return self.data_dir / "models"

    @property
    def screenshots_dir(self) -> Path:
        return self.data_dir / "screenshots"

    @property
    def workspace_dir(self) -> Path:
        return self.data_dir / "files"

    @property
    def hotwords(self) -> list[str]:
        return ["Halo", *self.allowed_apps]

    @model_validator(mode="after")
    def _check_local_only(self) -> Self:
        if self.local_only and not self.model_is_local:
            raise ValueError(DEVICE_ONLY)
        return self

    @field_validator("local_server_model", "openai_model", "compatible_model")
    @classmethod
    def _check_model_name(cls, value: str, info: ValidationInfo) -> str:
        # The server on this PC has no usual model, so its name may still be missing.
        if not is_model_name(value) and (value or info.field_name != "local_server_model"):
            raise ValueError("must be the name of a model")
        return value

    @field_validator("voice", mode="before")
    @classmethod
    def _replace_old_voice(cls, value: object) -> object:
        return "lewis" if value == "john" else value

    @field_validator("display_name", "timezone", "voicestudio_voice", "weather_city")
    @classmethod
    def _check_plain(cls, value: str) -> str:
        if not is_plain_line(value):
            raise ValueError("must be plain text")
        return value.strip()

    @field_validator("timezone")
    @classmethod
    def _check_timezone(cls, value: str) -> str:
        if re.fullmatch(r"[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+)*", value) is None:
            raise ValueError("must be a time zone name")
        return value

    @field_validator("ollama_model", "vision_model", "local_server_model")
    @classmethod
    def _refuse_cloud_models(cls, value: str) -> str:
        if is_cloud_name(value):
            raise ValueError("must be a model that runs on this PC")
        return value

    @field_validator("ptt_key")
    @classmethod
    def _check_ptt_key(cls, value: str) -> str:
        key = " ".join(value.lower().split())
        if key not in PTT_KEYS:
            raise ValueError(f"must be one of: {', '.join(PTT_KEYS)}")
        return key

    @field_validator("input_device", "output_device")
    @classmethod
    def _parse_device_number(cls, value: int | str | None) -> int | str | None:
        return int(value) if isinstance(value, str) and value.isdecimal() else value

    @field_validator("data_dir")
    @classmethod
    def _require_absolute(cls, value: Path) -> Path:
        if not value.is_absolute():
            raise ValueError("must be an absolute path")
        return value

    @field_validator("file_roots")
    @classmethod
    def _check_file_roots(cls, value: list[Path]) -> list[Path]:
        for root in value:
            if not parse_path(str(root)).anchor:
                raise ValueError("must be full paths to folders")
            if is_sensitive(root.resolve().parts[1:]):
                raise ValueError("must not include hidden, AppData or credential folders")
        return value

    @field_validator("allowed_apps")
    @classmethod
    def _normalize_aliases(cls, value: dict[str, str]) -> dict[str, str]:
        apps = {normalize_alias(alias): path for alias, path in value.items()}
        if "" in apps or len(apps) != len(value):
            raise ValueError("app names must be non-empty and unique")
        return apps

    @property
    def uses_weather(self) -> bool:
        return bool(self.weather_city) and not self.local_only

    @property
    def uses_screen(self) -> bool:
        return self.read_screen or self.full_control

    def policy_overrides(self) -> dict[str, Decision]:
        """The user's overrides, and the shipped ones unless full control replaces them."""
        if self.full_control:
            return self.tool_overrides
        return _SHIPPED_OVERRIDES | self.tool_overrides
