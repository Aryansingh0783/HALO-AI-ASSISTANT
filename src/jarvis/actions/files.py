"""Opening, finding, creating and renaming files inside the allowed folders. Nothing deletes."""

import os
import re
from collections.abc import Callable
from pathlib import Path, PureWindowsPath
from typing import Any

from pydantic import Field, field_validator, model_validator

from jarvis.actions.registry import ActionResult, ToolParams, ToolSpec
from jarvis.actions.text import plain_text
from jarvis.actions.windows import OSBackend
from jarvis.safety.policy import Refusal, RiskTier
from jarvis.safety.sandbox import FileSandbox, is_sensitive, parse_path

# Opening a file runs its default app, so programs, scripts, shortcuts and web pages are left out.
_OPENABLE = re.compile(
    r"\.(txt|md|log|csv|rtf|pdf|docx|xlsx|pptx|odt|ods|odp|png|jpe?g|gif|bmp|webp"
    r"|mp3|wav|flac|m4a|ogg|mp4|mkv|mov|webm)",
    re.I,
)
_CREATABLE = (".txt", ".md", ".csv")
_MAX_RESULTS = 20


def open_file_spec(backend: OSBackend, sandbox: FileSandbox) -> ToolSpec[Any]:
    def check(value: str) -> str:
        path = sandbox.existing_file(value)
        if not _OPENABLE.fullmatch(path.suffix):
            raise Refusal("only documents, pictures, sounds and videos can be opened")
        return str(path)

    class OpenFileParams(ToolParams):
        path: str = Field(max_length=1000, description="Full path from search_files, or a name.")

        @field_validator("path")
        @classmethod
        def _check(cls, value: str) -> str:
            return check(value)

    def run(params: OpenFileParams) -> ActionResult:
        path = check(params.path)
        backend.open_with_default_app(path)
        return ActionResult(ok=True, message=f"Asked Windows to open {Path(path).name}.")

    return ToolSpec(
        name="open_file",
        description=f"Open a document, picture, sound or video from: {sandbox}.",
        params=OpenFileParams,
        tier=RiskTier.LOW,
        handler=run,
        subject=lambda params: Path(params.path).stem,
    )


def search_files_spec(sandbox: FileSandbox, cancelled: Callable[[], bool]) -> ToolSpec[Any]:
    class SearchFilesParams(ToolParams):
        name: str = Field(min_length=1, max_length=100, description="Part of the file name.")

    def run(params: SearchFilesParams) -> ActionResult:
        found: list[str] = []
        note = ""
        try:
            for path in sandbox.search(params.name, cancelled):
                if len(found) == _MAX_RESULTS:
                    note = " There are more."
                    break
                found.append(str(path))
        except TimeoutError:
            note = " The search stopped early, so there may be more."
        files = "file" if len(found) == 1 else "files"
        return ActionResult(ok=True, message=f"Found {len(found)} {files}.{note}", data=[*found])

    return ToolSpec(
        name="search_files",
        description=f"Find files by part of their name, not their contents, in: {sandbox}.",
        params=SearchFilesParams,
        tier=RiskTier.LOW,
        handler=run,
        subject=lambda _: "",
        outside_text=True,
    )


def create_file_spec(sandbox: FileSandbox) -> ToolSpec[Any]:
    def check(value: str) -> str:
        path = sandbox.new_file(value)
        if path.suffix.lower() not in _CREATABLE:
            raise Refusal(f"must end in {', '.join(_CREATABLE)}")
        return str(path)

    class CreateFileParams(ToolParams):
        path: str = Field(max_length=1000, description="File name, or full path, to create.")
        content: str = Field(default="", max_length=2000)

        @field_validator("path")
        @classmethod
        def _check(cls, value: str) -> str:
            return check(value)

        @field_validator("content")
        @classmethod
        def _require_text(cls, value: str) -> str:
            return plain_text(value)

    def run(params: CreateFileParams) -> ActionResult:
        path = Path(check(params.path))
        # Only ever creates an allowed folder itself, as any other parent must exist.
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as file:
            file.write(params.content)
        return ActionResult(ok=True, message=f"Created {path.name}.")

    return ToolSpec(
        name="create_file",
        description=(
            f"Create a new text file ({', '.join(_CREATABLE)}) in: {sandbox}. "
            "It never replaces a file."
        ),
        params=CreateFileParams,
        tier=RiskTier.SENSITIVE,
        handler=run,
        subject=lambda params: Path(params.path).stem,
        irreversible="Jarvis cannot delete the file again.",
        unlogged=frozenset({"content"}),
    )


def rename_file_spec(sandbox: FileSandbox) -> ToolSpec[Any]:
    def target(path: Path, new_name: str) -> Path:
        if len(parse_path(new_name).parts) != 1 or PureWindowsPath(new_name).name != new_name:
            raise Refusal("new_name must be a name without a folder")
        if is_sensitive([new_name]):
            raise Refusal("new_name is not allowed")
        renamed = path.with_name(new_name)
        # A new type could turn a text file into a program.
        if renamed.suffix.lower() != path.suffix.lower():
            raise Refusal(f"new_name must end in {path.suffix or 'no file type'}")
        if os.path.lexists(renamed) and not renamed.samefile(path):
            raise Refusal("a file with that name already exists")
        return renamed

    class RenameFileParams(ToolParams):
        path: str = Field(max_length=1000, description="Full path from search_files, or a name.")
        new_name: str = Field(max_length=200, description="New name with the same file type.")

        @field_validator("path")
        @classmethod
        def _check(cls, value: str) -> str:
            return str(sandbox.existing_file(value))

        @model_validator(mode="after")
        def _check_target(self) -> "RenameFileParams":
            target(Path(self.path), self.new_name)
            return self

    def run(params: RenameFileParams) -> ActionResult:
        path = sandbox.existing_file(params.path)
        # On Windows this fails, rather than replaces, if the target appeared in the meantime.
        path.rename(target(path, params.new_name))
        return ActionResult(ok=True, message=f"Renamed {path.name} to {params.new_name}.")

    return ToolSpec(
        name="rename_file",
        description=f"Rename a file, without moving it, in: {sandbox}.",
        params=RenameFileParams,
        tier=RiskTier.SENSITIVE,
        handler=run,
        subject=lambda params: Path(params.path).stem,
    )
