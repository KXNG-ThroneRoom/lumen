"""Guarded article fetcher.

Every hop (first request, each redirect, robots.txt) goes through
``check_url`` and then connects to one of the vetted IP addresses directly.
The original hostname is sent in the ``Host`` header and, for https, used for
SNI and certificate verification via httpcore's ``sni_hostname`` request
extension, which httpcore passes to ``SSLContext.wrap_socket(server_hostname=...)``.
Our SSL context has ``check_hostname=True`` and ``CERT_REQUIRED``, so the
certificate must be valid for the original hostname even though the TCP
connection goes to a literal IP. Verification is never disabled.
"""

from __future__ import annotations

import ssl
import threading
import time
import zlib
from collections import OrderedDict
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime
import re
from urllib.parse import urljoin, urlsplit, urlunsplit

import certifi
import httpx

from .url_guard import _QUERY_SAFE, DEFAULT_PORTS, CheckedUrl, FetchError, Resolver, _normalize_percent, check_url

__all__ = [
    "ALLOWED_CONTENT_TYPES",
    "FetchLimits",
    "FetchResult",
    "USER_AGENT",
    "clear_robots_cache",
    "fetch_url",
]

USER_AGENT = "LumenBot/0.1 (+https://github.com/KXNG-ThroneRoom/lumen; public-interest claim inspection)"
ALLOWED_CONTENT_TYPES = frozenset({"text/html", "application/xhtml+xml", "text/plain"})
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
ACCESS_REFUSED_STATUSES = frozenset({401, 402, 403, 429})


@dataclass(frozen=True)
class FetchLimits:
    max_bytes: int = 10 * 1024 * 1024  # decoded bytes
    connect_timeout: float = 5.0
    read_timeout: float = 10.0
    total_deadline: float = 20.0
    max_redirects: int = 5
    robots_max_bytes: int = 500 * 1024
    robots_timeout: float = 5.0
    robots_cache_ttl: float = 3600.0


@dataclass(frozen=True)
class FetchResult:
    requested_url: str
    final_url: str
    status_code: int
    content_type: str
    charset: str | None
    body: bytes
    fetched_at: datetime
    redirect_chain: tuple[str, ...]
    resolved_ip: str
    user_agent: str


# --------------------------------------------------------------------------- #
# TLS
# --------------------------------------------------------------------------- #


def _ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context(cafile=certifi.where())
    # create_default_context already sets these; assert them so a future change
    # can never silently turn off hostname verification for pinned connections.
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


def _new_transport() -> httpx.HTTPTransport:
    # A fresh transport per request: the connection pool is keyed by the IP
    # origin, so sharing it could reuse a TLS session negotiated for a
    # different hostname that happens to live on the same IP.
    return httpx.HTTPTransport(
        verify=_ssl_context(),
        trust_env=False,
        http1=True,
        http2=False,
        retries=0,
        limits=httpx.Limits(max_connections=1, max_keepalive_connections=0),
    )


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


class _Deadline:
    def __init__(self, seconds: float) -> None:
        self._end = time.monotonic() + seconds

    def remaining(self) -> float:
        left = self._end - time.monotonic()
        if left <= 0:
            raise FetchError("timeout", "The site took too long to respond.")
        return left


def _pinned_url(checked: CheckedUrl, ip: str) -> str:
    parts = urlsplit(checked.url)
    ip_host = f"[{ip}]" if ":" in ip else ip
    netloc = ip_host if checked.port == DEFAULT_PORTS[parts.scheme] else f"{ip_host}:{checked.port}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, ""))


def _host_header(checked: CheckedUrl) -> str:
    scheme = urlsplit(checked.url).scheme
    return checked.host if checked.port == DEFAULT_PORTS[scheme] else f"{checked.host}:{checked.port}"


def _parse_content_type(value: str | None) -> tuple[str, str | None]:
    if not value:
        return "", None
    media, *params = value.split(";")
    charset = None
    for param in params:
        key, _, val = param.partition("=")
        if key.strip().lower() == "charset":
            charset = val.strip().strip("\"'").lower() or None
    return media.strip().lower(), charset


