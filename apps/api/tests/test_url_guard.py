from __future__ import annotations

import socket
import threading
import time

import pytest

from app.fetch import CheckedUrl, FetchError, check_url, is_public_ip
from app.fetch import url_guard
from app.fetch.url_guard import canonical_path, strip_tracking_params

PUBLIC_V4 = "93.184.215.14"
PUBLIC_V6 = "2606:2800:21f:cb07:6820:80da:af6b:8b2c"


def fake_resolver(mapping: dict[str, list[str]]):
    calls: list[tuple[str, int]] = []

    def resolve(host: str, port: int) -> list[str]:
        calls.append((host, port))
        if host not in mapping:
            raise socket.gaierror("no such host")
        return list(mapping[host])

    resolve.calls = calls  # type: ignore[attr-defined]
    return resolve


PUBLIC = fake_resolver({"example.com": [PUBLIC_V4], "news.example.org": [PUBLIC_V4, PUBLIC_V6]})


def _code(url: str, resolver=PUBLIC) -> str:
    with pytest.raises(FetchError) as info:
        check_url(url, resolver=resolver)
    assert info.value.message  # always a user-safe message
    return info.value.code


# --------------------------------------------------------------------------- #
# Happy path and normalization
# --------------------------------------------------------------------------- #


def test_public_url_is_accepted_and_normalized() -> None:
    checked = check_url("  HTTPS://Example.COM./a/b?x=1#frag  ", resolver=PUBLIC)
    assert checked == CheckedUrl(url="https://example.com/a/b?x=1", host="example.com", port=443, addresses=(PUBLIC_V4,))


def test_empty_path_becomes_slash_and_default_port_dropped() -> None:
    assert check_url("http://example.com:80", resolver=PUBLIC).url == "http://example.com/"
    assert check_url("https://example.com:443", resolver=PUBLIC).url == "https://example.com/"


def test_non_default_allowed_port_is_kept() -> None:
    checked = check_url("http://example.com:443/x", resolver=PUBLIC)
    assert checked.port == 443
    assert checked.url == "http://example.com:443/x"


def test_all_public_addresses_returned() -> None:
    checked = check_url("https://news.example.org/", resolver=PUBLIC)
    assert checked.addresses == (PUBLIC_V4, PUBLIC_V6)


def test_idn_host_is_idna_encoded_before_resolution() -> None:
    resolver = fake_resolver({"xn--bcher-kva.example": [PUBLIC_V4]})
    checked = check_url("https://bücher.example/seite", resolver=resolver)
    assert checked.host == "xn--bcher-kva.example"
    assert checked.url == "https://xn--bcher-kva.example/seite"
    assert resolver.calls == [("xn--bcher-kva.example", 443)]


def test_fragment_is_stripped() -> None:
    assert "#" not in check_url("https://example.com/p#section", resolver=PUBLIC).url


# --------------------------------------------------------------------------- #
# Scheme, port, userinfo, malformed
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.com/",
        "file:///etc/passwd",
        "gopher://example.com/",
        "javascript:alert(1)",
        "data:text/html,hi",
        "ws://example.com/",
        "dict://example.com:11211/",
    ],
)
def test_bad_schemes_blocked(url: str) -> None:
    assert _code(url) == "blocked_url"


@pytest.mark.parametrize("url", ["http://example.com:8080/", "https://example.com:22/", "http://example.com:6379/"])
def test_bad_ports_blocked(url: str) -> None:
    assert _code(url) == "blocked_url"


@pytest.mark.parametrize(
    "url",
    [
        "http://user:pw@example.com/",
        "http://user@example.com/",
        "http://example.com@127.0.0.1/",
        "https://:@example.com/",
        "http://evil.com%40example.com@example.com/",
    ],
)
def test_userinfo_blocked(url: str) -> None:
    assert _code(url) == "blocked_url"


