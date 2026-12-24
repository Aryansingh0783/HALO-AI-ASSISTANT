from pathlib import Path
from types import SimpleNamespace
from typing import Any

import comtypes
import comtypes.client
import pytest

from jarvis.actions import apps as apps_module
from jarvis.actions import start_menu
from jarvis.actions.apps import AppList, is_openable, list_apps_spec, open_app_spec
from jarvis.actions.browser import open_url_spec
from jarvis.actions.media import set_volume_spec
from jarvis.actions.play import play_on_spotify_spec, play_video_spec
from jarvis.actions.registry import ActionRegistry
from jarvis.actions.windows import InstalledApp
from jarvis.config import Settings
from jarvis.safety.audit import AuditLogger
from jarvis.safety.policy import Decision, Refusal, SafetyPolicy
from tests.conftest import FakeApprover, FakeBackend

CHOSEN = {"notepad": r"C:\Windows\System32\notepad.exe"}


def _app(name: str, *programs: str, id: str = "", target: str = "") -> InstalledApp:
    return InstalledApp(name=name, id=id or f"id of {name}", target=target, programs=programs)


INSTALLED = [
    _app("File Explorer", id="Microsoft.Windows.Explorer"),
    _app("Notepad", "Notepad.exe"),
    _app("Visual Studio Code", "Code.exe"),
    _app("Half-Life", "hl.exe"),
    _app("Ardour Studio", "ardour9.exe"),
    _app("Baldur's Gate 3", id="steam://rungameid/1"),
    _app("Age of Empires II Definitive Edition", id="steam://rungameid/2"),
    _app("Windows PowerShell 5.1", "powershell.exe"),
    _app("Windows PowerShell 5.1 (x86)", "powershell.exe"),
    _app("Windows PowerShell ISE 5.1", "powershell_ise.exe"),
    _app("Python 3.12 (64-bit)", "python.exe"),
    _app("IDLE (Python 3.12 64-bit)", "pythonw.exe"),
    _app("Python launcher", "py.exe"),
    _app("Discord", "Discord.exe"),
    _app("Team Notes", "Cursor.exe"),
    _app("Geek Uninstaller Free", "geek.exe"),
]


@pytest.fixture
def apps(backend: FakeBackend) -> AppList:
    backend.installed = INSTALLED
    return AppList(backend, CHOSEN)


@pytest.mark.parametrize(
    ("spoken", "name"),
    [
        ("file explorer", "File Explorer"),
        ("File Manager", "File Explorer"),
        ("the file manager app", "File Explorer"),
        ("up my files", "File Explorer"),
        ("vs code", "Visual Studio Code"),
        ("halflife", "Half-Life"),
        ("baldur s gate 3", "Baldur's Gate 3"),
        ("ardour", "Ardour Studio"),
        ("aoe ii", "Age of Empires II Definitive Edition"),
        ("aoe", "Age of Empires II Definitive Edition"),
        ("powershell", "Windows PowerShell 5.1"),
        ("dis cord", "Discord"),
        ("discort", "Discord"),
        ("cursor", "Team Notes"),
        ("geek uninstaller", "Geek Uninstaller Free"),
        ("notepad", "notepad"),
    ],
)
def test_apps_are_found_as_people_say_them(apps: AppList, spoken: str, name: str) -> None:
    assert apps.find(spoken).name == name


@pytest.mark.parametrize(
    ("spoken", "problem"),
    [
        ("python", "several apps have a similar name: Python 3.12"),
        ("spreadsheet", "no installed app has that name"),
        ("baldur s gate 4", "no installed app"),
        ("python 3.11 64 bit", "no installed app"),
        ("", "no installed app"),
        ("...", "no installed app"),
        (r"C:\evil.exe", "no installed app"),
        ("notepad & calc", "no installed app"),
        ("notepad and type hello", "no installed app"),
    ],
)
def test_other_names_open_nothing(apps: AppList, spoken: str, problem: str) -> None:
    with pytest.raises(Refusal, match=problem):
        apps.find(spoken)


@pytest.mark.parametrize(
    "app",
    [
        _app("Uninstall Foo"),
        _app("Uninstall"),
        _app("Foo Release Notes"),
        _app("Foo manual"),
        _app("ReadMe"),
        _app("Install Foo extras"),
        _app("Foo Support Center", id="http://support.example.com/"),
        _app("Foo notes", id=r"{GUID}\Foo\WhatsNew.txt"),
        _app("Hidden page", target=r"C:\x\index.html"),
        _app("Foo Uninstaller", target=r"C:\x\unins000.exe"),
        _app("Remove Foo", target=r"C:\x\Uninstall.exe"),
        _app("Two\nlines"),
        _app("x" * 65),
        _app("..."),
    ],
)
def test_documents_links_and_uninstallers_are_left_out(app: InstalledApp) -> None:
    assert not is_openable(app)
    assert all(map(is_openable, INSTALLED))


