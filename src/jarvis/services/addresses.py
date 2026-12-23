"""Which web addresses Jarvis may use."""

import re

import httpx2

from jarvis.safety.policy import Refusal

_LOOPBACK = {"127.0.0.1", "localhost", "::1"}
_PRIVATE_ENDINGS = (
    ".internal",
    ".local",
    ".localdomain",
    ".localhost",
    ".test",
    ".lan",
    ".home",
    ".home.arpa",
    ".corp",
    ".onion",
)
# The last part has a letter first, which leaves out every way to write an IP address.
_NAME = re.compile(r"(?:[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]")
_REQUEST_PATHS = ("/chat/completions", "/responses", "/messages", "/models")
_SECRET_FIELDS = {
    "key",
    "auth",
    "password",
    "signature",
    "api_key",
    "apikey",
    "token",
    "access_token",
    "code",
}


def _parse(value: str) -> httpx2.URL:
    if len(value) > 2048 or re.search(r"[\s\\\x00-\x1f\x7f]", value):
        raise ValueError("must be a web address without spaces")
    try:
        url = httpx2.URL(value)
        host = url.host
    except (httpx2.InvalidURL, ValueError) as exc:
        raise ValueError("must be a full web address") from exc
    if not host or url.scheme not in {"http", "https"}:
        raise ValueError("must be a full web address")
    if url.userinfo or "@" in url.netloc.decode("ascii", "replace"):
        raise ValueError("must not contain a user name or password")
    if url.port is not None and not 0 < url.port < 65_536:
        raise ValueError("must have a port from 1 to 65535")
    return url


def is_public_name(host: str) -> bool:
    """Whether this is an ordinary domain name, not an IP address or a name of a local network."""
    name = host.lower().removesuffix(".")
    return (
        len(name) <= 253
        and _NAME.fullmatch(name) is not None
        and not name.endswith(_PRIVATE_ENDINGS)
    )


def _base(value: str) -> str:
    """Return the address that paths such as /models are added to."""
    url = _parse(value)
    if "?" in value or "#" in value:
        raise ValueError("must not contain a query or fragment")
    path = url.path.rstrip("/")
    for tail in _REQUEST_PATHS:
        if path.endswith(tail):
            path = path.removesuffix(tail)
            break
    return origin(value) + (path or "/v1")


def origin(value: str) -> str:
    """Return the scheme, host and port, which decide who receives a key."""
    url = _parse(value)
    host = url.raw_host.decode("ascii").lower()
    host = f"[{host}]" if ":" in host else host
    return f"{url.scheme}://{host}" + (f":{url.port}" if url.port else "")


def loopback_base(value: str) -> str:
    """Return the address of a server on this PC. Raises ValueError for any other."""
    url = _parse(value)
    if url.scheme != "http" or url.host not in _LOOPBACK:
        raise ValueError("must start with http://127.0.0.1, http://localhost or http://[::1]")
    return _base(value)


def public_base(value: str) -> str:
    """Return the address of an online service. Raises ValueError for a private one."""
    url = _parse(value)
    if url.scheme != "https":
        raise ValueError("must start with https://")
    if not is_public_name(url.raw_host.decode("ascii")):
        raise ValueError("must have a public domain name")
    return _base(value)


def public_page(value: str) -> str:
    """Return the address of a public web page. Raises Refusal with a sentence."""
    try:
        url = _parse(value)
    except ValueError as exc:
        raise Refusal(f"The web address {exc}.") from exc
    if url.port is not None:
        raise Refusal("Only public web pages are supported.")
    if not is_public_name(url.raw_host.decode("ascii")):
        raise Refusal("Private addresses cannot be researched.")
    if any(name.lower() in _SECRET_FIELDS for name in url.params):
        raise Refusal("Remove credentials from the web address.")
    return str(url)
