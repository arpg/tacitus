"""url_host reads the one host a URL names, or refuses the URL.

A URL is accepted only when the standard library, urllib3 (which requests
connects with) and this reader name the same host for it.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "preprocessor"))
import pytest  # noqa: E402
import url_host as U  # noqa: E402

PLAIN = {
    "https://site.example": ("https", "site.example", 443),
    "http://site.example/a": ("http", "site.example", 80),
    "HTTPS://WWW.Site.Example:8443/A?b=C#d": ("https", "www.site.example", 8443),
    "https://site.example:/a": ("https", "site.example", 443),
    "https://site.example/@name/post?to=a@b&n=x:y": ("https", "site.example", 443),
    "https://site.example?next=https://other.example/": ("https", "site.example", 443),
    "https://site.example/a b\\c": ("https", "site.example", 443),
    "https://my_page.site.example/": ("https", "my_page.site.example", 443),
    "https://xn--bcher-kva.example/": ("https", "xn--bcher-kva.example", 443),
    "https://b\u00fccher.example/\u00fc": ("https", "xn--bcher-kva.example", 443),
    "http://93.184.216.34:81/": ("http", "93.184.216.34", 81),
    "https://[2606:4700::1111]/": ("https", "2606:4700::1111", 443),
}
UNCLEAR = [
    "https://name@site.example/", "https://name:word@site.example/", "https://@site.example/",
    "https://:@site.example/", "https://a@b@site.example/", "https://site.example\\a/",
    "https:\\\\site.example/", "https://site example/", "https://site.example%2e/",
    "https://site%20.example/", "https://site.example:80:81/", "https://site.example:0/",
    "https://site.example:99999/", "https://site.example:8x/", "https://site.example:\uff18/",
    "https://site..example/", "https://" + "\u00fc" * 300 + "/", "https://" + "a" * 64 + ".example/", "https:///a", "https://:80/",
    "https://[::1/", "https://::1/", "https://[fe80::1%25eth0]/", "https://[site.example]/",
    "https://stra\u00dfe.example/", "https://si\u200dte.example/", "https://site\u2100.example/",
    "https://site.example/a\nb", "https://site.example/\x00", "ht\ttps://site.example/", "https:site.example",
]


@pytest.mark.parametrize("url", PLAIN)
def test_a_plain_host_reads_the_same_to_every_parser(url):
    from urllib.parse import urlsplit
    import requests
    from urllib3.util import parse_url
    web = U.read(url)
    assert (web.scheme, web.host, web.port) == PLAIN[url] and U.unclear(url) == ""
    sent = requests.Request("GET", web.url).prepare().url
    for text in (web.url, sent):
        assert urlsplit(text).hostname == web.host == parse_url(text).host.strip("[]")
        assert (parse_url(text).port or web.port) == web.port
    again = U.read(web.url)
    assert again == web, "a URL that was read reads the same again"


@pytest.mark.parametrize("url", UNCLEAR)
def test_an_unclear_host_is_refused_with_a_reason(url):
    with pytest.raises(U.UnclearURL):
        U.read(url)
    assert U.unclear(url)


@pytest.mark.parametrize("letter,name", [("\u00df", "stra{}e"), ("\u03c2", "site{}"), ("\u200d", "a{}b")])
def test_a_host_with_two_standard_names_is_refused_with_the_form_that_opens(letter, name):
    assert "xn--" in U.unclear(f"https://{name.format(letter)}.example/")
    assert U.read("https://xn--strae-oqa.example/").host == "xn--strae-oqa.example"


def test_another_scheme_is_refused_and_is_not_called_unclear():
    for url in ("file:///etc/hosts", "mailto:name@site.example", "", "/a/b", "javascript:1"):
        with pytest.raises(U.OtherScheme):
            U.read(url)
        assert U.unclear(url) == ""
    with pytest.raises(U.OtherScheme):
        U.read("http://site.example/", ("https",))


def test_a_reason_never_repeats_what_the_user_info_said():
    assert "word" not in U.unclear("https://name:word@site.example/")


def test_a_host_that_is_too_long_is_refused_before_it_is_read():
    assert U.unclear("https://" + "\u00fc" * 300 + "/") == "the host is not a plain name or address"
