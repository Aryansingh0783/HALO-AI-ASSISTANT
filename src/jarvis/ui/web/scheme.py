"""Serves the interface's own files as jarvis://app/, and nothing else to anybody."""

import os
from pathlib import Path

from PySide6 import QtWebChannel  # noqa: F401  (brings the resource that is read below)
from PySide6.QtCore import QBuffer, QByteArray, QFile, QIODevice, QObject, QUrl
from PySide6.QtWebEngineCore import (
    QWebEngineUrlRequestInfo,
    QWebEngineUrlRequestInterceptor,
    QWebEngineUrlRequestJob,
    QWebEngineUrlScheme,
    QWebEngineUrlSchemeHandler,
)

SCHEME = b"jarvis"
ORIGIN = "jarvis://app/"
CHANNEL_SCRIPT = "qwebchannel.js"
_CHANNEL_RESOURCE = ":/qtwebchannel/qwebchannel.js"
_FLAGS_VARIABLE = "QTWEBENGINE_CHROMIUM_FLAGS"
_FLAGS = (
    "--disable-background-timer-throttling",
    "--disable-renderer-backgrounding",
    "--disable-backgrounding-occluded-windows",
    "--disable-pinch",
)
_TYPES = {
    ".css": b"text/css; charset=utf-8",
    ".html": b"text/html; charset=utf-8",
    ".js": b"text/javascript; charset=utf-8",
    ".png": b"image/png",
    ".svg": b"image/svg+xml",
    ".woff2": b"font/woff2",
}
_CSP = "; ".join(
    (
        "default-src 'none'",
        "connect-src 'self'",
        "font-src 'self' data:",
        "form-action 'none'",
        "frame-ancestors 'none'",
        "base-uri 'none'",
        "img-src 'self' blob: data:",
        "media-src 'self' blob: data:",
        "script-src 'self'",
        "style-src 'self' 'unsafe-inline'",
        "worker-src 'self' blob:",
    )
).encode()
# A header can repeat, so Qt wants a list. It would send a bare value letter by letter.
_HEADERS = {
    QByteArray(name): [QByteArray(value)]
    for name, value in (
        (b"Content-Security-Policy", _CSP),
        (b"Cache-Control", b"no-store"),
        (b"X-Content-Type-Options", b"nosniff"),
        (b"Referrer-Policy", b"no-referrer"),
    )
}


def _set_flags() -> None:
    # Either of these would let any local program control the pages, and so press Approve.
    os.environ.pop("QTWEBENGINE_REMOTE_DEBUGGING", None)
    given = os.environ.get(_FLAGS_VARIABLE, "").split()
    kept = [flag for flag in given if not flag.startswith("--remote-debugging")]
    kept += [flag for flag in _FLAGS if flag not in kept]
    os.environ[_FLAGS_VARIABLE] = " ".join(kept)


def register_scheme() -> None:
    """Call this before the QApplication exists. Calling it again does nothing."""
    _set_flags()
    if QWebEngineUrlScheme.schemeByName(SCHEME).name() == SCHEME:
        return
    scheme = QWebEngineUrlScheme(SCHEME)
    scheme.setSyntax(QWebEngineUrlScheme.Syntax.Host)
    flag = QWebEngineUrlScheme.Flag
    # Secure, because a page may use modules and audio worklets only from a secure origin.
    scheme.setFlags(flag.SecureScheme | flag.CorsEnabled | flag.FetchApiAllowed)
    QWebEngineUrlScheme.registerScheme(scheme)


def _channel_script() -> bytes:
    file = QFile(_CHANNEL_RESOURCE)
    if not file.open(QIODevice.OpenModeFlag.ReadOnly):
        raise RuntimeError("Qt's qwebchannel.js is missing.")
    return bytes(file.readAll().data())


def read_page(folder: Path) -> dict[str, tuple[bytes, bytes]]:
    """Return each file of the page as path -> (type, content)."""
    if not (folder / "index.html").is_file():
        raise FileNotFoundError(f"The interface is not built: {folder / 'index.html'} is missing.")
    files = {
        f"/{file.name}": (_TYPES[file.suffix], file.read_bytes())
        for file in folder.iterdir()
        if file.is_file() and file.suffix in _TYPES
    }
    files[f"/{CHANNEL_SCRIPT}"] = (_TYPES[".js"], _channel_script())
    return files


class PageFiles(QWebEngineUrlSchemeHandler):
    """Answers from memory, so a request never becomes a path on the disk."""

    def __init__(self, folder: Path, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._files = read_page(folder)

    def requestStarted(self, job: QWebEngineUrlRequestJob) -> None:  # noqa: N802
        url = job.requestUrl()
        path = url.path(QUrl.ComponentFormattingOption.FullyEncoded)
        found = self._files.get(path) if url.host() == "app" else None
        if job.requestMethod() != b"GET":
            job.fail(QWebEngineUrlRequestJob.Error.RequestDenied)
        elif found is None:
            job.fail(QWebEngineUrlRequestJob.Error.UrlNotFound)
        else:
            kind, content = found
            job.setAdditionalResponseHeaders(_HEADERS)  # type: ignore[arg-type]
            body = QBuffer(job)
            body.setData(content)
            body.open(QIODevice.OpenModeFlag.ReadOnly)
            job.reply(kind, body)


def is_allowed(url: QUrl) -> bool:
    return url.scheme() in {"data", "blob"} or url.toString().startswith(ORIGIN)


class RequestGate(QWebEngineUrlRequestInterceptor):
    """Blocks the network. The pages get everything else they need from Python."""

    def interceptRequest(self, info: QWebEngineUrlRequestInfo) -> None:  # noqa: N802
        if not is_allowed(info.requestUrl()):
            info.block(True)