def _http_error(status: int) -> FetchError:
    if status in ACCESS_REFUSED_STATUSES:
        message = (
            "The site refused automated access or requires a login or subscription. "
            "Lumen does not get around paywalls or logins; please paste the article text "
            "or share a screenshot instead."
        )
    elif status == 404 or status == 410:
        message = "The page was not found on that site."
    elif 500 <= status < 600:
        message = "The site had an error and could not return the page."
    else:
        message = f"The site responded with an unexpected status ({status})."
    return FetchError("http_error", message, status_code=status)


class _BoundedDecoder:
    """Decode gzip/deflate incrementally, never producing more than the caller's budget + 1 bytes."""

    def __init__(self, encoding: str) -> None:
        self._encoding = encoding
        self._first = True
        if encoding == "gzip":
            self._z = zlib.decompressobj(zlib.MAX_WBITS | 16)
        elif encoding == "deflate":
            self._z = zlib.decompressobj(zlib.MAX_WBITS)
        else:
            self._z = None

    def feed(self, chunk: bytes, budget: int) -> bytes:
        """Return decoded bytes; returns at most ``budget + 1`` bytes so overflow is detectable."""

        if self._z is None:
            return chunk
        try:
            if self._encoding == "deflate" and self._first:
                self._first = False
                try:
                    return self._drain(chunk, budget)
                except zlib.error:
                    # Some servers send raw deflate without the zlib header.
                    self._z = zlib.decompressobj(-zlib.MAX_WBITS)
            self._first = False
            return self._drain(chunk, budget)
        except zlib.error:
            raise FetchError("network_error", "The site sent a corrupted compressed response.") from None

    def finish(self, budget: int) -> bytes:
        """Return any output zlib still holds at end of stream (bounded the same way)."""

        if self._z is None:
            return b""
        try:
            return self._z.flush(budget + 1)
        except zlib.error:
            raise FetchError("network_error", "The site sent a corrupted compressed response.") from None

    def _drain(self, data: bytes, budget: int) -> bytes:
        assert self._z is not None
        out = bytearray()
        while True:
            room = budget - len(out) + 1
            if room <= 0:
                break
            piece = self._z.decompress(data, room)
            out += piece
            data = self._z.unconsumed_tail
            if not data:
                break
        return bytes(out)


def _read_body(
    response: httpx.Response,
    *,
    max_bytes: int,
    deadline: _Deadline,
    truncate: bool = False,
) -> bytes:
    encodings = [
        e.strip().lower()
        for e in response.headers.get("content-encoding", "").split(",")
        if e.strip() and e.strip().lower() != "identity"
    ]
    if len(encodings) > 1 or (encodings and encodings[0] not in {"gzip", "deflate", "x-gzip"}):
        raise FetchError("unsupported_content_type", "The site used a compression format Lumen does not accept.")
    encoding = "gzip" if encodings and encodings[0] == "x-gzip" else (encodings[0] if encodings else "")

    declared = response.headers.get("content-length")
    if not truncate and not encoding and declared and declared.isdigit() and int(declared) > max_bytes:
        raise FetchError("too_large", "The page is too large to fetch.")

    if response.is_stream_consumed:
        # Only reachable with an injected transport that returned an already-buffered
        # response (e.g. httpx.MockTransport with ``content=bytes``); real network
        # transports always stream. httpx has already decoded it, so cap it as-is.
        buffered = response.content
        if len(buffered) > max_bytes:
            if truncate:
                return buffered[:max_bytes]
            raise FetchError("too_large", "The page is too large to fetch.")
        return buffered

    decoder = _BoundedDecoder(encoding)
    body = bytearray()
    raw_total = 0
    raw_iter: Iterator[bytes] = response.iter_raw()  # one item per network read
    for raw in raw_iter:
        deadline.remaining()
        raw_total += len(raw)
        budget = max_bytes - len(body)
        # The limit applies to decoded bytes (compression bombs) and to raw bytes on the wire.
        decoded = decoder.feed(raw, budget)
        if len(decoded) > budget or raw_total > max_bytes:
            if truncate:
                body += decoded[:budget]
                break
            raise FetchError("too_large", "The page is too large to fetch.")
        body += decoded
    else:
        budget = max_bytes - len(body)
        tail = decoder.finish(budget)
        if len(tail) > budget:
            if not truncate:
                raise FetchError("too_large", "The page is too large to fetch.")
            tail = tail[:budget]
        body += tail
    return bytes(body)


