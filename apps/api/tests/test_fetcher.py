from __future__ import annotations

import gzip
import ssl
import threading
import time
import zlib
from collections.abc import Callable
from datetime import UTC

import httpx
import pytest

from app.fetch import USER_AGENT, FetchError, FetchLimits, clear_robots_cache, fetch_url
from app.fetch import fetcher as fetcher_module

IP_A = "93.184.215.14"
IP_B = "151.101.1.140"
IP_V6 = "2606:2800:21f:cb07:6820:80da:af6b:8b2c"
HTML = {"content-type": "text/html; charset=UTF-8"}

Handler = Callable[[httpx.Request], httpx.Response]


@pytest.fixture(autouse=True)
def _fresh_robots_cache():
    clear_robots_cache()
    yield
    clear_robots_cache()


def resolver_for(mapping: dict[str, list[str]]):
    def resolve(host: str, port: int) -> list[str]:
        if host not in mapping:
            raise OSError("no such host")
        return list(mapping[host])

    return resolve


RESOLVER = resolver_for({"news.example.com": [IP_A], "cdn.example.net": [IP_B], "v6.example.org": [IP_V6]})


class Site:
    """MockTransport router keyed by (Host header, path). Records every request."""

    def __init__(self, routes: dict[tuple[str, str], Handler | httpx.Response]) -> None:
        self.routes = routes
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        key = (request.headers["host"], request.url.raw_path.decode().split("?")[0])
        route = self.routes.get(key)
        if route is None:
            return httpx.Response(404, headers={"content-type": "text/plain"}, content=b"nope")
        return route(request) if callable(route) else route

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)


def page(body: bytes = b"<html><p>Hello</p></html>", headers: dict[str, str] | None = None, status: int = 200) -> Handler:
    """A fresh *streaming* response per request, as a real network transport produces."""

    def respond(_: httpx.Request) -> httpx.Response:
        merged = {"content-length": str(len(body)), **(HTML if headers is None else headers)}
        return httpx.Response(status, headers=merged, stream=httpx.ByteStream(body))

    return respond


def fetch(site: Site, url: str, **kwargs) -> object:
    kwargs.setdefault("resolver", RESOLVER)
    kwargs.setdefault("respect_robots", False)
    return fetch_url(url, transport=site.transport, **kwargs)


def fetch_error(site: Site, url: str, **kwargs) -> FetchError:
    with pytest.raises(FetchError) as info:
        fetch(site, url, **kwargs)
    assert info.value.message
    return info.value


# --------------------------------------------------------------------------- #
# Basic fetch and result fields
# --------------------------------------------------------------------------- #


def test_successful_fetch_fields() -> None:
    site = Site({("news.example.com", "/story"): page()})
    result = fetch(site, "https://News.Example.com/story#top")
    assert result.requested_url == "https://News.Example.com/story#top"  # exactly what the caller passed
    assert result.final_url == "https://news.example.com/story"
    assert result.status_code == 200
    assert result.content_type == "text/html"
    assert result.charset == "utf-8"
    assert result.body == b"<html><p>Hello</p></html>"
    assert result.redirect_chain == ("https://news.example.com/story",)
    assert result.resolved_ip == IP_A
    assert result.user_agent == USER_AGENT
    assert result.fetched_at.tzinfo is not None and result.fetched_at.utcoffset() == UTC.utcoffset(None)


def test_request_targets_vetted_ip_with_original_host_header_and_sni() -> None:
    site = Site({("news.example.com", "/story"): page()})
    fetch(site, "https://news.example.com/story?id=7")
    (request,) = site.requests
    assert request.url.host == IP_A  # connects to the vetted IP, not the hostname
    assert request.url.scheme == "https"
    assert request.url.query == b"id=7"
    assert request.headers["host"] == "news.example.com"
    assert request.extensions["sni_hostname"] == "news.example.com"  # SNI + cert check use the real name
    assert request.headers["user-agent"] == USER_AGENT
    assert "cookie" not in request.headers
    assert "authorization" not in request.headers


