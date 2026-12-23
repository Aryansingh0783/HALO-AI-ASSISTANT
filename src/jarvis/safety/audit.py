"""Append-only JSONL audit log with redaction."""

import json
import os
import re
import threading
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

from jarvis.safety.policy import Decision, RiskTier

Event = Literal[
    "intent", "ok", "failed", "interrupted", "denied", "blocked", "invalid_args", "unknown_tool"
]
REDACTED = "[redacted]"
_MAX_TEXT = 500
_SECRET_KEY = re.compile(
    r"api[_-]?key|passw(or)?d|pwd|passphrase|secret|token|authorization|credential|cookie", re.I
)
_KEY_SHAPE = (
    r"-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----.*?"
    r"(?:-----END [A-Z ]*PRIVATE KEY(?: BLOCK)?-----|\Z)"
    r"|\b[sr]k[-_][\w-]{16,}|\bgh[pousr]_\w{20,}|\bAKIA[A-Z0-9]{16}\b"
    r"|\bgithub_pat_\w{20,}|\bglpat-[\w-]{16,}|\bxox[a-z]-[\w-]{10,}|\bAIza[\w-]{30,}"
    # Tried once per run of characters, or crafted text could stall the search.
    r"|(?<![\w-])(?>[\w-]*?\beyJ)[\w-]+\.[\w-]+\.[\w-]+"
    r"|(?<=://)[^/\s:@]+:[^/\s@]+(?=@)"
    r"|(?i:\bbearer\s+)\S+"
)
_AFTER_NAME = (
    # A longer name such as client_secret_v2 counts only before ":" or "=", to spare plain speech.
    r"(?i:(?:password|passphrase|pwd|api[ _-]?key|secret|token)"
    r"(?:[\w-]{0,40}[\"']?\s*[:=]|[\"']?\s*is\b\s*:?))"
)
_SECRET_VALUE = re.compile(rf"{_KEY_SHAPE}|{_AFTER_NAME}[^\r\n]+", re.S)
# For text that people read again. Only a word that looks like a password goes, so that plain
# sentences and code such as "token = tokens[0]" stay whole.
_SECRET_WORD = re.compile(
    rf"{_KEY_SHAPE}|({_AFTER_NAME}[ \t\"'`]*)"
    r"(?![A-Za-z_][\w.]*[(\[])(?=\S{0,200}[\d!@#%^&+])\S{6,}",
    re.S,
)


def contains_secret(text: str) -> bool:
    """Whether the text seems to hold a password, key or token. Best effort."""
    return _SECRET_VALUE.search(text) is not None


def redact(text: str, secrets: Iterable[str] = ()) -> str:
    """Return the text without `secrets` and without what looks like a password, key or token."""
    for secret in secrets:
        text = text.replace(secret, REDACTED)
    return _SECRET_VALUE.sub(REDACTED, text)


def redact_words(text: str, secrets: Iterable[str] = ()) -> str:
    """Like `redact`, but it spares the rest of the line."""
    for secret in secrets:
        text = text.replace(secret, REDACTED)
    return _SECRET_WORD.sub(lambda found: (found[1] or "") + REDACTED, text)


class AuditError(RuntimeError):
    """The record was not durably written."""


class AuditRecord(BaseModel):
    call_id: str
    event: Event
    tool: str
    transcript: str
    args: Any = None
    tier: RiskTier | None = None
    decision: Decision | None = None
    approval: str | None = None
    detail: str | None = None


class AuditLogger:
    """`on_write` gets every record after it was written, with the same redaction."""

    # Shared, because the windows and the voice loop write to the same file.
    _lock = threading.Lock()

    def __init__(
        self,
        path: Path,
        secrets: Iterable[str] = (),
        on_write: Callable[[AuditRecord], None] = lambda _: None,
    ) -> None:
        self._path = path
        self._on_write = on_write
        self._secrets = sorted((s for s in secrets if s), key=len, reverse=True)

    def write(self, record: AuditRecord) -> None:
        try:
            body = {
                "ts": datetime.now(UTC).isoformat(),
                **{key: self._redact(value) for key, value in record.model_dump().items()},
            }
            line = json.dumps(body).encode("ascii") + b"\n"
            with self._lock:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                with self._path.open("a+b") as file:
                    if file.seek(0, os.SEEK_END):
                        file.seek(-1, os.SEEK_END)
                        if file.read(1) != b"\n":
                            line = b"\n" + line
                    file.write(line)
                    file.flush()
                    os.fsync(file.fileno())
        except Exception as exc:
            raise AuditError(f"Audit write failed: {type(exc).__name__}") from exc
        self._on_write(AuditRecord.model_validate(body))

    def _redact(self, value: object) -> object:
        if isinstance(value, str):
            value = redact(value, self._secrets)
            return value if len(value) <= _MAX_TEXT else value[:_MAX_TEXT] + "[truncated]"
        if isinstance(value, Mapping):
            return {
                str(self._redact(str(key))): REDACTED
                if _SECRET_KEY.search(str(key))
                else self._redact(item)
                for key, item in value.items()
            }
        if isinstance(value, list | tuple):
            return [self._redact(item) for item in value]
        if value is None or isinstance(value, bool | int | float):
            return value
        return f"<{type(value).__name__}>"