def _map_transport_error(exc: httpx.HTTPError) -> FetchError:
    if isinstance(exc, httpx.TimeoutException):
        return FetchError("timeout", "The site took too long to respond.")
    if isinstance(exc, httpx.ConnectError):
        return FetchError("network_error", "Could not open a secure connection to the site.")
    return FetchError("network_error", "The connection to the site failed.")


# --------------------------------------------------------------------------- #
# One guarded hop
# --------------------------------------------------------------------------- #


@dataclass
class _Hop:
    response: httpx.Response
    client: httpx.Client
    owns_transport: bool
    ip: str

    def close(self) -> None:
        self.response.close()
        if self.owns_transport:
            self.client.close()


def _send(
    checked: CheckedUrl,
    *,
    transport: httpx.BaseTransport | None,
    connect_timeout: float,
    read_timeout: float,
    deadline: _Deadline,
) -> _Hop:
    """Send a GET to one of the vetted IPs for ``checked``; never follows redirects."""

    last_error: FetchError | None = None
    for ip in checked.addresses:
        remaining = deadline.remaining()
        timeout = httpx.Timeout(
            connect=min(connect_timeout, remaining),
            read=min(read_timeout, remaining),
            write=min(read_timeout, remaining),
            pool=min(connect_timeout, remaining),
        )
        owns = transport is None
        client = httpx.Client(
            transport=transport if transport is not None else _new_transport(),
            trust_env=False,
            follow_redirects=False,
            timeout=timeout,
            headers={"User-Agent": USER_AGENT},
        )
        extensions: dict[str, object] = {}
        if urlsplit(checked.url).scheme == "https":
            extensions["sni_hostname"] = checked.host
        request = client.build_request(
            "GET",
            _pinned_url(checked, ip),
            headers={
                "Host": _host_header(checked),
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9",
                "Accept-Encoding": "gzip, deflate",
            },
            extensions=extensions,
        )
        if request.url.raw_path.decode("ascii") != _robots_target(checked.url):
            # Never send a request target other than the one that was checked.
            if owns:
                client.close()
            raise FetchError("invalid_url", "The web address could not be read.")
        try:
            response = client.send(request, stream=True, follow_redirects=False)
        except httpx.ConnectError as exc:
            # Try the next vetted address only when the connection itself failed.
            last_error = _map_transport_error(exc)
            if owns:
                client.close()
            continue
        except httpx.HTTPError as exc:
            if owns:
                client.close()
            raise _map_transport_error(exc) from None
        return _Hop(response=response, client=client, owns_transport=owns, ip=ip)

    raise last_error or FetchError("network_error", "The connection to the site failed.")


def _follow(
    checked: CheckedUrl,
    *,
    transport: httpx.BaseTransport | None,
    resolver: Resolver | None,
    limits: FetchLimits,
    deadline: _Deadline,
    respect_robots: bool,
    chain: list[str],
) -> tuple[_Hop, CheckedUrl]:
    """Follow redirects manually, re-checking every hop. Returns the final hop."""

    redirects = 0
    while True:
        if respect_robots:
            _enforce_robots(checked, transport=transport, resolver=resolver, limits=limits, deadline=deadline)
        hop = _send(
            checked,
            transport=transport,
            connect_timeout=limits.connect_timeout,
            read_timeout=limits.read_timeout,
            deadline=deadline,
        )
        status = hop.response.status_code
        if status not in REDIRECT_STATUSES:
            return hop, checked

        location = hop.response.headers.get("location")
        hop.close()
        if not location:
            raise _http_error(status)
        redirects += 1
        if redirects > limits.max_redirects:
            raise FetchError("too_many_redirects", "The site redirected too many times.")
        next_url = urljoin(checked.url, location.strip())
        checked = check_url(next_url, resolver=resolver, timeout=deadline.remaining())
        if checked.url in chain:
            raise FetchError("too_many_redirects", "The site redirected in a loop.")
        chain.append(checked.url)


