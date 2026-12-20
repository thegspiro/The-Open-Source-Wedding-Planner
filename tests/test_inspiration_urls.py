import pytest
from security import validate_external_url, url_host


@pytest.mark.parametrize("raw,expected", [
    ("https://www.pinterest.com/pin/123/", "https://www.pinterest.com/pin/123/"),
    ("http://example.com/a", "http://example.com/a"),
    ("  HTTPS://Pin.it/abc\n", "HTTPS://Pin.it/abc"),
    ("", ""), (None, ""),
])
def test_accepts_http_and_https(raw, expected):
    assert validate_external_url(raw) == expected


@pytest.mark.parametrize("raw", [
    "javascript:alert(1)", "JaVaScRiPt:alert(1)", "data:text/html,x", "vbscript:x",
    "file:///etc/passwd", "//evil.example/x", "ftp://example.com", "https://",
    "https://user:pw@example.com/", "https://exa mple.com/", "https://example.com/\x00",
    "https://example.com/" + "a" * 2000,
])
def test_rejects_unsafe_values(raw):
    with pytest.raises(ValueError):
        validate_external_url(raw)


def test_image_urls_must_be_https():
    with pytest.raises(ValueError):
        validate_external_url("http://i.example.com/a.jpg", require_https=True)
    assert validate_external_url("https://i.example.com/a.jpg", require_https=True)


def test_long_urls_are_not_truncated():
    url = "https://i.pinimg.com/originals/" + "a" * 850 + ".jpg?x=1"
    assert validate_external_url(url, require_https=True) == url


def test_url_host():
    assert url_host("HTTPS://WWW.Pinterest.com/pin/1") == "pinterest.com"
    assert url_host("") == ""
