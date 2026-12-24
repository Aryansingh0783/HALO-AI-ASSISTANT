"""Finding and opening the apps that are installed on this PC."""

import difflib
import re
import time
from collections.abc import Mapping
from pathlib import PureWindowsPath
from threading import Lock
from typing import Any, NamedTuple

from pydantic import Field, JsonValue, field_validator

from jarvis.actions.registry import ActionResult, ToolParams, ToolSpec
from jarvis.actions.text import is_plain_line
from jarvis.actions.windows import InstalledApp, OSBackend
from jarvis.config import normalize_alias
from jarvis.safety.policy import Refusal, RiskTier

_MAX_NAME = 64
_MAX_SUGGESTED = 8
# A name that is not found may belong to an app that was installed after the last scan.
_RESCAN_S = 10.0
_ALIASES = {
    "file manager": "file explorer",
    "files": "file explorer",
    "explorer": "file explorer",
    "windows explorer": "file explorer",
    "vs code": "visual studio code",
    "vscode": "visual studio code",
    "cmd": "command prompt",
}
_DOCUMENT = re.compile(r"https?://|.*\.(?:html?|pdf|txt|rtf|chm|ini|url|md|docx?)$", re.I)
# The Start menu also lists these beside the apps themselves.
_NOT_AN_APP = re.compile(
    r"\b(?:uninstall|documentation|docs|manuals?|faqs?|read ?me|release notes|web ?site|help)\b"
    r"|^(?:install|license|samples)\b",
    re.I,
)
# Uninstallers that are listed under another name.
_UNINSTALLER = re.compile(r"(?:unins\d*|uninst(?:all(?:er)?)?|msiexec)\.exe", re.I)
# Windows gives no program file for File Explorer.
_EXPLORER = "Microsoft.Windows.Explorer"
# These apps hand their windows to another program.
_WINDOW_PROGRAMS = {"steam.exe": "steamwebhelper.exe", "launcherpatcher.exe": "launcher.exe"}


class App(NamedTuple):
    name: str
    # A program file that the user chose, or else the name Windows has for an installed app.
    path: str = ""
    id: str = ""
    programs: frozenset[str] = frozenset()


def _key(name: str) -> str:
    # So that Notepad++ is not Notepad.
    name = name.casefold().replace("+", " plus ")
    return " ".join("".join(c if c.isalnum() else " " for c in name).split())


def _wanted(spoken: str) -> str:
    """Drop what people say around the name of an app."""
    key = _key(spoken)
    match = re.fullmatch(r"(?:(?:up|the|my) )*(.+?)(?: (?:app|application|program))?", key)
    key = match[1] if match else key
    return _ALIASES.get(key, key)


def _digits(key: str) -> str:
    return "".join(filter(str.isdigit, key))


def _starts_with_initials(key: str, words: list[str]) -> bool:
    """Whether the request is like "aoe ii" for "Age of Empires II"."""
    initials, *rest = words
    return (
        len(initials) >= 3
        and "".join(word[0] for word in key.split()).startswith(initials)
        and set(rest) <= set(key.split())
    )


def is_openable(app: InstalledApp) -> bool:
    return (
        len(app.name) <= _MAX_NAME
        and is_plain_line(app.name)
        and bool(_key(app.name))
        and not _NOT_AN_APP.search(app.name)
        and not _DOCUMENT.match(app.id)
        and not _DOCUMENT.match(app.target)
        and not _UNINSTALLER.fullmatch(PureWindowsPath(app.target).name)
    )


