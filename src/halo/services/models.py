"""Opening, listing and testing the model that the user chose."""

import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import httpx2

from halo.brain.interrupt import interruptible
from halo.brain.openai_provider import NAMES, OPENAI_URL, Kind, OpenAIProvider, connect
from halo.brain.provider import LLMError, LLMProvider, never_cancelled
from halo.config import DEVICE_ONLY, ENV_PATH, Settings, is_cloud_name, is_model_name
from halo.credentials import load_key
from halo.safety.audit import contains_secret
from halo.services.http import StatusError, request_json

_OLLAMA = "http://127.0.0.1:11434"
_LIST_TIMEOUT = httpx2.Timeout(12, connect=5)
_MAX_MODELS = 2_000

if TYPE_CHECKING:
    from halo.brain.eyes import Eyes


def provider_key(settings: Settings) -> str | None:
    """Return the key that the chosen model needs. Reads no key for a model through Ollama."""
    match settings.llm_provider:
        case "anthropic":
            if settings.anthropic_api_key:
                return settings.anthropic_api_key.get_secret_value()
            return load_key("anthropic")
        case "openai":
            return load_key("openai")
        case "compatible":
            return load_key("compatible", settings.compatible_url)
        case "local_server":
            return load_key("local", settings.local_server_url)
    return None


def _ready_key(settings: Settings, key: str | None) -> str | None:
    """Return the key to use. Raises ValueError if this model must not or cannot be used."""
    # Checked again, because `model_copy` skips the checks of the settings.
    if settings.local_only and not settings.model_is_local:
        raise ValueError(DEVICE_ONLY)
    key = key or provider_key(settings)
    if key or settings.model_is_local:
        return key
    if settings.llm_provider == "anthropic":
        raise ValueError(
            "No Anthropic API key. Add one in the settings window of `halo ui`, or set "
            f"ANTHROPIC_API_KEY in {ENV_PATH}. "
            "Or choose the free model on this PC there. To try Halo without a model, add --mock."
        )
    name = "OpenAI" if settings.llm_provider == "openai" else settings.compatible_url
    raise ValueError(
        f"No API key for {name}. Add one in the settings of `halo ui`, "
        "or choose the free model on this PC there."
    )


def _endpoint(settings: Settings) -> tuple[Kind, str, str]:
    if settings.llm_provider == "openai":
        return "openai", OPENAI_URL, settings.openai_model
    if settings.llm_provider == "compatible":
        return "compatible", settings.compatible_url, settings.compatible_model
    return "local", settings.local_server_url, settings.local_server_model


def open_provider(
    settings: Settings,
    cancelled: Callable[[], bool] = never_cancelled,
    key: str | None = None,
    *,
    transport: httpx2.BaseTransport | None = None,
) -> LLMProvider:
    """Return the chosen model, never another one. Raises ValueError with what to do.

    `key` is used instead of the saved one.
    """
    key = _ready_key(settings, key)
    if settings.llm_provider == "ollama":
        from halo.brain.ollama_provider import OllamaProvider

        options: dict[str, Any] = {"transport": transport} if transport else {}
        return OllamaProvider(
            settings.ollama_model,
            keep_loaded_minutes=settings.ollama_keep_minutes,
            cancelled=cancelled,
            **options,
        )
    if settings.llm_provider == "anthropic":
        from halo.brain.anthropic_provider import AnthropicProvider, build_client

        extra = [_anthropic_http(transport)] if transport else []
        return AnthropicProvider(build_client(key or "", *extra), settings.llm_model, cancelled)
    kind, base_url, model = _endpoint(settings)
    if not model:
        raise ValueError("Choose the model of the server on this PC in the settings first.")
    return OpenAIProvider(kind, base_url, model, key, cancelled=cancelled, transport=transport)


def open_eyes(
    settings: Settings,
    provider: LLMProvider,
    cancelled: Callable[[], bool] = never_cancelled,
) -> "Eyes":
    """Return what looks at the screen. Pictures only go where the requests go."""
    from halo.brain.eyes import Eyes
    from halo.brain.ollama_provider import OllamaProvider

    if settings.llm_provider != "ollama":
        return Eyes(provider)
    # Dropped soon, because both models rarely fit into the graphics memory.
    helper = OllamaProvider(settings.vision_model, keep_loaded_minutes=2, cancelled=cancelled)
    return Eyes(provider, helper)


