"""Which files the tools may touch."""

import os
import re
import stat
import time
import unicodedata
from collections.abc import Callable, Iterable, Iterator, Sequence
from pathlib import Path, PureWindowsPath

from jarvis.safety.policy import Refusal

# Dotted names such as .ssh, .env and .git are blocked as a group.
_BLOCKED_NAME = re.compile(
    r"\..*"
    r"|appdata|application data|local settings|user data|login data.*|web data"
    r"|\$.*|system volume information"
    r"|id_(rsa|dsa|ecdsa|ed25519).*|ntuser.*|.*credential.*|.*password.*|.*passphrase.*"
    r"|(key[34]|signons|cookies)\.(db|sqlite)|logins\.json|cookies|wallet\.dat"
    r"|.*\.(kdbx?|pem|key|pfx|p12|ppk|jks|keystore|env|opvault|agilekeychain|1pux)",
    re.I,
)
_INVALID_CHARACTERS = re.compile(r'[\x00-\x1f<>"|?*]')
_HIDDEN = stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM
_MAX_SCANNED = 100_000
_MAX_SCAN_S = 5.0


def _comparable(name: str) -> str:
    # Files from a Mac can store an accent as a separate character.
    return unicodedata.normalize("NFC", name).casefold()


def is_sensitive(names: Iterable[str]) -> bool:
    return any(_BLOCKED_NAME.fullmatch(name) for name in names)


def _is_hidden(path: Path) -> bool:
    try:
        return bool(path.stat().st_file_attributes & _HIDDEN)
    except FileNotFoundError:
        return False
    except OSError:
        return True


def parse_path(text: str) -> PureWindowsPath:
    """Accept only paths that Windows cannot read as anything else. Raises Refusal."""
    path = PureWindowsPath(text)
    names = path.parts[1:] if path.anchor else path.parts
    is_drive_path = bool(re.fullmatch(r"[A-Za-z]:\\", path.anchor))
    if not names or not (is_drive_path or not path.anchor):
        raise Refusal("must be a file name or a full path on a local drive")
    # Windows drops trailing dots and spaces, and reads "name:stream" as hidden data in a file.
    if _INVALID_CHARACTERS.search(text) or any(
        name == ".." or ":" in name or name.endswith((".", " ")) for name in names
    ):
        raise Refusal("contains a part that is not allowed")
    if PureWindowsPath(names[-1]).is_reserved():
        raise Refusal("is a name that Windows reserves")
    return path


class FileSandbox:
    """Limits paths to `roots`, where a relative path may start in any of them.

    `protected` folders stay off limits even inside a root, except for `workspace`, a root of
    Jarvis's own.
    """

    def __init__(
        self, workspace: Path, roots: Sequence[Path] = (), protected: Sequence[Path] = ()
    ) -> None:
        self._workspace = workspace.resolve()
        self._roots = list(dict.fromkeys([self._workspace, *(root.resolve() for root in roots)]))
        self._protected = [folder.resolve() for folder in protected]

    def __str__(self) -> str:
        return ", ".join(map(str, self._roots))

    def _allows(self, path: Path) -> bool:
        """Check a path whose links are already resolved."""
        if any(path.is_relative_to(folder) for folder in self._protected) and not (
            path.is_relative_to(self._workspace)
        ):
            return False
        return any(
            path != root
            and path.is_relative_to(root)
            and not is_sensitive(path.relative_to(root).parts)
            and not any(
                _is_hidden(part)
                for part in (path, *path.parents)
                if part.is_relative_to(root) and part != root
            )
            for root in self._roots
        )

    def _candidates(self, text: str) -> list[Path]:
        path = parse_path(text)
        return [Path(path)] if path.anchor else [root / path for root in self._roots]

    def existing_file(self, text: str) -> Path:
        """Return the real path of a file. Raises Refusal if it is missing or off limits."""
        found: dict[Path, None] = {}
        for candidate in self._candidates(text):
            try:
                real = candidate.resolve(strict=True)
                if self._allows(real) and real.is_file():
                    found[real] = None
            except OSError:
                continue
        if not found:
            raise Refusal(f"there is no such file that may be used in {self}")
        if len(found) > 1:
            raise Refusal(f"matches several files: {', '.join(map(str, found))}")
        return next(iter(found))

    def new_file(self, text: str) -> Path:
        """Return the real path for a new file. Raises Refusal if it may not be created."""
        for candidate in self._candidates(text):
            folder = candidate.parent.resolve()
            real = folder / candidate.name
            if self._allows(real) and (folder.is_dir() or folder in self._roots):
                if os.path.lexists(real):
                    raise Refusal("that file already exists")
                return real
        raise Refusal(f"must be in an existing folder that may be used in {self}")

    def search(self, text: str, cancelled: Callable[[], bool]) -> Iterator[Path]:
        """Yield files whose name contains `text`, giving up when it takes too long."""
        wanted = _comparable(text)
        deadline = time.monotonic() + _MAX_SCAN_S
        seen: set[Path] = set()
        scanned = 0

        def check() -> None:
            if cancelled() or scanned > _MAX_SCANNED or time.monotonic() > deadline:
                raise TimeoutError

        def allows(folder: Path) -> bool:
            check()
            return self._allows(folder)

        for root in self._roots:
            for folder, folders, files in os.walk(root):
                scanned += len(files) + 1
                check()
                folders[:] = [name for name in folders if allows(Path(folder, name))]
                for name in files:
                    if wanted not in _comparable(name):
                        continue
                    check()
                    try:
                        real = self.existing_file(str(Path(folder, name)))
                    except Refusal:
                        continue
                    if real not in seen:
                        seen.add(real)
                        yield real