@pytest.mark.parametrize(
    "url",
    [
        "",
        "   ",
        "example.com/path",
        "http://",
        "http:///path",
        "http://exa mple.com/",
        "http://example.com\\@evil.com/",
        "http://example.com/\nfoo",
        "http://example..com/",
        "http://.example.com/",
        "http://-bad-.example.com/",
        "http://example.com:/",
        "http://example.com:abc/",
        "http://ex%61mple.com/",
        "http://" + "a" * 64 + ".com/",
        "http://example.com/" + "a" * 3000,
    ],
)
def test_malformed_urls_invalid(url: str) -> None:
    assert _code(url) == "invalid_url"


def test_non_string_rejected() -> None:
    with pytest.raises(FetchError) as info:
        check_url(None)  # type: ignore[arg-type]
    assert info.value.code == "invalid_url"


# --------------------------------------------------------------------------- #
# IP literals and alternate encodings never reach the resolver
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://[fe80::1%25en0]/",
        f"http://{PUBLIC_V4}/",  # any IP literal is refused, even a public one
        f"http://[{PUBLIC_V6}]/",
        # alternate IPv4 encodings
        "http://2130706433/",
        "http://0177.0.0.1/",
        "http://0x7f.1/",
        "http://0x7f000001/",
        "http://127.1/",
        "http://017700000001/",
        "http://0x7f.0x0.0x0.0x1/",
        "http://127.0.0.1./",
        "http://１２７.０.０.１/",  # full-width digits normalize to 127.0.0.1
        "http://example.0x7f/",
        "http://www.example.123/",
    ],
)
def test_ip_literals_and_alternate_encodings_blocked(url: str) -> None:
    resolver = fake_resolver({})
    with pytest.raises(FetchError) as info:
        check_url(url, resolver=resolver)
    assert info.value.code in {"blocked_url", "invalid_url"}
    assert resolver.calls == []  # never handed to the OS to interpret


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost/",
        "http://LOCALHOST./",
        "http://foo.localhost/",
        "http://printer.local/",
        "http://metadata.google.internal/",
        "http://db.internal/",
        "http://intranet/",
        "http://ｌｏｃａｌｈｏｓｔ/",
        "http://1.0.0.127.in-addr.arpa/",
    ],
)
def test_internal_hostnames_blocked(url: str) -> None:
    resolver = fake_resolver({})
    assert _code(url, resolver) == "blocked_url"
    assert resolver.calls == []


# --------------------------------------------------------------------------- #
# Resolved address classes
# --------------------------------------------------------------------------- #

BLOCKED_ADDRESSES = [
    "0.0.0.0",  # unspecified
    "0.1.2.3",  # this-network
    "10.1.2.3",  # private
    "172.16.0.1",  # private
    "172.31.255.255",  # private
    "192.168.1.1",  # private
    "127.0.0.1",  # loopback
    "127.255.255.254",  # loopback
    "169.254.169.254",  # link-local / cloud metadata
    "169.254.0.1",  # link-local
    "100.64.0.1",  # CGNAT
    "100.127.255.254",  # CGNAT
    "192.0.0.8",  # IETF protocol assignments
    "192.0.2.1",  # documentation
    "198.18.0.1",  # benchmarking
    "198.51.100.7",  # documentation
    "203.0.113.9",  # documentation
    "224.0.0.1",  # multicast
    "239.255.255.250",  # multicast
    "240.0.0.1",  # reserved
    "255.255.255.255",  # broadcast
    "::",  # unspecified
    "::1",  # loopback
    "fe80::1",  # link-local
    "fe80::1%en0",  # link-local with scope
    "fc00::1",  # unique local
    "fd12:3456:789a::1",  # unique local
    "fec0::1",  # site-local
    "ff02::1",  # multicast
    "2001:db8::1",  # documentation
    "100::1",  # discard
    "::ffff:127.0.0.1",  # IPv4-mapped loopback
    "::ffff:10.0.0.1",  # IPv4-mapped private
    "::ffff:169.254.169.254",  # IPv4-mapped metadata
    "::127.0.0.1",  # IPv4-compatible
    "2002:7f00:1::1",  # 6to4 embedding 127.0.0.1
    "2002:a9fe:a9fe::1",  # 6to4 embedding 169.254.169.254
    "2002:c0a8:0101::1",  # 6to4 embedding 192.168.1.1
    "64:ff9b::7f00:1",  # NAT64 embedding 127.0.0.1
    "64:ff9b::a00:1",  # NAT64 embedding 10.0.0.1
    "64:ff9b::a9fe:a9fe",  # NAT64 embedding 169.254.169.254
    "64:ff9b:1::a00:1",  # local-use NAT64
    "2001::1",  # Teredo
    "not-an-ip",
]