def _anthropic_http(transport: httpx2.BaseTransport) -> Any:
    import anthropic

    return anthropic.DefaultHttpxClient(transport=transport)


def list_models(
    settings: Settings,
    *,
    cancelled: Callable[[], bool] = never_cancelled,
    transport: httpx2.BaseTransport | None = None,
) -> list[str]:
    """Return the names of the models to choose from. Raises LLMError."""
    try:
        key = _ready_key(settings, None)
    except ValueError as exc:
        raise LLMError(str(exc)) from exc
    if settings.llm_provider == "anthropic":
        found = interruptible(lambda: _anthropic_models(key or "", transport), cancelled)
    else:
        found = _listed_models(settings, key, cancelled, transport)
    local = settings.model_is_local
    names = {
        name
        for name in found[:_MAX_MODELS]
        if is_model_name(name) and not contains_secret(name) and not (local and is_cloud_name(name))
    }
    if not names:
        raise LLMError("No models were listed. Install one, or enter its name.")
    return sorted(names, key=str.casefold)


def _listed_models(
    settings: Settings,
    key: str | None,
    cancelled: Callable[[], bool],
    transport: httpx2.BaseTransport | None,
) -> list[str]:
    if settings.llm_provider == "ollama":
        name, base_url, path = "Ollama", _OLLAMA, "/api/tags"
    else:
        kind, base_url, _ = _endpoint(settings)
        name, path = NAMES[kind], "models"
    client = connect(base_url, key, local=settings.model_is_local, transport=transport)
    client.timeout = _LIST_TIMEOUT
    try:
        data = interruptible(lambda: request_json(client, "GET", path, service=name), cancelled)
    except StatusError as exc:
        if exc.status == 404:
            raise LLMError(f"{name} has no list of models. Enter the name of one.") from exc
        raise
    finally:
        client.close()
    entries = data.get("data") or data.get("models") if isinstance(data, dict) else data
    if not isinstance(entries, list):
        raise LLMError(f"{name} has no list of models. Enter the name of one.")
    names = []
    for entry in entries:
        if isinstance(entry, dict):
            # Ollama lists models that run on its own servers together with the installed ones.
            if entry.get("remote_model") or entry.get("remote_host"):
                continue
            entry = entry.get("id") or entry.get("name") or entry.get("model")
        if isinstance(entry, str):
            names.append(entry)
    return names


def _anthropic_models(key: str, transport: httpx2.BaseTransport | None) -> list[str]:
    import anthropic

    from halo.brain.anthropic_provider import build_client

    extra = [_anthropic_http(transport)] if transport else []
    try:
        page = build_client(key, *extra).models.list(limit=1000, timeout=12)
        return [str(model.id) for model in page.data]
    except anthropic.AuthenticationError as exc:
        raise LLMError("The Anthropic API key was rejected.") from exc
    except anthropic.APIStatusError as exc:
        raise LLMError(f"The Anthropic API returned error {exc.status_code}.") from exc
    except anthropic.AnthropicError as exc:
        raise LLMError("Could not reach the Anthropic API. Check the connection.") from exc
    except (ValueError, TypeError, AttributeError) as exc:
        raise LLMError("The Anthropic API sent an unreadable answer.") from exc


def test_model(
    settings: Settings,
    *,
    cancelled: Callable[[], bool] = never_cancelled,
    transport: httpx2.BaseTransport | None = None,
) -> int:
    """Ask the model one short question and return how long it took, in ms. Raises LLMError.

    An online model charges for this.
    """
    try:
        provider = open_provider(settings, cancelled, transport=transport)
    except ValueError as exc:
        raise LLMError(str(exc)) from exc
    start = time.perf_counter()
    message = provider.complete(
        system="This is a connection test. Answer with the single word OK.",
        messages=[{"role": "user", "content": "Are you there?"}],
        # Halo cannot do much with a model that refuses tools.
        tools=[
            {
                "name": "ready",
                "description": "Not needed for this test.",
                "input_schema": {"type": "object", "properties": {}},
            }
        ],
    )
    if not message.content:
        raise LLMError("The model answered with nothing.")
    return max(1, round((time.perf_counter() - start) * 1000))


# So that pytest does not take it for a test where it is imported.
test_model.__test__ = False  # type: ignore[attr-defined]