def test_http_request_has_no_sni_extension_and_non_default_port_in_host_header() -> None:
    site = Site({("news.example.com:443", "/"): page()})
    result = fetch(site, "http://news.example.com:443/")
    (request,) = site.requests
    assert request.url.host == IP_A and request.url.port == 443
    assert "sni_hostname" not in request.extensions
    assert result.resolved_ip == IP_A


def test_ipv6_vetted_address_is_bracketed() -> None:
    site = Site({("v6.example.org", "/"): page()})
    result = fetch(site, "https://v6.example.org/")
    assert site.requests[0].url.host == IP_V6
    assert result.resolved_ip == IP_V6


def test_resolution_happens_once_per_hop_no_rebinding_window() -> None:
    answers = iter([[IP_A], ["127.0.0.1"]])  # a rebinding DNS server would flip on the 2nd lookup
    calls: list[str] = []

    def rebinding(host: str, port: int) -> list[str]:
        calls.append(host)
        return next(answers)

    site = Site({("news.example.com", "/"): page()})
    result = fetch(site, "https://news.example.com/", resolver=rebinding)
    assert calls == ["news.example.com"]
    assert site.requests[0].url.host == IP_A
    assert result.resolved_ip == IP_A


def test_ssl_context_keeps_hostname_verification() -> None:
    ctx = fetcher_module._ssl_context()
    assert ctx.check_hostname is True
    assert ctx.verify_mode == ssl.CERT_REQUIRED


def test_guard_runs_before_any_request() -> None:
    site = Site({})
    assert fetch_error(site, "http://169.254.169.254/latest/meta-data/").code == "blocked_url"
    assert fetch_error(site, "http://localhost/").code == "blocked_url"
    assert fetch_error(site, "https://evil.example/", resolver=resolver_for({"evil.example": ["10.0.0.1"]})).code == (
        "blocked_url"
    )
    assert site.requests == []


# --------------------------------------------------------------------------- #
# Redirects
# --------------------------------------------------------------------------- #


def redirect(location: str, status: int = 302) -> httpx.Response:
    return httpx.Response(status, headers={"location": location})


def test_relative_redirect_resolution_and_chain() -> None:
    site = Site(
        {
            ("news.example.com", "/a/start"): redirect("next"),
            ("news.example.com", "/a/next"): redirect("/final?x=1", 301),
            ("news.example.com", "/final"): page(),
        }
    )
    result = fetch(site, "https://news.example.com/a/start")
    assert result.redirect_chain == (
        "https://news.example.com/a/start",
        "https://news.example.com/a/next",
        "https://news.example.com/final?x=1",
    )
    assert result.final_url == "https://news.example.com/final?x=1"


def test_cross_host_redirect_reports_final_ip() -> None:
    site = Site(
        {
            ("news.example.com", "/"): redirect("https://cdn.example.net/article", 308),
            ("cdn.example.net", "/article"): page(),
        }
    )
    result = fetch(site, "https://news.example.com/")
    assert result.resolved_ip == IP_B
    assert site.requests[1].url.host == IP_B
    assert site.requests[1].headers["host"] == "cdn.example.net"
    assert result.redirect_chain[-1] == "https://cdn.example.net/article"


@pytest.mark.parametrize(
    "location",
    [
        "http://127.0.0.1/admin",
        "http://169.254.169.254/latest/meta-data/",
        "http://localhost:80/",
        "http://internal.example.com/",
        "file:///etc/passwd",
        "gopher://news.example.com/",
        "http://news.example.com:6379/",
        "http://user:pw@news.example.com/",
        "http://2130706433/",
    ],
)
def test_redirect_to_blocked_target_is_refused(location: str) -> None:
    resolver = resolver_for({"news.example.com": [IP_A], "internal.example.com": ["10.0.0.7"]})
    site = Site({("news.example.com", "/"): redirect(location)})
    error = fetch_error(site, "https://news.example.com/", resolver=resolver)
    assert error.code in {"blocked_url", "invalid_url"}
    assert len(site.requests) == 1  # the blocked hop was never requested


