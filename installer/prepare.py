"""Writes what the build needs into build/: the icon, the version and the licences."""

import os
import sys
from importlib.metadata import Distribution, distribution, version
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from packaging.requirements import Requirement
from PySide6.QtCore import QBuffer, QIODevice, Qt
from PySide6.QtWidgets import QApplication

from halo.controller import HaloState
from halo.ui.theme import state_icon

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "build"
_SIZES = (16, 20, 24, 32, 48, 64, 128, 256)
_LICENCE_NAMES = ("licen", "copying", "notice")


def write_icon(path: Path) -> None:
    pictures = []
    for size in _SIZES:
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        image = state_icon(HaloState.IDLE).pixmap(256).toImage()
        image = image.scaled(size, size, mode=Qt.TransformationMode.SmoothTransformation)
        image.setDevicePixelRatio(1)
        image.save(buffer, "PNG")  # type: ignore[call-overload]
        pictures.append(bytes(buffer.data().data()))
    header = b"\0\0\1\0" + len(pictures).to_bytes(2, "little")
    offset = len(header) + 16 * len(pictures)
    for size, picture in zip(_SIZES, pictures, strict=True):
        header += bytes([size % 256, size % 256, 0, 0, 1, 0, 32, 0])
        header += len(picture).to_bytes(4, "little") + offset.to_bytes(4, "little")
        offset += len(picture)
    path.write_bytes(header + b"".join(pictures))


def write_version(path: Path) -> None:
    text = version("halo")
    numbers = tuple(int(part) for part in text.split(".")) + (0,)
    path.write_text(
        f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}, mask=0x3F, flags=0, OS=0x40004,
                    fileType=1, subtype=0),
  kids=[
    StringFileInfo([StringTable("040904B0", [
      StringStruct("FileDescription", "Halo"),
      StringStruct("FileVersion", "{text}"),
      StringStruct("ProductName", "Halo"),
      StringStruct("ProductVersion", "{text}"),
      StringStruct("OriginalFilename", "Halo.exe"),
    ])]),
    VarFileInfo([VarStruct("Translation", [1033, 1200])]),
  ],
)
""",
        "utf-8",
    )


def _used(name: str, found: dict[str, Distribution]) -> None:
    """Collect a package and everything that it needs on this kind of PC."""
    package = distribution(name)
    key = package.metadata["Name"].lower().replace("_", "-")
    if key in found:
        return
    found[key] = package
    for text in package.requires or []:
        needed = Requirement(text)
        if needed.marker is None or needed.marker.evaluate({"extra": ""}):
            _used(needed.name, found)


def write_licences(folder: Path) -> None:
    found: dict[str, Distribution] = {}
    _used("halo", found)
    del found["halo"]
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.iterdir():
        old.unlink()
    lines = ["Halo contains these packages. Their licences are in this folder.", ""]
    for name, package in sorted(found.items()):
        facts = package.metadata
        licence = facts.get("License-Expression") or (facts.get("License") or "").split("\n")[0]
        lines.append(f"{facts['Name']} {package.version}: {licence[:80] or 'see its files'}")
        texts = [
            file.read_text()
            for file in package.files or []
            if any(part in file.name.lower() for part in _LICENCE_NAMES)
            and file.suffix.lower() in ("", ".txt", ".md", ".rst", ".apache", ".bsd")
        ]
        if texts:
            (folder / f"{name}.txt").write_text("\n\n".join(filter(None, texts)), "utf-8")
    notices = ROOT / "THIRD_PARTY_NOTICES.md"
    (folder / "interface.md").write_text(notices.read_text("utf-8"), "utf-8")
    (folder / "PACKAGES.txt").write_text("\n".join(lines) + "\n", "utf-8")


def main() -> None:
    app = QApplication(sys.argv[:1])
    OUT.mkdir(exist_ok=True)
    write_icon(OUT / "halo.ico")
    write_version(OUT / "version.txt")
    write_licences(OUT / "licences")
    app.quit()


main()
