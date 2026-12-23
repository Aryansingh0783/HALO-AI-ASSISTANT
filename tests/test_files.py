import _winapi
import ctypes
import unicodedata
from pathlib import Path
from typing import Any

import pytest

from jarvis.actions.files import (
    create_file_spec,
    open_file_spec,
    rename_file_spec,
    search_files_spec,
)
from jarvis.actions.registry import ActionRegistry, ActionResult, ToolSpec
from jarvis.safety import sandbox as sandbox_module
from jarvis.safety.approval import ApprovalRequest
from jarvis.safety.audit import AuditLogger
from jarvis.safety.policy import Decision, SafetyPolicy
from jarvis.safety.sandbox import FileSandbox, is_sensitive
from tests.conftest import FakeApprover, FakeBackend


class Files:
    """Folders: `work` and `docs` are allowed. `project` is protected, and holds `work`."""

    def __init__(self, base: Path, backend: FakeBackend, audit_path: Path) -> None:
        self.base = base.resolve()
        self.project = self.base / "project"
        self.work = self.project / "data" / "files"
        self.docs = self.base / "docs"
        self.backend = backend
        self.audit = AuditLogger(audit_path)
        for folder in (self.work, self.docs / "sub"):
            folder.mkdir(parents=True)
        self.sandbox = FileSandbox(self.work, [self.docs], [self.project])

    def write(self, path: str) -> Path:
        file = self.base / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("original")
        return file

    def run(self, spec: ToolSpec[Any], **args: object) -> ActionResult:
        registry = ActionRegistry([spec], SafetyPolicy(), FakeApprover(), self.audit)
        return registry.execute(spec.name, args, transcript="said")

    def open(self, path: object) -> ActionResult:
        return self.run(open_file_spec(self.backend, self.sandbox), path=str(path))

    def search(self, name: str) -> ActionResult:
        return self.run(search_files_spec(self.sandbox, lambda: False), name=name)

    def create(self, path: object, content: str = "") -> ActionResult:
        return self.run(create_file_spec(self.sandbox), path=str(path), content=content)

    def rename(self, path: object, new_name: str) -> ActionResult:
        return self.run(rename_file_spec(self.sandbox), path=str(path), new_name=new_name)


@pytest.fixture
def files(tmp_path: Path, backend: FakeBackend, audit_path: Path) -> Files:
    return Files(tmp_path / "pc", backend, audit_path)


OUTSIDE = [
    r"..\outside.txt",
    r"sub\..\..\outside.txt",
    r"sub/../../outside.txt",
    "{base}/outside.txt",
    "{base}/docs/../outside.txt",
    r"\\?\{base}\docs\note.txt",
    r"\\localhost\C$\note.txt",
    r"\\.\C:\note.txt",
    r"\outside.txt",
    "C:outside.txt",
    "note.txt:hidden.txt",
    "note.txt::$DATA",
    "note.txt.",
    "note.txt ",
    r"sub \note.txt",
    r"sub.\note.txt",
    "note*.txt",
    "note.txt\0",
    "CON.txt",
    "nul",
    "",
    ".",
    "C:/",
]


@pytest.mark.parametrize("path", OUTSIDE)
def test_no_path_leads_outside_the_folders(files: Files, path: str) -> None:
    outside = files.write("outside.txt")
    files.write("docs/note.txt")
    files.write("docs/sub/note.txt")
    before = sorted(files.base.rglob("*"))
    path = path.replace("{base}", str(files.base))
    assert not files.open(path).ok
    assert not files.create(path, "new").ok
    assert not files.rename(path, "renamed.txt").ok
    assert not files.rename("note.txt", path).ok
    assert files.backend.effects == []
    assert sorted(files.base.rglob("*")) == before and outside.read_text() == "original"


SENSITIVE = [
    "AppData/Local/x.txt",
    "appdata/x.txt",
    ".ssh/config.txt",
    ".git/hooks/x.txt",
    ".env",
    "Chrome/User Data/Default/x.txt",
    "Login Data",
    "logins.json",
    "key4.db",
    "id_rsa",
    "id_ed25519.pub.txt",
    "vault.kdbx",
    "server.pem",
    "my passwords.txt",
    "aws credentials.csv",
    "$RECYCLE.BIN/x.txt",
]


@pytest.mark.parametrize("path", SENSITIVE)
def test_sensitive_files_are_off_limits(files: Files, path: str) -> None:
    file = files.write(f"docs/{path}")
    ordinary = files.write("docs/ordinary.txt")
    for result in (files.open(file), files.rename(file, f"renamed{file.suffix}")):
        assert not result.ok
    found = files.search(file.stem).data
    assert isinstance(found, list) and str(file) not in found
    file.unlink()
    assert not files.create(file).ok and not file.exists()
    if "/" not in path:
        assert not files.rename(ordinary, path).ok and ordinary.exists()