def test_redirect_loop_is_stopped() -> None:
    site = Site({("news.example.com", "/a"): redirect("/b"), ("news.example.com", "/b"): redirect("/a")})
    assert fetch_error(site, "https://news.example.com/a").code == "too_many_redirects"
    assert len(site.requests) <= 3


def test_too_many_redirects() -> None:
    routes: dict = {("news.example.com", f"/r{i}"): redirect(f"/r{i + 1}") for i in range(10)}
    site = Site(routes)
    assert fetch_error(site, "https://news.example.com/r0", limits=FetchLimits(max_redirects=3)).code == (
        "too_many_redirects"
    )
    assert len(site.requests) == 4  # initial request + 3 allowed redirects


def test_redirects_within_limit_succeed() -> None:
    routes: dict = {("news.example.com", f"/r{i}"): redirect(f"/r{i + 1}") for i in range(3)}
    routes[("news.example.com", "/r3")] = page()
    result = fetch(Site(routes), "https://news.example.com/r0", limits=FetchLimits(max_redirects=3))
    assert len(result.redirect_chain) == 4


def test_redirect_without_location_is_http_error() -> None:
    site = Site({("news.example.com", "/"): httpx.Response(302)})
    error = fetch_error(site, "https://news.example.com/")
    assert (error.code, error.status_code) == ("http_error", 302)


# --------------------------------------------------------------------------- #
# Size, compression, timeouts
# --------------------------------------------------------------------------- #


def test_size_cap_without_content_length() -> None:
    def streaming(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers=HTML, content=iter([b"x" * 4000] * 10))

    site = Site({("news.example.com", "/big"): streaming})
    assert "content-length" not in streaming(httpx.Request("GET", "https://x.test/")).headers
    error = fetch_error(site, "https://news.example.com/big", limits=FetchLimits(max_bytes=10_000))
    assert error.code == "too_large"


def test_lying_small_content_length_does_not_bypass_cap() -> None:
    def lying(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={**HTML, "content-length": "10"}, content=iter([b"y" * 5000] * 5))

    site = Site({("news.example.com", "/"): lying})
    assert fetch_error(site, "https://news.example.com/", limits=FetchLimits(max_bytes=10_000)).code == "too_large"


def test_large_declared_content_length_rejected_early() -> None:
    site = Site({("news.example.com", "/"): page(b"z" * 20_000)})
    assert fetch_error(site, "https://news.example.com/", limits=FetchLimits(max_bytes=10_000)).code == "too_large"


def test_body_exactly_at_limit_is_accepted() -> None:
    site = Site({("news.example.com", "/"): page(b"a" * 10_000)})
    assert len(fetch(site, "https://news.example.com/", limits=FetchLimits(max_bytes=10_000)).body) == 10_000


@pytest.mark.parametrize("encoding", ["gzip", "deflate"])
def test_compression_bomb_limited_by_decoded_size(encoding: str) -> None:
    raw = b"\0" * 5_000_000
    compressed = gzip.compress(raw) if encoding == "gzip" else zlib.compress(raw)
    assert len(compressed) < 10_000
    site = Site({("news.example.com", "/"): page(compressed, {**HTML, "content-encoding": encoding})})
    assert fetch_error(site, "https://news.example.com/", limits=FetchLimits(max_bytes=100_000)).code == "too_large"


@pytest.mark.parametrize("encoding", ["gzip", "deflate", "raw-deflate"])
def test_compressed_body_is_decoded(encoding: str) -> None:
    body = b"<html>" + b"news " * 1000 + b"</html>"
    if encoding == "gzip":
        data = gzip.compress(body)
    elif encoding == "deflate":
        data = zlib.compress(body)
    else:
        c = zlib.compressobj(wbits=-zlib.MAX_WBITS)
        data = c.compress(body) + c.flush()
        encoding = "deflate"
    site = Site({("news.example.com", "/"): page(data, {**HTML, "content-encoding": encoding})})
    assert fetch(site, "https://news.example.com/").body == body
    assert site.requests[0].headers["accept-encoding"] == "gzip, deflate"