@pytest.mark.parametrize("address", BLOCKED_ADDRESSES)
def test_non_public_resolved_address_blocked(address: str) -> None:
    assert is_public_ip(address) is False
    resolver = fake_resolver({"example.com": [address]})
    assert _code("https://example.com/", resolver) in {"blocked_url", "dns_failure"}


@pytest.mark.parametrize(
    "address",
    [PUBLIC_V4, "8.8.8.8", "1.1.1.1", PUBLIC_V6, "2002:0808:0808::1", "64:ff9b::808:808", "::ffff:8.8.8.8"],
)
def test_public_addresses_allowed(address: str) -> None:
    assert is_public_ip(address) is True
    resolver = fake_resolver({"example.com": [address]})
    assert check_url("https://example.com/", resolver=resolver).addresses


@pytest.mark.parametrize("private", ["10.0.0.5", "127.0.0.1", "169.254.169.254", "fd00::1", "::ffff:192.168.0.1"])
def test_mixed_public_and_private_answer_blocked(private: str) -> None:
    for answer in ([PUBLIC_V4, private], [private, PUBLIC_V4]):
        resolver = fake_resolver({"example.com": answer})
        assert _code("https://example.com/", resolver) == "blocked_url"


def test_resolver_failure_is_dns_failure() -> None:
    assert _code("https://missing.example.net/", fake_resolver({})) == "dns_failure"


def test_empty_resolution_is_dns_failure() -> None:
    assert _code("https://example.com/", fake_resolver({"example.com": []})) == "dns_failure"


def test_resolver_receives_port() -> None:
    resolver = fake_resolver({"example.com": [PUBLIC_V4]})
    check_url("http://example.com/", resolver=resolver)
    assert resolver.calls == [("example.com", 80)]


# --------------------------------------------------------------------------- #
# Tracking parameters
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("id=7&utm_source=rss&utm_Medium=feed&page=2", "id=7&page=2"),
        ("utm_source=a&fbclid=b&GCLID=c", ""),
        ("a=1&fbclid=x&a=2&fbclid=y&b=3", "a=1&a=2&b=3"),  # repeated keys, order kept
        ("q=caf%C3%A9+au+lait&x=%2F%3F&utm_campaign=z", "q=caf%C3%A9+au+lait&x=%2F%3F"),  # encodings untouched
        ("traffic_source=rss", ""),
        ("at_custom1=a&at_customfoo=b&at_medium=c&at_campaign=d&keep=1", "keep=1"),
        ("dclid=1&msclkid=2&mc_cid=3&mc_eid=4&igshid=5&ref_src=6&ref_url=7&cmpid=8&ito=9", ""),
        ("smid=1&ocid=2&ncid=3&sr_share=4&taid=5&x=1", "x=1"),
        ("utm%5Fsource=encoded-key&x=1", "x=1"),
        ("utmost=1&reference=2&item=3", "utmost=1&reference=2&item=3"),  # look-alikes kept
        ("flag&utm_source=x", "flag"),
        ("", ""),
    ],
)
def test_strip_tracking_params(query: str, expected: str) -> None:
    assert strip_tracking_params(query) == expected


def test_check_url_strips_tracking_and_drops_empty_query() -> None:
    assert check_url("https://example.com/a?utm_source=x&fbclid=y", resolver=PUBLIC).url == "https://example.com/a"
    assert check_url("https://example.com/a?b=1&UTM_TERM=x#f", resolver=PUBLIC).url == "https://example.com/a?b=1"