def test_a_new_app_is_found_without_a_restart(
    apps: AppList, backend: FakeBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert apps.search("steam") is None
    backend.installed = [*INSTALLED, _app("Steam", "steam.exe")]
    monkeypatch.setattr(apps_module, "_RESCAN_S", 0)
    assert apps.find("steam").name == "Steam"
    scans = backend.scans
    assert apps.find("steam").name == "Steam" and backend.scans == scans


def test_a_failed_scan_keeps_what_was_found(
    apps: AppList, backend: FakeBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail() -> list[InstalledApp]:
        raise OSError("private detail")

    assert apps.find("discord")
    monkeypatch.setattr(apps_module, "_RESCAN_S", 0)
    monkeypatch.setattr(backend, "installed_apps", fail)
    assert "Discord" in apps.names()
    assert AppList(backend, CHOSEN).names() == ["notepad"]


def test_a_plus_sign_is_part_of_the_name(backend: FakeBackend) -> None:
    backend.installed = [_app("Notepad++", "notepad++.exe")]
    apps = AppList(backend, CHOSEN)
    assert apps.names() == ["notepad", "Notepad++"]
    assert apps.find("notepad++").name == apps.find("notepad plus plus").name == "Notepad++"
    assert apps.find("notepad").name == "notepad"


def test_steam_owns_the_windows_of_its_helper(backend: FakeBackend) -> None:
    backend.installed = [_app("Steam", "Steam.exe")]
    apps = AppList(backend, {})
    assert apps.owns("steamwebhelper.exe") and "steam.exe" in apps.programs("steam")


def test_windows_belong_to_apps(apps: AppList) -> None:
    assert apps.programs("file manager") == {"explorer.exe"}
    assert apps.programs("python") == frozenset()
    assert apps.owns("DISCORD.exe") and not apps.owns("unknown.exe")


def _registry(
    backend: FakeBackend, apps: AppList, audit_path: Path, policy: SafetyPolicy | None = None
) -> tuple[ActionRegistry, FakeApprover]:
    approver = FakeApprover()
    specs = [
        open_app_spec(backend, apps),
        list_apps_spec(apps),
        set_volume_spec(backend),
        open_url_spec(backend),
        play_video_spec(backend, lambda: False),
        play_on_spotify_spec(backend, lambda: False),
    ]
    policy = policy or SafetyPolicy(Settings().policy_overrides())
    return ActionRegistry(specs, policy, approver, AuditLogger(audit_path)), approver


def test_opening_an_app_never_asks_but_other_actions_still_do(
    backend: FakeBackend, apps: AppList, audit_path: Path
) -> None:
    registry, approver = _registry(backend, apps, audit_path)
    registry.saw_outside_text()
    result = registry.execute("open_app", {"name": "file manager"}, transcript="said")
    assert result.ok and result.message == "Opening File Explorer."
    assert backend.effects == [("open installed", "Microsoft.Windows.Explorer")]
    assert not approver.requests
    registry.execute("set_volume", {"percent": 5}, transcript="said")
    registry.execute("open_url", {"url": "https://example.com"}, transcript="said")
    assert [request.tool for request in approver.requests] == ["set_volume", "open_url"]


def test_read_only_and_a_stricter_override_still_win(
    backend: FakeBackend, apps: AppList, audit_path: Path
) -> None:
    registry, _ = _registry(backend, apps, audit_path, SafetyPolicy(read_only=True))
    assert not registry.execute("open_app", {"name": "discord"}, transcript="said").ok
    assert backend.effects == []
    policy = SafetyPolicy({"open_app": Decision.ASK})
    registry, approver = _registry(backend, apps, audit_path, policy)
    registry.execute("open_app", {"name": "discord"}, transcript="said")
    assert len(approver.requests) == 1


def test_the_list_can_be_searched(backend: FakeBackend, apps: AppList, audit_path: Path) -> None:
    registry, _ = _registry(backend, apps, audit_path)
    result = registry.execute("list_apps", {"search": "powershell"}, transcript="said")
    assert result.message == "3 apps are installed."
    assert isinstance(result.data, list) and len(result.data) == 3
    everything = registry.execute("list_apps", {}, transcript="said")
    assert isinstance(everything.data, list) and len(everything.data) == len(INSTALLED)


def test_the_start_menu_is_read(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "App").mkdir()
    (tmp_path / "App" / "Paint.exe").touch()

    def item(name: str, target: str | None, package: str | None) -> Any:
        found = {"System.Link.TargetParsingPath": target}
        return SimpleNamespace(
            Name=name, Path=f"id {name}", ExtendedProperty=lambda key: found.get(key, package)
        )

    entries = [item("Paint", None, str(tmp_path)), item("Steam", r"C:\x\Steam.exe", None)]
    items = SimpleNamespace(Count=2, Item=entries.__getitem__)
    shell = SimpleNamespace(NameSpace=lambda _: SimpleNamespace(Items=lambda: items))
    monkeypatch.setattr(comtypes, "CoInitialize", lambda: None)
    monkeypatch.setattr(comtypes, "CoUninitialize", lambda: None)
    monkeypatch.setattr(comtypes.client, "CreateObject", lambda *_, **__: shell)
    assert start_menu._read() == [
        InstalledApp(name="Paint", id="id Paint", programs=("Paint.exe",)),
        InstalledApp(
            name="Steam", id="id Steam", target=r"C:\x\Steam.exe", programs=("Steam.exe",)
        ),
    ]
    monkeypatch.setattr(comtypes.client, "CreateObject", lambda *_, **__: None)
    with pytest.raises(OSError, match="could not be read"):
        start_menu._read()