def test_unrequested_compression_rejected() -> None:
    site = Site({("news.example.com", "/"): page(b"???", {**HTML, "content-encoding": "br"})})
    assert fetch_error(site, "https://news.example.com/").code == "unsupported_content_type"


def test_transport_timeout_maps_to_timeout() -> None:
    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    assert fetch_error(Site({("news.example.com", "/"): slow}), "https://news.example.com/").code == "timeout"


def test_total_deadline_enforced_while_streaming(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = iter(float(i) for i in range(0, 1000, 5))  # every call advances 5 s; no real sleeping
    monkeypatch.setattr(fetcher_module.time, "monotonic", lambda: next(clock))

    def drip(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers=HTML, content=iter([b"a"] * 100))

    site = Site({("news.example.com", "/"): drip})
    assert fetch_error(site, "https://news.example.com/", limits=FetchLimits(total_deadline=20)).code == "timeout"


def test_connect_error_tries_next_vetted_address_then_fails() -> None:
    attempts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(request.url.host)
        if request.url.host == IP_A:
            raise httpx.ConnectError("refused", request=request)
        return page()(request)

    resolver = resolver_for({"news.example.com": [IP_A, IP_B]})
    result = fetch_url("https://news.example.com/", transport=httpx.MockTransport(handler), resolver=resolver, respect_robots=False)
    assert attempts == [IP_A, IP_B]
    assert result.resolved_ip == IP_B

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(FetchError) as info:
        fetch_url("https://news.example.com/", transport=httpx.MockTransport(refuse), resolver=resolver, respect_robots=False)
    assert info.value.code == "network_error"


# --------------------------------------------------------------------------- #
# Status codes and content types
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("status", [401, 402, 403, 429])
def test_access_refused_statuses(status: int) -> None:
    site = Site({("news.example.com", "/"): page(b"denied", status=status)})
    error = fetch_error(site, "https://news.example.com/")
    assert error.code == "http_error"
    assert error.status_code == status
    lowered = error.message.lower()
    assert "refused automated access" in lowered and "login" in lowered
    assert "paste" in lowered and "screenshot" in lowered


def test_404_is_http_error_not_found() -> None:
    error = fetch_error(Site({}), "https://news.example.com/missing")
    assert (error.code, error.status_code) == ("http_error", 404)
    assert "not found" in error.message.lower()
    assert "login" not in error.message.lower()


def test_500_is_http_error() -> None:
    site = Site({("news.example.com", "/"): page(status=503)})
    error = fetch_error(site, "https://news.example.com/")
    assert (error.code, error.status_code) == ("http_error", 503)


@pytest.mark.parametrize(
    "content_type",
    ["application/pdf", "image/png", "application/json", "application/octet-stream", "text/javascript", ""],
)
def test_unsupported_content_type(content_type: str) -> None:
    headers = {"content-type": content_type} if content_type else {}
    site = Site({("news.example.com", "/"): page(b"data", headers)})
    assert fetch_error(site, "https://news.example.com/").code == "unsupported_content_type"


@pytest.mark.parametrize(
    ("header", "media", "charset"),
    [
        ("text/html", "text/html", None),
        ("TEXT/HTML; Charset=\"ISO-8859-1\"", "text/html", "iso-8859-1"),
        ("application/xhtml+xml; charset=utf-8", "application/xhtml+xml", "utf-8"),
        ("text/plain;charset=windows-1252", "text/plain", "windows-1252"),
    ],
)
def test_allowed_content_types_and_charset(header: str, media: str, charset: str | None) -> None:
    site = Site({("news.example.com", "/"): page(b"text", {"content-type": header})})
    result = fetch(site, "https://news.example.com/")
    assert (result.content_type, result.charset) == (media, charset)


def test_already_buffered_mock_response_is_still_size_capped() -> None:
    site = Site({("news.example.com", "/"): httpx.Response(200, headers=HTML, content=b"b" * 20_000)})
    assert fetch(site, "https://news.example.com/").body == b"b" * 20_000
    assert fetch_error(site, "https://news.example.com/", limits=FetchLimits(max_bytes=10_000)).code == "too_large"


# --------------------------------------------------------------------------- #
# robots.txt
# --------------------------------------------------------------------------- #


def robots(text: str, status: int = 200) -> Handler:
    return page(text.encode(), {"content-type": "text/plain"}, status)


def test_robots_disallow_for_our_agent() -> None:
    site = Site(
        {
            ("news.example.com", "/robots.txt"): robots("User-agent: LumenBot\nDisallow: /private/\n"),
            ("news.example.com", "/private/story"): page(),
        }
    )
    error = fetch_error(site, "https://news.example.com/private/story", respect_robots=True)
    assert error.code == "robots_disallowed"
    assert [r.url.path for r in site.requests] == ["/robots.txt"]
    assert site.requests[0].url.host == IP_A  # robots goes through the same pinned path
    assert site.requests[0].headers["host"] == "news.example.com"


def test_robots_wildcard_disallow_all() -> None:
    site = Site({("news.example.com", "/robots.txt"): robots("User-agent: *\nDisallow: /\n")})
    assert fetch_error(site, "https://news.example.com/x", respect_robots=True).code == "robots_disallowed"


def test_robots_allows_other_paths_and_other_agents_rules_ignored() -> None:
    site = Site(
        {
            ("news.example.com", "/robots.txt"): robots(
                "User-agent: OtherBot\nDisallow: /\n\nUser-agent: LumenBot\nDisallow: /private/\n"
            ),
            ("news.example.com", "/public/story"): page(),
        }
    )
    assert fetch(site, "https://news.example.com/public/story", respect_robots=True).status_code == 200


@pytest.mark.parametrize("status", [404, 410, 401, 403, 500, 503])
def test_robots_error_statuses_mean_allowed(status: int) -> None:
    site = Site(
        {
            ("news.example.com", "/robots.txt"): robots("User-agent: *\nDisallow: /\n", status=status),
            ("news.example.com", "/story"): page(),
        }
    )
    assert fetch(site, "https://news.example.com/story", respect_robots=True).status_code == 200


def test_robots_404_allows() -> None:
    site = Site({("news.example.com", "/story"): page()})  # robots.txt falls through to 404
    result = fetch(site, "https://news.example.com/story", respect_robots=True)
    assert result.status_code == 200
    assert [r.url.path for r in site.requests] == ["/robots.txt", "/story"]


def test_robots_timeout_means_allowed() -> None:
    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    site = Site({("news.example.com", "/robots.txt"): slow, ("news.example.com", "/story"): page()})
    assert fetch(site, "https://news.example.com/story", respect_robots=True).status_code == 200


def test_robots_redirect_to_private_address_is_not_followed() -> None:
    site = Site(
        {
            ("news.example.com", "/robots.txt"): redirect("http://127.0.0.1/robots.txt"),
            ("news.example.com", "/story"): page(),
        }
    )
    assert fetch(site, "https://news.example.com/story", respect_robots=True).status_code == 200
    assert all(r.url.host == IP_A for r in site.requests)


def test_robots_checked_for_each_redirect_hop() -> None:
    site = Site(
        {
            ("news.example.com", "/robots.txt"): robots(""),
            ("news.example.com", "/go"): redirect("https://cdn.example.net/blocked"),
            ("cdn.example.net", "/robots.txt"): robots("User-agent: *\nDisallow: /blocked\n"),
        }
    )
    assert fetch_error(site, "https://news.example.com/go", respect_robots=True).code == "robots_disallowed"


def test_robots_cached_per_host() -> None:
    site = Site(
        {
            ("news.example.com", "/robots.txt"): robots("User-agent: *\nDisallow: /no\n"),
            ("news.example.com", "/a"): page(),
            ("news.example.com", "/b"): page(),
        }
    )
    fetch(site, "https://news.example.com/a", respect_robots=True)
    fetch(site, "https://news.example.com/b", respect_robots=True)
    assert [r.url.path for r in site.requests].count("/robots.txt") == 1


def test_robots_cache_expires(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [1000.0]
    monkeypatch.setattr(fetcher_module.time, "monotonic", lambda: now[0])
    site = Site({("news.example.com", "/robots.txt"): robots(""), ("news.example.com", "/a"): page()})
    fetch(site, "https://news.example.com/a", respect_robots=True)
    now[0] += 3601
    fetch(site, "https://news.example.com/a", respect_robots=True)
    assert [r.url.path for r in site.requests].count("/robots.txt") == 2


def test_robots_cache_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fetcher_module, "_ROBOTS_CACHE_MAX", 3)
    hosts = [f"h{i}.example.com" for i in range(6)]
    resolver = resolver_for({h: [IP_A] for h in hosts})
    site = Site({(h, "/"): page() for h in hosts})
    for h in hosts:
        fetch(site, f"https://{h}/", resolver=resolver, respect_robots=True)
    assert len(fetcher_module._robots_cache) == 3


def test_respect_robots_false_skips_robots() -> None:
    site = Site(
        {
            ("news.example.com", "/robots.txt"): robots("User-agent: *\nDisallow: /\n"),
            ("news.example.com", "/story"): page(),
        }
    )
    assert fetch(site, "https://news.example.com/story", respect_robots=False).status_code == 200
    assert [r.url.path for r in site.requests] == ["/story"]


def test_robots_body_is_size_capped() -> None:
    big = "User-agent: *\nDisallow: /secret\n" + "# filler\n" * 100_000
    site = Site({("news.example.com", "/robots.txt"): robots(big), ("news.example.com", "/secret"): page()})
    # The rules at the top are still applied even though the file is truncated.
    assert fetch_error(site, "https://news.example.com/secret", respect_robots=True).code == "robots_disallowed"


# --------------------------------------------------------------------------- #
# Client configuration
# --------------------------------------------------------------------------- #


def test_no_proxy_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://10.0.0.1:3128")
    monkeypatch.setenv("HTTP_PROXY", "http://10.0.0.1:3128")
    monkeypatch.setenv("ALL_PROXY", "http://10.0.0.1:3128")
    transport = fetcher_module._new_transport()
    try:
        # A proxy-less pool is a plain ConnectionPool, not an HTTPProxy pool.
        assert type(transport._pool).__name__ == "ConnectionPool"
    finally:
        transport.close()
    site = Site({("news.example.com", "/"): page()})
    assert fetch(site, "https://news.example.com/").status_code == 200


def test_cookies_are_not_replayed_between_hops() -> None:
    site = Site(
        {
            ("news.example.com", "/a"): httpx.Response(302, headers={"location": "/b", "set-cookie": "sid=abc; Path=/"}),
            ("news.example.com", "/b"): page(),
        }
    )
    fetch(site, "https://news.example.com/a")
    assert "cookie" not in site.requests[1].headers


# --------------------------------------------------------------------------- #
# Default limits, tracking parameters, robots wildcards
# --------------------------------------------------------------------------- #


def test_default_size_cap_is_10_mb_decoded() -> None:
    assert FetchLimits().max_bytes == 10 * 1024 * 1024
    body = b"<p>" + b"article text " * 600_000  # ~7.2 MB decoded, like a large real article
    site = Site({("news.example.com", "/"): page(gzip.compress(body), {**HTML, "content-encoding": "gzip"})})
    assert fetch(site, "https://news.example.com/").body == body


def test_default_cap_still_stops_compression_bomb() -> None:
    bomb = gzip.compress(b"\0" * (11 * 1024 * 1024))
    site = Site({("news.example.com", "/"): page(bomb, {**HTML, "content-encoding": "gzip"})})
    assert fetch_error(site, "https://news.example.com/").code == "too_large"


def test_tracking_params_stripped_before_fetch_and_in_chain() -> None:
    site = Site({("news.example.com", "/story"): page()})
    raw = "https://news.example.com/story?utm_source=rss&id=7&fbclid=abc"
    result = fetch(site, raw)
    assert result.requested_url == raw
    assert result.redirect_chain[0] == "https://news.example.com/story?id=7"
    assert result.final_url == "https://news.example.com/story?id=7"
    assert site.requests[0].url.query == b"id=7"


def test_tracking_params_stripped_on_redirect_hops() -> None:
    site = Site(
        {
            ("news.example.com", "/a"): redirect("/b?gclid=1&page=2&utm_medium=x"),
            ("news.example.com", "/b"): page(),
        }
    )
    result = fetch(site, "https://news.example.com/a")
    assert result.redirect_chain == ("https://news.example.com/a", "https://news.example.com/b?page=2")
    assert site.requests[1].url.query == b"page=2"


def test_robots_wildcard_rule_avoided_by_stripping_tracking_param() -> None:
    site = Site(
        {
            ("news.example.com", "/robots.txt"): robots(
                "User-agent: *\nDisallow: /*?traffic_source=\nDisallow: /*&traffic_source=\n"
            ),
            ("news.example.com", "/news/2026/story"): page(),
        }
    )
    result = fetch(site, "https://news.example.com/news/2026/story?traffic_source=rss", respect_robots=True)
    assert result.status_code == 200
    assert result.final_url == "https://news.example.com/news/2026/story"


@pytest.mark.parametrize(
    ("rules", "path", "allowed"),
    [
        ("Disallow: /*?q=", "/search?q=x", False),
        ("Disallow: /*?q=", "/search", True),
        ("Disallow: /*?q=", "/search?other=1&q=x", True),  # "?q=" must directly follow the path
        ("Disallow: /*.pdf$", "/files/a.pdf", False),
        ("Disallow: /*.pdf$", "/files/a.pdf?download=1", True),
        ("Disallow: /fish*", "/fishing", False),
        ("Disallow: /private/\nAllow: /private/open", "/private/open/story", True),
        ("Disallow: /private/\nAllow: /private/open", "/private/closed", False),
        ("Disallow: /page\nAllow: /page", "/page", True),  # tie goes to allow
        ("Disallow: /%7Ejoe/", "/~joe/index.html", False),  # percent-encoding normalized
        ("Disallow:", "/anything", True),  # empty disallow allows everything
    ],
)
def test_robots_rfc9309_matching(rules: str, path: str, allowed: bool) -> None:
    parsed = fetcher_module._RobotsRules.parse(f"User-agent: *\n{rules}\n")
    assert parsed.allows(f"https://news.example.com{path}") is allowed


def test_robots_specific_group_overrides_wildcard_group() -> None:
    text = "User-agent: *\nDisallow: /\n\nUser-agent: LumenBot/2.0\nUser-agent: other\nDisallow: /x\n"
    parsed = fetcher_module._RobotsRules.parse(text)
    assert parsed.allows("https://news.example.com/story") is True
    assert parsed.allows("https://news.example.com/x/y") is False


# --------------------------------------------------------------------------- #
# One canonical URL for robots, request line, chain and final_url
# --------------------------------------------------------------------------- #


def test_audit_dot_segment_robots_bypass_is_closed() -> None:
    site = Site(
        {
            ("news.example.com", "/robots.txt"): robots("User-agent: *\nDisallow: /private\n"),
            ("news.example.com", "/private"): page(b"secret"),
        }
    )
    for url in (
        "https://news.example.com/private",
        "https://news.example.com/public/../private",
        "https://news.example.com/public/%2e%2e/private",
        "https://news.example.com//private",
    ):
        clear_robots_cache()
        site.requests.clear()
        error = fetch_error(site, url, respect_robots=True)
        assert error.code == "robots_disallowed"
        assert [r.url.raw_path for r in site.requests] == [b"/robots.txt"]  # /private never requested


def test_robots_disallowed_message_tells_reader_what_to_do() -> None:
    site = Site({("news.example.com", "/robots.txt"): robots("User-agent: *\nDisallow: /\n")})
    message = fetch_error(site, "https://news.example.com/x", respect_robots=True).message.lower()
    assert "automated tools" in message and "respects" in message
    assert "browser" in message and "paste" in message


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/a/../b", "/b"),
        ("/a/./b", "/a/b"),
        ("/a/%2e%2e/b", "/b"),
        ("/a/%2E%2E/b", "/b"),
        ("/a/.%2e/b", "/b"),
        ("/..", "/"),
        ("/a/..", "/"),
        ("//private", "/private"),
        ("/a//b", "/a/b"),
        ("/private%2F..%2Fx", "/private%2F..%2Fx"),
        ("/a/b/.", "/a/b/"),
        ("/caf\u00e9?q=a|b", "/caf%C3%A9?q=a%7Cb"),
    ],
)
def test_request_target_equals_robots_target(monkeypatch: pytest.MonkeyPatch, path: str, expected: str) -> None:
    evaluated: list[str] = []
    real = fetcher_module._robots_target

    def spy(url: str) -> str:
        target = real(url)
        evaluated.append(target)
        return target

    monkeypatch.setattr(fetcher_module, "_robots_target", spy)
    seen: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.raw_path == b"/robots.txt":
            return robots("User-agent: *\nDisallow: /nothing-matches\n")(request)
        seen.append(request.url.raw_path)
        return page()(request)

    result = fetch_url(
        f"https://news.example.com{path}", transport=httpx.MockTransport(handler), resolver=RESOLVER, respect_robots=True
    )
    assert seen == [expected.encode()]
    assert expected in evaluated  # the robots decision was made on exactly this target
    assert result.final_url == f"https://news.example.com{expected}"
    assert result.redirect_chain == (result.final_url,)