# --------------------------------------------------------------------------- #
# Path canonicalization
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/a/../b", "/b"),
        ("/a/./b", "/a/b"),
        ("/a/%2e%2e/b", "/b"),
        ("/a/%2E%2E/b", "/b"),
        ("/a/.%2e/b", "/b"),
        ("/a/%2e./b", "/b"),
        ("/a/%2e/b", "/a/b"),
        ("/..", "/"),
        ("/../../etc", "/etc"),
        ("/a/..", "/"),
        ("/a/.", "/a/"),
        ("/a/b/..", "/a/"),
        ("", "/"),
        ("//private", "/private"),  # duplicate slashes are collapsed
        ("/a//b", "/a/b"),
        ("/a///..//b", "/b"),
        ("/private%2F..%2Fx", "/private%2F..%2Fx"),  # %2F is never a separator
        ("/private%2f..%2fx", "/private%2F..%2Fx"),
        ("/%7ejoe/%41", "/~joe/A"),  # unreserved escapes decoded
        ("/a%zz", "/a%25zz"),  # stray percent encoded
        ("/café", "/caf%C3%A9"),
        ("/a|b^`{}<>\"", "/a%7Cb%5E%60%7B%7D%3C%3E%22"),
        ("/a;p=1:@!$'()*+,=", "/a;p=1:@!$'()*+,="),
        ("/..a/b..", "/..a/b.."),  # not dot segments
    ],
)
def test_canonical_path(path: str, expected: str) -> None:
    assert canonical_path(path) == expected
    assert canonical_path(expected) == expected  # idempotent


def test_check_url_returns_canonical_path() -> None:
    assert check_url("https://example.com/public/../private", resolver=PUBLIC).url == "https://example.com/private"
    assert check_url("https://example.com/a/%2E%2e/b?x=%7e", resolver=PUBLIC).url == "https://example.com/b?x=%7E"
    assert check_url("https://example.com", resolver=PUBLIC).url == "https://example.com/"


# --------------------------------------------------------------------------- #
# DNS lookups are bounded in time
# --------------------------------------------------------------------------- #


def blocking_resolver(release: threading.Event, answer: list[str]):
    def resolve(host: str, port: int) -> list[str]:
        release.wait(2)  # returns as soon as the test releases it
        return answer

    return resolve


def test_slow_dns_times_out_at_budget() -> None:
    release = threading.Event()
    try:
        started = time.monotonic()
        with pytest.raises(FetchError) as info:
            check_url("https://example.com/", resolver=blocking_resolver(release, [PUBLIC_V4]), timeout=0.02)
        assert info.value.code == "timeout"
        assert time.monotonic() - started < 0.15
    finally:
        release.set()


def test_zero_budget_times_out_without_lookup() -> None:
    resolver = fake_resolver({"example.com": [PUBLIC_V4]})
    with pytest.raises(FetchError) as info:
        check_url("https://example.com/", resolver=resolver, timeout=0)
    assert info.value.code == "timeout"
    assert resolver.calls == []


def test_saturated_lookup_pool_times_out_instead_of_queueing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(url_guard, "_lookup_slots", threading.BoundedSemaphore(1))
    release = threading.Event()
    try:
        with pytest.raises(FetchError):  # abandoned lookup keeps holding the only slot
            check_url("https://example.com/", resolver=blocking_resolver(release, [PUBLIC_V4]), timeout=0.01)
        started = time.monotonic()
        with pytest.raises(FetchError) as info:
            check_url("https://example.com/", resolver=PUBLIC, timeout=0.02)
        assert info.value.code == "timeout"
        assert time.monotonic() - started < 0.15
    finally:
        release.set()
    # once the slow lookup finishes, its slot is released and lookups work again
    deadline = time.monotonic() + 1
    while time.monotonic() < deadline:
        try:
            assert check_url("https://example.com/", resolver=PUBLIC, timeout=0.5).addresses == (PUBLIC_V4,)
            break
        except FetchError:
            continue
    else:
        pytest.fail("lookup slot was never released")
