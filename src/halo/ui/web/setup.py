"""The Set-up page: what this PC can do, what is missing, and getting it."""

import time
from collections.abc import Callable, Sequence
from typing import Any, Literal

from halo.actions.registry import ActionResult, ToolParams, ToolSpec
from halo.audio.interfaces import SpeechError
from halo.audio.models import MODEL_FILES, ModelFile, download, missing_files, remove_damaged
from halo.brain.provider import LLMError, RequestCancelled
from halo.config import Settings
from halo.safety.policy import RiskTier
from halo.services import pc
from halo.vision.hands import HAND_FILES

Cancelled = Callable[[], bool]
Progress = Callable[[int, int], None]

FILES: dict[str, Sequence[ModelFile]] = {"speech": MODEL_FILES, "hands": HAND_FILES}
_TELL_S = 0.25


class GetFilesParams(ToolParams):
    part: Literal["speech", "hands"]


class GetModelParams(ToolParams):
    model: str


class NoParams(ToolParams):
    pass


class AutostartParams(ToolParams):
    on: bool


def is_ready(settings: Settings, part: str) -> bool:
    return not missing_files(settings.models_dir, FILES[part])


def _has(models: Sequence[str], name: str) -> bool:
    return (name if ":" in name else f"{name}:latest") in models


def status(settings: Settings, ollama: pc.Ollama) -> dict[str, Any]:
    """What the page shows. Takes up to a few seconds, so only for jobs."""
    hardware = pc.read_hardware(settings.data_dir)
    models = ollama.models()
    uses_ollama = settings.llm_provider == "ollama"
    model = settings.ollama_model
    offered = next((m for m in (pc.LARGE, pc.SMALL) if m.name == model), hardware.model)
    if model == pc.LARGE.name:
        # The default, which only a PC with enough graphics memory should keep.
        offered = hardware.model
    ready = models is not None and _has(models, model)
    return {
        "pc": {
            "memory": hardware.memory_gb,
            "gpu": hardware.gpu,
            "gpu_memory": hardware.gpu_memory_gb,
            "free": hardware.free_gb,
            "advice": hardware.advice,
        },
        **{
            part: {
                "ready": is_ready(settings, part),
                "size": sum(file.size for file in missing_files(settings.models_dir, files)),
            }
            for part, files in FILES.items()
        },
        "model": {
            "used": uses_ollama,
            "installed": models is not None or ollama.program() is not None,
            "running": models is not None,
            "ready": ready,
            "name": model if ready else offered.name,
            "size": 0 if ready else offered.size,
        },
        "vision": {
            "ready": models is not None and _has(models, settings.vision_model),
            "size": pc.VISION.size if settings.vision_model == pc.VISION.name else 0,
        },
        "autostart": pc.starts_with_windows() if pc.autostart_command() else None,
    }


def _paced(progress: Progress) -> Progress:
    last = 0.0

    def tell(done: int, total: int) -> None:
        nonlocal last
        now = time.monotonic()
        if done >= total or now - last >= _TELL_S:
            last = now
            progress(done, total)

    return tell


def files_spec(
    settings: Settings, progress: Progress, cancelled: Cancelled
) -> ToolSpec[GetFilesParams]:
    def run(params: GetFilesParams) -> ActionResult:
        folder, files = settings.models_dir, missing_files(settings.models_dir, FILES[params.part])
        total, before = sum(file.size for file in files), 0
        tell = _paced(progress)

        def moved(received: int) -> None:
            if cancelled():
                raise SpeechError("Paused. Press Download to go on.")
            tell(before + received, total)

        try:
            for file in files:
                download(file, folder, moved)
                before += file.size
        except SpeechError as exc:
            return ActionResult(ok=False, message=str(exc))
        return ActionResult(ok=True, message="Downloaded and checked.")

    return ToolSpec(
        name="download_files",
        description="Download the pinned speech or hand tracking files from huggingface.co.",
        params=GetFilesParams,
        tier=RiskTier.LOW,
        handler=run,
    )


def model_spec(
    ollama: pc.Ollama, progress: Progress, cancelled: Cancelled
) -> ToolSpec[GetModelParams]:
    def run(params: GetModelParams) -> ActionResult:
        try:
            if not ollama.start(cancelled):
                return ActionResult(ok=False, message="Ollama does not start. Install it first.")
            ollama.pull(params.model, _paced(progress), cancelled)
        except RequestCancelled:
            return ActionResult(ok=False, message="Paused. Press Download to go on.")
        except (LLMError, ValueError) as exc:
            return ActionResult(ok=False, message=str(exc))
        return ActionResult(ok=True, message=f"{params.model} is ready.")

    return ToolSpec(
        name="download_model",
        description="Let Ollama on this PC download a model.",
        params=GetModelParams,
        tier=RiskTier.LOW,
        handler=run,
    )


def start_spec(ollama: pc.Ollama, cancelled: Cancelled) -> ToolSpec[NoParams]:
    def run(_: NoParams) -> ActionResult:
        if ollama.start(cancelled):
            return ActionResult(ok=True, message="Ollama is running.")
        return ActionResult(ok=False, message="Ollama does not start. Is it installed?")

    return ToolSpec(
        name="start_ollama",
        description="Start the installed Ollama, which runs the local AI.",
        params=NoParams,
        tier=RiskTier.LOW,
        handler=run,
    )


def repair_spec(settings: Settings, cancelled: Cancelled) -> ToolSpec[NoParams]:
    def run(_: NoParams) -> ActionResult:
        files = [file for group in FILES.values() for file in group]
        try:
            damaged = remove_damaged(settings.models_dir, files, cancelled)
        except SpeechError as exc:
            return ActionResult(ok=False, message=str(exc))
        if damaged:
            return ActionResult(
                ok=True, message=f"Removed {len(damaged)} damaged files. Download them again."
            )
        return ActionResult(ok=True, message="All downloaded files are intact.")

    return ToolSpec(
        name="check_files",
        description="Check the downloaded files, and remove damaged ones.",
        params=NoParams,
        tier=RiskTier.LOW,
        handler=run,
    )


def autostart_spec() -> ToolSpec[AutostartParams]:
    def run(params: AutostartParams) -> ActionResult:
        try:
            pc.start_with_windows(params.on)
        except (OSError, ValueError) as exc:
            return ActionResult(ok=False, message=f"Could not change it: {exc}")
        return ActionResult(ok=True, message="Saved.")

    return ToolSpec(
        name="set_autostart",
        description="Choose whether Halo starts with Windows.",
        params=AutostartParams,
        tier=RiskTier.LOW,
        handler=run,
    )