class AppList:
    """The installed apps, and the programs from the settings, which win over them."""

    def __init__(self, backend: OSBackend, chosen: Mapping[str, str]) -> None:
        self._backend = backend
        self._chosen = {
            _key(name) or name: App(
                name, path=path, programs=frozenset({PureWindowsPath(path).name.lower()})
            )
            for name, path in chosen.items()
        }
        self._apps: dict[str, App] = {}
        self._scanned: float | None = None
        self._lock = Lock()

    def _scan(self) -> None:
        now = time.monotonic()
        with self._lock:
            if self._scanned is not None and now - self._scanned < _RESCAN_S:
                return
            try:
                found = self._backend.installed_apps()
            except OSError:
                # What was found before still works.
                found = []
            apps = dict(self._chosen)
            for app in filter(is_openable, found):
                programs = {name.lower() for name in app.programs}
                if app.id == _EXPLORER:
                    programs.add("explorer.exe")
                programs |= {_WINDOW_PROGRAMS[p] for p in programs if p in _WINDOW_PROGRAMS}
                entry = App(app.name, id=app.id, programs=frozenset(programs))
                apps.setdefault(_key(app.name), entry)
            if found or not self._apps:
                self._apps = apps
            # Last, because `exact` does not wait for a scan once this is set.
            self._scanned = time.monotonic()

    def names(self) -> list[str]:
        self._scan()
        return sorted((app.name for app in self._apps.values()), key=str.casefold)

    def exact(self, spoken: str) -> App | None:
        """Return the app with this name, whatever its spaces and punctuation."""
        if self._scanned is None:
            self._scan()
        for wanted in (_key(spoken), _wanted(spoken)):
            if app := self._apps.get(wanted):
                return app
            joined = wanted.replace(" ", "")
            same = [app for key, app in self._apps.items() if key.replace(" ", "") == joined]
            if len(same) == 1:
                return same[0]
        return None

    def is_unfinished(self, spoken: str) -> bool:
        """Whether the name of another app goes on after this one."""
        return any(key.startswith(f"{_wanted(spoken)} ") for key in self._apps)

    def _similar(self, spoken: str) -> dict[str, App]:
        words = _wanted(spoken).split()
        if not words:
            return {}
        found = {k: app for k, app in self._apps.items() if set(words) <= set(k.split())}
        return found or {k: app for k, app in self._apps.items() if _starts_with_initials(k, words)}

    def search(self, spoken: str) -> App | None:
        """Also accept part of the name, if that leaves no doubt about which app is meant."""
        if app := self.exact(spoken):
            return app
        found = self._similar(spoken)
        if not found:
            # Some apps are better known by the name of their program.
            program = f"{_wanted(spoken).replace(' ', '')}.exe"
            named = [app for app in self._apps.values() if program in app.programs]
            return named[0] if len(named) == 1 else None
        # As with "Windows PowerShell", "Windows PowerShell ISE" and "Windows PowerShell (x86)".
        plain = [k for k in found if all(set(k.split()) <= set(other.split()) for other in found)]
        return found[plain[0]] if len(plain) == 1 else None

    def find(self, spoken: str) -> App:
        """Raises Refusal, with the closest names, if no app or more than one matches."""
        if app := self.search(spoken):
            return app
        self._scan()
        if app := self.search(spoken):
            return app
        similar = [app.name for app in self._similar(spoken).values()]
        if not similar:
            joined = _wanted(spoken).replace(" ", "")
            by_name = {key.replace(" ", ""): app for key, app in self._apps.items()}
            # Another number is another app, as with the parts of a game.
            by_name = {k: app for k, app in by_name.items() if _digits(k) == _digits(joined)}
            # Speech recognition misspells names.
            close = difflib.get_close_matches(joined, by_name, 2, 0.84)
            if len(close) == 1:
                return by_name[close[0]]
            similar = [by_name[key].name for key in close]
        if similar:
            names = ", ".join(similar[:_MAX_SUGGESTED])
            raise Refusal(f"several apps have a similar name: {names}")
        raise Refusal("no installed app has that name")

    def programs(self, spoken: str) -> frozenset[str]:
        """Return the file names of the app's programs, which its windows belong to."""
        app = self.exact(spoken)
        return app.programs if app else frozenset()

    def owns(self, program: str) -> bool:
        """Whether this program file belongs to one of the apps."""
        self._scan()
        return any(program.lower() in app.programs for app in self._apps.values())


def open_app_spec(backend: OSBackend, apps: AppList) -> ToolSpec[Any]:
    class OpenAppParams(ToolParams):
        name: str = Field(
            max_length=_MAX_NAME, description="Its name as the user said it, such as File Explorer."
        )

        # Checked during validation, so that nothing but an app of this PC ever gets further.
        @field_validator("name")
        @classmethod
        def _require_app(cls, value: str) -> str:
            return apps.find(normalize_alias(value)).name

    def run(params: OpenAppParams) -> ActionResult:
        app = apps.find(params.name)
        backend.show_when_open(app.programs)
        try:
            if app.path:
                backend.launch(app.path)
            else:
                backend.open_installed(app.id)
        except OSError as exc:
            code = exc.winerror or exc.errno
            return ActionResult(
                ok=False, message=f"Windows could not start {app.name} (error {code})."
            )
        # A launched stub can hand over to another process, so a window is not guaranteed.
        return ActionResult(ok=True, message=f"Opening {app.name}.")

    return ToolSpec(
        name="open_app",
        description=(
            "Open an app, or start a game to play, that is installed on this PC. Give a game its "
            "own name, such as Counter-Strike 2. It starts directly, without opening Steam first."
        ),
        params=OpenAppParams,
        tier=RiskTier.LOW,
        handler=run,
        # The user's decision: opening an installed app never asks. It gets no arguments, so text
        # from outside could at most open one of the user's own apps.
        asks_after_outside_text=False,
    )


def list_apps_spec(apps: AppList) -> ToolSpec[Any]:
    class ListAppsParams(ToolParams):
        search: str = Field(
            default="", max_length=_MAX_NAME, description="Part of a name, or empty."
        )

    def run(params: ListAppsParams) -> ActionResult:
        wanted = _key(params.search)
        names: list[JsonValue] = [name for name in apps.names() if wanted in _key(name)]
        count = "1 app is" if len(names) == 1 else f"{len(names)} apps are"
        return ActionResult(ok=True, message=f"{count} installed.", data=names)

    return ToolSpec(
        name="list_apps",
        description="List the apps that are installed on this PC and that open_app can open.",
        params=ListAppsParams,
        tier=RiskTier.READ,
        handler=run,
        outside_text=True,
    )
