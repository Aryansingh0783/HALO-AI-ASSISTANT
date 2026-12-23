"""The apps that the Start menu lists, read from Windows. Nothing is opened."""

from _ctypes import COMError
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PureWindowsPath
from typing import Any

import comtypes
import comtypes.client

from jarvis.actions.windows import InstalledApp

_TARGET = "System.Link.TargetParsingPath"
_PACKAGE = "System.AppUserModel.PackageInstallPath"


def read_start_menu() -> list[InstalledApp]:
    """Raises OSError if Windows does not answer."""
    # On a thread of its own, because the caller may use another kind of COM thread.
    with ThreadPoolExecutor(1) as pool:
        return pool.submit(_read).result()


def _read() -> list[InstalledApp]:
    comtypes.CoInitialize()  # type: ignore[no-untyped-call]
    try:
        return _read_items()
    except (COMError, AttributeError) as exc:
        raise OSError(f"The Start menu could not be read: {type(exc).__name__}") from exc
    finally:
        comtypes.CoUninitialize()  # type: ignore[no-untyped-call]


def _read_items() -> list[InstalledApp]:
    shell: Any = comtypes.client.CreateObject("Shell.Application", dynamic=True)
    items = shell.NameSpace("shell:AppsFolder").Items()
    found = []
    for index in range(items.Count):
        item = items.Item(index)
        target = str(item.ExtendedProperty(_TARGET) or "")
        package = str(item.ExtendedProperty(_PACKAGE) or "")
        found.append(
            InstalledApp(
                name=str(item.Name),
                id=str(item.Path),
                target=target,
                programs=_programs(target, package),
            )
        )
    return found


def _programs(target: str, package: str) -> tuple[str, ...]:
    if package:
        try:
            folder = Path(package)
            return tuple({path.name for glob in ("*.exe", "*/*.exe") for path in folder.glob(glob)})
        except OSError:
            return ()
    path = PureWindowsPath(target)
    return (path.name,) if path.suffix.lower() == ".exe" else ()
