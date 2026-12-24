"""What the pages do besides requests: research, images, code and files.

They are tools like all others, so each one is checked, logged and can be blocked.
"""

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Literal

from pydantic import Field

from jarvis.actions.registry import ActionResult, ToolParams, ToolSpec
from jarvis.audio.interfaces import SpeechError
from jarvis.audio.models import download
from jarvis.brain.provider import LLMError, LLMProvider, RequestCancelled
from jarvis.safety.policy import RiskTier
from jarvis.services.code import propose_change
from jarvis.services.research import Table, research
from jarvis.services.studio import create_image
from jarvis.vision.hands import missing_hand_files

MAX_SOURCE = 24_576
_MODEL_ROWS = 20

Cancelled = Callable[[], bool]


class ResearchParams(ToolParams):
    query: str = Field(min_length=1, max_length=4000)
    mode: Literal["auto", "search", "scrape", "extract", "dataset"] = "auto"
    limit: int = Field(default=5, ge=1, le=20)
    columns: str = Field(default="", max_length=1000)


class ImageParams(ToolParams):
    prompt: str = Field(min_length=1, max_length=4000)
    ratio: Literal["16:9", "1:1", "9:16", "4:5"] = "16:9"
    size: Literal["1K", "4K"] = "1K"


class CodeParams(ToolParams):
    request: str = Field(min_length=1, max_length=4000)
    source: str = Field(max_length=MAX_SOURCE)


class ExportParams(ToolParams):
    path: str
    size: int


class DownloadParams(ToolParams):
    path: str
    size: int


class WindowsSettingsParams(ToolParams):
    page: Literal["microphone", "camera"]


def _explained[P: ToolParams](
    run: Callable[[P], ActionResult],
) -> Callable[[P], ActionResult]:
    """Pass on why a service failed, which the registry would leave out."""

    def explained(params: P) -> ActionResult:
        try:
            return run(params)
        except RequestCancelled:
            return ActionResult(ok=False, message="Stopped.")
        except LLMError as exc:
            return ActionResult(ok=False, message=str(exc))

    return explained


def research_spec(
    key: str, deliver: Callable[[Table], None], cancelled: Cancelled, tier: RiskTier
) -> ToolSpec[ResearchParams]:
    def run(params: ResearchParams) -> ActionResult:
        table = research(
            key, params.query, params.mode, params.limit, params.columns, cancelled=cancelled
        )
        deliver(table)
        return ActionResult(
            ok=True,
            message=f"Found {len(table.rows)} results. They are on the Research page.",
            data=table.model_copy(update={"rows": table.rows[:_MODEL_ROWS]}).model_dump(
                mode="json"
            ),
        )

    return ToolSpec(
        name="research_web",
        description="Search or read public web pages with Firecrawl, and return the results.",
        params=ResearchParams,
        tier=tier,
        handler=_explained(run),
        outside_text=True,
    )


def image_spec(
    key: str,
    deliver: Callable[[str, ImageParams], None],
    cancelled: Cancelled,
    tier: RiskTier,
    reference: str | None = None,
) -> ToolSpec[ImageParams]:
    def run(params: ImageParams) -> ActionResult:
        image = create_image(
            key, params.prompt, params.ratio, params.size, reference, cancelled=cancelled
        )
        deliver(image, params)
        return ActionResult(ok=True, message="The image is ready in Studio.")

    return ToolSpec(
        name="create_image",
        description="Create an image with Google's paid image model. It opens in Studio.",
        params=ImageParams,
        tier=tier,
        handler=_explained(run),
        # Each image costs money.
    )


def code_spec(provider: LLMProvider, deliver: Callable[[str], None]) -> ToolSpec[CodeParams]:
    def run(params: CodeParams) -> ActionResult:
        deliver(propose_change(provider, params.source, params.request))
        return ActionResult(ok=True, message="The proposal is ready.")

    return ToolSpec(
        name="propose_code",
        description="Ask the chosen model for a changed copy of the given code. Writes nothing.",
        params=CodeParams,
        tier=RiskTier.LOW,
        handler=_explained(run),
        unlogged=frozenset({"source", "request"}),
    )


def export_spec(content: bytes) -> ToolSpec[ExportParams]:
    def run(params: ExportParams) -> ActionResult:
        # "x", so that no file is ever replaced.
        with Path(params.path).open("xb") as file:
            file.write(content)
        return ActionResult(ok=True, message="Saved.")

    return ToolSpec(
        name="save_export",
        description="Save a copy from one of Jarvis's pages in the Downloads folder.",
        params=ExportParams,
        tier=RiskTier.LOW,
        handler=run,
    )


def hand_models_spec(models_dir: Path, cancelled: Cancelled) -> ToolSpec[DownloadParams]:
    def stop_if_asked(_: int) -> None:
        if cancelled():
            raise SpeechError("Stopped.")

    def run(params: DownloadParams) -> ActionResult:
        try:
            for file in missing_hand_files(models_dir):
                download(file, models_dir, stop_if_asked)
        except SpeechError as exc:
            return ActionResult(ok=False, message=str(exc))
        return ActionResult(ok=True, message="Hand tracking is ready.")

    return ToolSpec(
        name="download_hand_models",
        description="Download the two files that find a hand in the camera picture.",
        params=DownloadParams,
        tier=RiskTier.LOW,
        handler=run,
    )


def windows_settings_spec(open_page: Callable[[str], None]) -> ToolSpec[WindowsSettingsParams]:
    pages: Mapping[str, str] = {
        "microphone": "ms-settings:privacy-microphone",
        "camera": "ms-settings:privacy-webcam",
    }

    def run(params: WindowsSettingsParams) -> ActionResult:
        open_page(pages[params.page])
        return ActionResult(ok=True, message="Opened Windows Settings.")

    return ToolSpec(
        name="open_windows_settings",
        description="Open one page of Windows Settings.",
        params=WindowsSettingsParams,
        tier=RiskTier.LOW,
        handler=run,
    )


def model_tools(
    keys: Mapping[str, str],
    on_table: Callable[[Table], None],
    on_image: Callable[[str, ImageParams], None],
    cancelled: Cancelled,
) -> list[ToolSpec[Any]]:
    """What the model may also ask for. A query can carry data out, and an image costs money."""
    tools: list[ToolSpec[Any]] = []
    if key := keys.get("firecrawl"):
        tools.append(research_spec(key, on_table, cancelled, RiskTier.SENSITIVE))
    if key := keys.get("google"):
        tools.append(image_spec(key, on_image, cancelled, RiskTier.SENSITIVE))
    return tools