def test_redirect_hop_is_canonicalized_before_robots_and_request() -> None:
    site = Site(
        {
            ("news.example.com", "/robots.txt"): robots("User-agent: *\nDisallow: /private\n"),
            ("news.example.com", "/start"): redirect("/public/%2E%2E/private"),
            ("news.example.com", "/private"): page(b"secret"),
        }
    )
    assert fetch_error(site, "https://news.example.com/start", respect_robots=True).code == "robots_disallowed"
    assert b"/private" not in [r.url.raw_path for r in site.requests]

    site2 = Site({("news.example.com", "/start"): redirect("/a/./b/../c"), ("news.example.com", "/a/c"): page()})
    result = fetch(site2, "https://news.example.com/start")
    assert result.redirect_chain == ("https://news.example.com/start", "https://news.example.com/a/c")
    assert site2.requests[1].url.raw_path == b"/a/c"


# --------------------------------------------------------------------------- #
# DNS is bounded by the total deadline
# --------------------------------------------------------------------------- #


def slow_on_call(slow_calls: set[int], release: threading.Event):
    calls: list[str] = []

    def resolve(host: str, port: int) -> list[str]:
        calls.append(host)
        if len(calls) in slow_calls:
            release.wait(2)  # returns as soon as the test releases it
        return [IP_A] if host == "news.example.com" else [IP_B]

    return resolve


@pytest.mark.parametrize(
    ("slow_call", "respect_robots"),
    [
        (1, False),  # first lookup
        (2, False),  # redirect hop lookup
        (2, True),  # robots.txt lookup (then the deadline is spent before the page request)
    ],
)
def test_slow_dns_respects_total_deadline(slow_call: int, respect_robots: bool) -> None:
    release = threading.Event()
    site = Site(
        {
            ("news.example.com", "/robots.txt"): robots(""),
            ("news.example.com", "/"): redirect("https://cdn.example.net/a"),
            ("cdn.example.net", "/a"): page(),
        }
    )
    try:
        started = time.monotonic()
        error = fetch_error(
            site,
            "https://news.example.com/",
            resolver=slow_on_call({slow_call}, release),
            limits=FetchLimits(total_deadline=0.05, robots_timeout=0.05),
            respect_robots=respect_robots,
        )
        assert error.code == "timeout"
        assert time.monotonic() - started < 0.2
    finally:
        release.set()