def test_the_projects_own_files_are_off_limits(tmp_path: Path, files: Files) -> None:
    files.write("project/data/log.txt")
    files.write("project/data/files/mine.txt")
    files.sandbox = FileSandbox(files.work, [files.base], [files.project])
    assert not files.open(files.project / "data" / "log.txt").ok
    assert not files.create(files.project / "data" / "new.txt").ok
    assert files.search("txt").data == [str(files.work / "mine.txt")]


@pytest.mark.parametrize("target", ["elsewhere", "docs/AppData"])
def test_junctions_cannot_lead_outside(files: Files, target: str) -> None:
    secret = files.write(f"{target}/note.txt")
    link = files.docs / "link"
    # Unlike a symbolic link, a junction needs no admin rights. Python has no public function.
    _winapi.CreateJunction(str(secret.parent), str(link))
    assert not files.open(link / "note.txt").ok
    assert not files.create(link / "new.txt").ok
    assert not files.rename(link / "note.txt", "renamed.txt").ok
    assert files.search("note").data == []
    assert [path.name for path in secret.parent.iterdir()] == ["note.txt"]


def _swap_for_junction(folder: Path, target: Path) -> None:
    folder.rename(folder.with_name("moved"))
    _winapi.CreateJunction(str(target), str(folder))


@pytest.mark.parametrize("tool", ["open_file", "create_file", "rename_file"])
def test_paths_are_checked_again_after_approval(files: Files, tool: str) -> None:
    files.write("docs/sub/note.txt")
    outside = files.write("elsewhere/note.txt")

    class Swapper(FakeApprover):
        def request(self, request: ApprovalRequest) -> bool:
            _swap_for_junction(files.docs / "sub", outside.parent)
            return super().request(request)

    spec, args = {
        "open_file": (open_file_spec(files.backend, files.sandbox), {"path": "sub/note.txt"}),
        "create_file": (create_file_spec(files.sandbox), {"path": "sub/new.txt"}),
        "rename_file": (
            rename_file_spec(files.sandbox),
            {"path": "sub/note.txt", "new_name": "renamed.txt"},
        ),
    }[tool]
    approver = Swapper()
    policy = SafetyPolicy({tool: Decision.ASK})
    result = ActionRegistry([spec], policy, approver, files.audit).execute(
        tool, args, transcript="said"
    )
    assert not result.ok and approver.requests and files.backend.effects == []
    assert "may be used" in result.message
    assert [path.name for path in outside.parent.iterdir()] == ["note.txt"]


def test_a_rename_target_that_appears_during_approval_is_kept(files: Files) -> None:
    files.write("docs/a.txt")

    class Creator(FakeApprover):
        def request(self, request: ApprovalRequest) -> bool:
            (files.docs / "b.txt").write_text("new")
            return True

    registry = ActionRegistry(
        [rename_file_spec(files.sandbox)], SafetyPolicy(), Creator(), files.audit
    )
    result = registry.execute(
        "rename_file", {"path": "a.txt", "new_name": "b.txt"}, transcript="said"
    )
    assert "already exists" in result.message and (files.docs / "b.txt").read_text() == "new"


@pytest.mark.parametrize("hidden", ["docs/Private", "docs/Private/diary.txt"])
@pytest.mark.parametrize("attribute", [2, 4])
def test_hidden_and_system_items_are_off_limits(files: Files, hidden: str, attribute: int) -> None:
    diary = files.write("docs/Private/diary.txt")
    ctypes.windll.kernel32.SetFileAttributesW(str(files.base / hidden), attribute)
    assert files.search("diary").data == []
    assert not files.open(diary).ok
    if hidden == "docs/Private":
        assert not files.create(diary.with_name("new.txt")).ok


def test_open_uses_the_real_path(files: Files) -> None:
    file = files.write("docs/sub/Note.TXT")
    assert files.open("sub/note.txt").message == "Asked Windows to open Note.TXT."
    assert files.backend.effects == [("open", str(file))]


@pytest.mark.parametrize(
    "name",
    [
        "a.exe",
        "a.bat",
        "a.ps1",
        "a.lnk",
        "a.url",
        "a.js",
        "a.py",
        "a.html",
        "a.docm",
        "a",
        "a.pdf.exe",
    ],
)
def test_files_that_could_run_code_are_not_opened(files: Files, name: str) -> None:
    files.write(f"docs/{name}")
    result = files.open(name)
    assert "only documents" in result.message and files.backend.effects == []


def test_a_folder_is_not_a_file(files: Files) -> None:
    (files.docs / "folder.txt").mkdir()
    assert not files.open("folder.txt").ok
    assert not files.rename("folder.txt", "other.txt").ok


