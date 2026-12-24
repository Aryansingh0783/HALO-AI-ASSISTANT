"""Translates between Jarvis's settings and the preferences that the pages show and send back."""

import hashlib
import json
from typing import Any

from jarvis.config import Settings

OLLAMA_URL = "http://127.0.0.1:11434"
# Fields of the original interface that Jarvis has no use for. The pages still expect them.
_FIXED: dict[str, Any] = {
    "reflex": False,
    "incognito_shield": True,
    "client_yolo": False,
    "pixels": False,
    "thumbnails": False,
    "codex_profile": "",
    "claude_profile": "",
    "claude_use_token": False,
    "codex_model": "",
    "claude_model": "",
    "codex_preset": "standard",
    "compatible_protocol": "chat",
    "local_json": True,
    "compatible_json": True,
    "agent_id": "",
    "fish_voice": "",
    "gemini_voice": "Aoede",
    "gemini_locale": "",
    "duplex_voice": "Fola",
    "direct_mic": False,
    "workspace": False,
    "embedding": False,
    "budget": 1.0,
}
_NAMES = {"anthropic": "Anthropic API", "openai": "OpenAI API", "compatible": "Compatible API"}
_SAME = (
    *("local_only", "wake_word", "start_muted", "onboarded", "display_name", "timezone"),
    *("weather_city", "theme", "gestures"),
)
_MODEL_FIELDS = {
    "openai": "openai_model",
    "anthropic": "anthropic_model",
    "compatible": "compatible_model",
    "local": "local_model",
}


def to_prefs(settings: Settings) -> dict[str, Any]:
    local = settings.model_is_local
    server = (settings.llm_provider if local else settings.local_kind) == "local_server"
    return {
        **_FIXED,
        "vessel": "local" if local else settings.llm_provider,
        "voice": "jarvis" if settings.microphone else "text",
        "screen": settings.read_screen,
        "local_protocol": "chat" if server else "ollama",
        "local_url": settings.local_server_url if server else OLLAMA_URL,
        "local_model": settings.local_server_model if server else settings.ollama_model,
        "openai_model": settings.openai_model,
        "anthropic_model": settings.llm_model,
        "compatible_url": settings.compatible_url,
        "compatible_model": settings.compatible_model,
        "mic": "" if settings.input_device is None else str(settings.input_device),
        "control_mode": control_mode(settings),
        **{name: getattr(settings, name) for name in _SAME},
    }


def control_mode(settings: Settings) -> str:
    if settings.read_only:
        return "background"
    return "full" if settings.full_control else "drive"


def to_changes(draft: object, settings: Settings) -> dict[str, Any]:
    """Return the settings that `draft` changes. Raises ValueError if it is not acceptable."""
    now = to_prefs(settings)
    if not isinstance(draft, dict) or draft.keys() != now.keys():
        raise ValueError("Invalid connection settings")
    new = {name: value for name, value in draft.items() if value != now[name]}
    if "control_mode" in new:
        raise ValueError("Choose a control mode in the widget or Session")
    if refused := new.keys() & _FIXED.keys():
        raise ValueError(f"Jarvis does not offer this setting: {', '.join(sorted(refused))}")
    changes = {name: new[name] for name in _SAME if name in new}
    for name, field in (
        ("screen", "read_screen"),
        ("openai_model", "openai_model"),
        ("anthropic_model", "llm_model"),
        ("compatible_url", "compatible_url"),
        ("compatible_model", "compatible_model"),
    ):
        if name in new:
            changes[field] = new[name]
    if "voice" in new:
        if new["voice"] not in {"jarvis", "text"}:
            raise ValueError("Choose a voice service")
        changes["microphone"] = new["voice"] == "jarvis"
    if "mic" in new:
        changes["input_device"] = new["mic"] or None
    if new.keys() & {"vessel", "local_protocol", "local_url", "local_model"}:
        changes |= _model_changes(draft)
    return {name: value for name, value in changes.items() if value != getattr(settings, name)}


def _model_changes(draft: dict[str, Any]) -> dict[str, Any]:
    protocol = draft["local_protocol"]
    if protocol == "ollama":
        if str(draft["local_url"]).rstrip("/").removesuffix("/v1") != OLLAMA_URL:
            raise ValueError(f"Ollama is only used at {OLLAMA_URL}")
        local = {"local_kind": "ollama", "ollama_model": draft["local_model"]}
    elif protocol == "chat":
        local = {
            "local_kind": "local_server",
            "local_server_url": draft["local_url"],
            "local_server_model": draft["local_model"],
        }
    else:
        raise ValueError("Choose Ollama or Chat Completions")
    vessel = draft["vessel"]
    if vessel == "local":
        return {"llm_provider": local["local_kind"], **local}
    if vessel not in _NAMES:
        raise ValueError("Choose an execution model")
    return {"llm_provider": vessel, **local}


def with_choice(settings: Settings, field: object, choice: object) -> dict[str, Any]:
    """Return the preferences after a choice in one of the quick menus."""
    prefs = to_prefs(settings)
    if not isinstance(choice, str):
        raise ValueError("Missing input")
    if field in {"vessel", "voice"}:
        prefs[str(field)] = choice
    elif field == "model":
        prefs[_MODEL_FIELDS[prefs["vessel"]]] = choice
    else:
        raise ValueError("Unknown choice")
    return prefs


def settings_id(prefs: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(prefs, sort_keys=True).encode()).hexdigest()


def executor_name(prefs: dict[str, Any]) -> str:
    vessel = prefs["vessel"]
    name = _NAMES.get(vessel) or ("Ollama" if prefs["local_protocol"] == "ollama" else "Local")
    model = prefs[_MODEL_FIELDS[vessel]]
    return f"{model} · {name}" if model else name


def appearance(theme: str) -> dict[str, Any]:
    return {"theme": theme, "omarchy": None, "omarchy_available": False}
