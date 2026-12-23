import pytest

from jarvis.services.addresses import (
    is_public_name,
    loopback_base,
    origin,
    public_base,
    public_page,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("http://127.0.0.1:1234", "http://127.0.0.1:1234/v1"),
        ("http://localhost:1234/v1/", "http://localhost:1234/v1"),
        ("http://[::1]:8080/v1/chat/completions", "http://[::1]:8080/v1"),
        ("HTTP://LOCALHOST/api", "http://localhost/api"),
    ],
)
def test_addresses_on_this_pc(value: str, expected: str) -> None:
    assert loopback_base(value) == expected
    assert loopback_base(expected) == expected


@pytest.mark.parametrize(
    "value",
    [
        "https://127.0.0.1/v1",
        "http://127.0.0.1.example.com",
        "http://localhost.example.com",
        "http://localhost@example.com",
        "http://example.com#@localhost",
        "http://example.com\\@localhost",
        "http://192.168.1.5:1234",
        "http://0.0.0.0:1234",
        "http://127.0.0.2:1234",
        "http://2130706433",
        "http://user:pw@localhost",
        "http://localhost/v1?x=1",
        "http://localhost/v1#x",
        "http://localhost:0/v1",
        "http://localhost:99999/v1",
        "http://local host",
        "file:///c:/x",
        "localhost:1234",
        "",
    ],
)
def test_other_addresses_are_not_this_pc(value: str) -> None:
    with pytest.raises(ValueError):
        loopback_base(value)


def test_online_addresses() -> None:
    assert public_base("https://openrouter.ai/api/v1/models") == "https://openrouter.ai/api/v1"
    assert public_base("https://Models.Example.com:8443") == "https://models.example.com:8443/v1"


@pytest.mark.parametrize(
    "value",
    [
        "http://openrouter.ai/api/v1",
        "https://localhost/v1",
        "https://127.0.0.1/v1",
        "https://10.0.0.1/v1",
        "https://127.1/v1",
        "https://2130706433/v1",
        "https://0x7f.0.0.1/v1",
        "https://[::1]/v1",
        "https://[2606:4700::1111]/v1",
        "https://server/v1",
        "https://nas.local/v1",
        "https://nas.LOCAL./v1",
        "https://router.lan/v1",
        "https://a:b@example.com/v1",
        "https://example.com/v1?key=x",
        "https://example.com/v1#x",
    ],
)
def test_private_or_unclear_addresses_are_not_online(value: str) -> None:
    with pytest.raises(ValueError):
        public_base(value)


def test_the_origin_decides_who_gets_a_key() -> None:
    assert origin("https://Example.com:443/a/b") == "https://example.com"
    assert origin("http://[::1]:80/v1") == "http://[::1]"
    different = {"https://example.com:444", "http://example.com", "https://example.com.evil.net"}
    assert "https://example.com" not in {origin(value) for value in different}


@pytest.mark.parametrize("value", ["https://example.com/a?b=c", "http://b\u00fccher.example/"])
def test_public_pages(value: str) -> None:
    assert public_page(value).startswith("http")


@pytest.mark.parametrize(
    "value",
    [
        "ftp://example.com/",
        "https://example.com:8443/",
        "http://192.168.0.1/",
        "http://localhost/",
        "https://me:pw@example.com/",
        "https://example.com/?access_token=abc",
        "https://example.com/?a=1&KEY=abc",
        "https://example.com/a b",
    ],
)
def test_other_pages_are_refused(value: str) -> None:
    with pytest.raises(ValueError):
        public_page(value)


def test_public_names() -> None:
    assert is_public_name("a.example.co.uk") and is_public_name("xn--bcher-kva.example")
    for name in ("", "com", ".example.com", "a..com", "1.2.3.4", "example.1", "a.home.arpa"):
        assert not is_public_name(name)