# --------------------------------------------------------------------------- #
# robots.txt
# --------------------------------------------------------------------------- #

# RFC 9309 matching, written out because urllib.robotparser treats ``*`` and ``$``
# literally: a rule like ``Disallow: /*?q=`` would never match and fail open.
_ROBOTS_AGENT_NAME = "lumenbot"


def _normalize_robots_path(value: str) -> str:
    # Same percent-normalization check_url applies to paths ("%7E" == "~", hex
    # upper-cased, "%2F" kept encoded), so rules and targets compare as octets.
    return _normalize_percent(value, _QUERY_SAFE, decode_unreserved=True)


def _robots_target(url: str) -> str:
    """The exact path+query the robots decision is made on: the canonical request target."""

    parts = urlsplit(url)
    return (parts.path or "/") + (f"?{parts.query}" if parts.query else "")


@dataclass(frozen=True)
class _RobotsRules:
    rules: tuple[tuple[bool, str, re.Pattern[str]], ...]  # (allow, pattern, compiled)

    @classmethod
    def parse(cls, text: str) -> _RobotsRules:
        groups: list[tuple[list[str], list[tuple[bool, str]]]] = []
        agents: list[str] = []
        rules: list[tuple[bool, str]] = []
        in_rules = False
        for line in text.splitlines():
            line = line.split("#", 1)[0].strip()
            if ":" not in line:
                continue
            field, _, value = line.partition(":")
            field, value = field.strip().lower(), value.strip()
            if field == "user-agent":
                if in_rules:
                    groups.append((agents, rules))
                    agents, rules, in_rules = [], [], False
                agents.append(value.split("/", 1)[0].strip().lower())
            elif field in ("allow", "disallow"):
                if not agents:
                    continue  # rules before any user-agent line belong to no group
                in_rules = True
                if value:  # an empty Disallow/Allow matches nothing
                    rules.append((field == "allow", value))
        if agents:
            groups.append((agents, rules))

        ours = [r for a, r in groups if _ROBOTS_AGENT_NAME in a]
        chosen = ours or [r for a, r in groups if "*" in a]
        compiled = []
        for group in chosen:
            for allow, pattern in group:
                compiled.append((allow, pattern, _compile_robots_pattern(pattern)))
        return cls(rules=tuple(compiled))

    def allows(self, url: str) -> bool:
        target = _normalize_robots_path(_robots_target(url))
        if target == "/robots.txt":
            return True
        best: tuple[int, bool] | None = None
        for allow, pattern, regex in self.rules:
            if regex.match(target):
                key = (len(pattern), allow)  # longest match wins; on a tie, allow wins
                if best is None or key > best:
                    best = key
        return True if best is None else best[1]


def _compile_robots_pattern(pattern: str) -> re.Pattern[str]:
    anchored = pattern.endswith("$")
    body = _normalize_robots_path(pattern[:-1] if anchored else pattern)
    regex = ".*".join(re.escape(piece) for piece in body.split("*"))
    return re.compile(regex + ("$" if anchored else ""), re.DOTALL)


_ROBOTS_CACHE_MAX = 512
_robots_cache: OrderedDict[str, tuple[float, _RobotsRules | None]] = OrderedDict()
_robots_lock = threading.Lock()


def clear_robots_cache() -> None:
    with _robots_lock:
        _robots_cache.clear()


def _robots_key(checked: CheckedUrl) -> str:
    return f"{urlsplit(checked.url).scheme}://{_host_header(checked)}"