def test_a_name_in_two_folders_is_not_guessed(files: Files) -> None:
    files.write("docs/a.txt")
    files.write("project/data/files/a.txt")
    assert "matches several files" in files.open("a.txt").message


def test_search_finds_names_in_all_folders(files: Files) -> None:
    found = [files.write("project/data/files/Report.md"), files.write("docs/sub/my report.pdf")]
    result = files.search("report")
    assert result.message == "Found 2 files." and result.data == [str(path) for path in found]


def test_search_is_limited(files: Files, monkeypatch: pytest.MonkeyPatch) -> None:
    for number in range(21):
        files.write(f"docs/n{number}.txt")
    result = files.search("n")
    assert isinstance(result.data, list) and len(result.data) == 20
    assert "There are more" in result.message
    monkeypatch.setattr(sandbox_module, "_MAX_SCANNED", 5)
    assert "stopped early" in files.search("n").message
    monkeypatch.undo()
    cancelled = search_files_spec(files.sandbox, lambda: True)
    assert "stopped early" in cancelled.handler(cancelled.params(name="n")).message


@pytest.mark.parametrize("make", [lambda p: p.write_text(""), lambda p: p.mkdir()])
def test_search_can_be_cancelled_inside_one_big_folder(files: Files, make: Any) -> None:
    for number in range(20):
        make(files.docs / f".n{number}")
    calls = 0

    def cancelled() -> bool:
        nonlocal calls
        calls += 1
        return calls > 5

    spec = search_files_spec(files.sandbox, cancelled)
    assert "stopped early" in spec.handler(spec.params(name="n")).message
    assert calls == 6


@pytest.mark.parametrize("stored", ["NFC", "NFD"])
@pytest.mark.parametrize("asked", ["NFC", "NFD"])
def test_search_ignores_how_accents_are_stored(files: Files, stored: Any, asked: Any) -> None:
    files.write(f"docs/{unicodedata.normalize(stored, 'Résumé.txt')}")
    assert files.search(unicodedata.normalize(asked, "résumé")).message.startswith("Found 1 file")


@pytest.mark.parametrize(
    "name",
    ["server.key", "cert.pfx", "cert.p12", "a.ppk", "a.jks", "a.keystore", "prod.env", "a.kdbx"]
    + ["a.opvault", "a.agilekeychain", "a.1pux", "a.pem", "my passphrase.txt", "cookies"]
    + ["cookies.db", "cookies.sqlite", "Web Data", "wallet.dat", "ntuser.dat"]
    + ["Application Data", "Local Settings", "System Volume Information"],
)
def test_sensitive_names(name: str) -> None:
    assert is_sensitive([name])


def test_file_content_is_not_logged(files: Files, audit_path: Path) -> None:
    assert files.create("a.txt", "private words").ok
    assert "private words" not in audit_path.read_text("ascii")


def test_create_writes_a_new_file(files: Files) -> None:
    files.work.rmdir()
    assert files.create("list.txt", "milk\neggs é").message == "Created list.txt."
    assert (files.work / "list.txt").read_text("utf-8") == "milk\neggs é"


def test_create_never_replaces_a_file(files: Files) -> None:
    file = files.write("docs/a.txt")
    assert "already exists" in files.create(file, "new").message
    assert file.read_text() == "original"


@pytest.mark.parametrize("path", ["a.bat", "a.ps1", "a", "a.lnk", "missing/a.txt"])
def test_create_makes_only_text_files_in_existing_folders(files: Files, path: str) -> None:
    assert not files.create(path).ok
    assert not list(files.work.iterdir())


@pytest.mark.parametrize("content", ["a\0b", "a\x1b[2J", "x" * 2001])
def test_create_takes_only_text(files: Files, content: str) -> None:
    assert not files.create("a.txt", content).ok


def test_rename(files: Files) -> None:
    file = files.write("docs/a.txt")
    assert files.rename("a.txt", "b.txt").ok
    assert not file.exists() and (files.docs / "b.txt").read_text() == "original"
    assert files.rename("b.txt", "B.txt").ok
    assert [path.name for path in files.docs.glob("*.txt")] == ["B.txt"]


@pytest.mark.parametrize(
    "new_name", ["taken.txt", "a.bat", "a", "a.txt.exe", "sub/a.txt", "sub\\a.txt", "C:\\a.txt", ""]
)
def test_rename_keeps_the_folder_the_type_and_other_files(files: Files, new_name: str) -> None:
    file, taken = files.write("docs/a.txt"), files.write("docs/taken.txt")
    assert not files.rename("a.txt", new_name).ok
    assert file.exists() and taken.read_text() == "original"
    assert len(list(files.docs.rglob("*"))) == 3