def _load_robots(
    checked: CheckedUrl,
    *,
    transport: httpx.BaseTransport | None,
    resolver: Resolver | None,
    limits: FetchLimits,
    deadline: _Deadline,
) -> _RobotsRules | None:
    """Fetch and parse robots.txt. ``None`` means allow everything."""

    robots_url = f"{_robots_key(checked)}/robots.txt"
    try:
        robots_checked = check_url(
            robots_url, resolver=resolver, timeout=min(limits.robots_timeout, deadline.remaining())
        )
        robots_deadline = _Deadline(min(limits.robots_timeout, deadline.remaining()))
        robots_limits = replace(
            limits,
            connect_timeout=min(limits.connect_timeout, limits.robots_timeout),
            read_timeout=min(limits.read_timeout, limits.robots_timeout),
        )
        hop, _ = _follow(
            robots_checked,
            transport=transport,
            resolver=resolver,
            limits=robots_limits,
            deadline=robots_deadline,
            respect_robots=False,
            chain=[robots_checked.url],
        )
    except FetchError:
        # Missing, unreachable, refused or redirected-to-blocked robots.txt: treat as allowed.
        return None
    try:
        if not 200 <= hop.response.status_code < 300:
            return None  # 4xx and 5xx both mean "no usable rules": allowed.
        try:
            raw = _read_body(hop.response, max_bytes=limits.robots_max_bytes, deadline=robots_deadline, truncate=True)
        except (FetchError, httpx.HTTPError):
            return None
    finally:
        hop.close()

    return _RobotsRules.parse(raw.decode("utf-8", errors="replace"))


def _enforce_robots(
    checked: CheckedUrl,
    *,
    transport: httpx.BaseTransport | None,
    resolver: Resolver | None,
    limits: FetchLimits,
    deadline: _Deadline,
) -> None:
    key = _robots_key(checked)
    now = time.monotonic()
    with _robots_lock:
        cached = _robots_cache.get(key)
        if cached is not None and cached[0] > now:
            _robots_cache.move_to_end(key)
            parser = cached[1]
        else:
            cached = None
    if cached is None:
        parser = _load_robots(checked, transport=transport, resolver=resolver, limits=limits, deadline=deadline)
        with _robots_lock:
            _robots_cache[key] = (time.monotonic() + limits.robots_cache_ttl, parser)
            _robots_cache.move_to_end(key)
            while len(_robots_cache) > _ROBOTS_CACHE_MAX:
                _robots_cache.popitem(last=False)
    if parser is not None and not parser.allows(checked.url):
        raise FetchError(
            "robots_disallowed",
            "This site asks automated tools not to read this page, and Lumen respects that. "
            "You can still share the page from your own browser or paste the article text instead.",
        )


# --------------------------------------------------------------------------- #
# Public entry point
# --------------------------------------------------------------------------- #


def fetch_url(
    url: str,
    *,
    transport: httpx.BaseTransport | None = None,
    resolver: Resolver | None = None,
    limits: FetchLimits | None = None,
    respect_robots: bool = True,
) -> FetchResult:
    """Fetch one public web page safely. Raises ``FetchError`` on any refusal or failure."""

    requested_url = url
    limits = limits or FetchLimits()
    deadline = _Deadline(limits.total_deadline)
    checked = check_url(url, resolver=resolver, timeout=deadline.remaining())
    chain = [checked.url]

    hop, final = _follow(
        checked,
        transport=transport,
        resolver=resolver,
        limits=limits,
        deadline=deadline,
        respect_robots=respect_robots,
        chain=chain,
    )
    try:
        status = hop.response.status_code
        if not 200 <= status < 300:
            raise _http_error(status)
        content_type, charset = _parse_content_type(hop.response.headers.get("content-type"))
        if content_type not in ALLOWED_CONTENT_TYPES:
            raise FetchError(
                "unsupported_content_type",
                "That address is not a web page or plain-text article Lumen can read.",
                status_code=status,
            )
        try:
            body = _read_body(hop.response, max_bytes=limits.max_bytes, deadline=deadline)
        except httpx.HTTPError as exc:
            raise _map_transport_error(exc) from None
    finally:
        hop.close()

    return FetchResult(
        requested_url=requested_url,
        final_url=final.url,
        status_code=status,
        content_type=content_type,
        charset=charset,
        body=body,
        fetched_at=datetime.now(UTC),
        redirect_chain=tuple(chain),
        resolved_ip=hop.ip,
        user_agent=USER_AGENT,
    )
