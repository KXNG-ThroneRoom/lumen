"""URL safety guard: the SSRF boundary for every outbound fetch Lumen makes.

``check_url`` parses and normalizes a user-supplied URL, refuses anything that
is not a plain public http(s) web address, resolves the host, and refuses the
URL if ANY resolved address is not globally routable. The vetted addresses
are returned so the fetcher can connect to exactly those IPs (DNS rebinding
defence) instead of resolving the hostname a second time.

Follows the OWASP SSRF Prevention Cheat Sheet: allow-list schemes and ports,
no credentials in URLs, no IP literals, no alternate IPv4 encodings, no
internal-only names, and a deny-by-default view of IP address space.
"""

from __future__ import annotations

import ipaddress
import re
import socket
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit, urlunsplit

import httpx
import idna

__all__ = [
    "ALLOWED_PORTS",
    "ALLOWED_SCHEMES",
    "CheckedUrl",
    "FETCH_ERROR_CODES",
    "FetchError",
    "Resolver",
    "canonical_path",
    "check_url",
    "default_resolver",
    "is_public_ip",
    "strip_tracking_params",
]

Resolver = Callable[[str, int], list[str]]

ALLOWED_SCHEMES = frozenset({"http", "https"})
ALLOWED_PORTS = frozenset({80, 443})
DEFAULT_PORTS = {"http": 80, "https": 443}
MAX_URL_LENGTH = 2048
MAX_HOST_LENGTH = 253

FETCH_ERROR_CODES = frozenset(
    {
        "invalid_url",
        "blocked_url",
        "dns_failure",
        "robots_disallowed",
        "timeout",
        "too_large",
        "too_many_redirects",
        "http_error",
        "unsupported_content_type",
        "network_error",
    }
)


class FetchError(Exception):
    """A fetch was refused or failed. ``message`` is safe to show a user."""

    code: str
    message: str
    status_code: int | None

    def __init__(self, code: str, message: str, status_code: int | None = None) -> None:
        if code not in FETCH_ERROR_CODES:
            raise ValueError(f"unknown FetchError code: {code!r}")
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code

    def __repr__(self) -> str:
        return f"FetchError(code={self.code!r}, message={self.message!r}, status_code={self.status_code!r})"


@dataclass(frozen=True)
class CheckedUrl:
    url: str  # normalized URL (IDNA host, no fragment, default port omitted)
    host: str  # ASCII (IDNA-encoded) hostname, lowercase, no trailing dot
    port: int
    addresses: tuple[str, ...]  # vetted public IPs the host resolved to

    @property
    def scheme(self) -> str:
        return self.url.split(":", 1)[0]


# --------------------------------------------------------------------------- #
# IP address policy
# --------------------------------------------------------------------------- #

# Explicit deny list. Python's ``is_global`` covers most of this, but its
# tables have changed between releases, so the policy is pinned here as well.
_BLOCKED_V4 = tuple(
    ipaddress.IPv4Network(n)
    for n in (
        "0.0.0.0/8",  # "this network", unspecified
        "10.0.0.0/8",  # private
        "100.64.0.0/10",  # carrier-grade NAT (shared address space)
        "127.0.0.0/8",  # loopback
        "169.254.0.0/16",  # link-local, incl. 169.254.169.254 cloud metadata
        "172.16.0.0/12",  # private
        "192.0.0.0/24",  # IETF protocol assignments
        "192.0.2.0/24",  # documentation (TEST-NET-1)
        "192.88.99.0/24",  # deprecated 6to4 relay anycast
        "192.168.0.0/16",  # private
        "198.18.0.0/15",  # benchmarking
        "198.51.100.0/24",  # documentation (TEST-NET-2)
        "203.0.113.0/24",  # documentation (TEST-NET-3)
        "224.0.0.0/4",  # multicast
        "240.0.0.0/4",  # reserved, incl. 255.255.255.255 broadcast
    )
)

_BLOCKED_V6 = tuple(
    ipaddress.IPv6Network(n)
    for n in (
        "::/96",  # unspecified, loopback, deprecated IPv4-compatible
        "64:ff9b:1::/48",  # local-use NAT64
        "100::/64",  # discard-only
        "2001::/32",  # Teredo (embeds obfuscated IPv4)
        "2001:10::/28",  # deprecated ORCHID
        "2001:db8::/32",  # documentation
        "3fff::/20",  # documentation
        "5f00::/16",  # SRv6 SIDs
        "fc00::/7",  # unique local
        "fe80::/10",  # link-local
        "fec0::/10",  # deprecated site-local
        "ff00::/8",  # multicast
    )
)

_NAT64_WKP = ipaddress.IPv6Network("64:ff9b::/96")


def _embedded_ipv4(ip: ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    """Return an IPv4 address embedded in an IPv6 address by a transition mechanism."""

    if ip.ipv4_mapped is not None:  # ::ffff:a.b.c.d
        return ip.ipv4_mapped
    if ip.sixtofour is not None:  # 2002:aabb:ccdd::/48
        return ip.sixtofour
    if ip in _NAT64_WKP:  # 64:ff9b::a.b.c.d
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return None


def is_public_ip(value: str | ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """True only for globally routable unicast addresses. Deny by default."""

    try:
        ip = value if not isinstance(value, str) else ipaddress.ip_address(value.split("%", 1)[0])
    except ValueError:
        return False

    if isinstance(ip, ipaddress.IPv6Address):
        if ip.scope_id:
            return False
        if any(ip in net for net in _BLOCKED_V6):
            return False
        embedded = _embedded_ipv4(ip)
        if embedded is not None:
            # IPv4-mapped / 6to4 / NAT64: the address that is actually reached is the IPv4 one.
            return is_public_ip(embedded)
    elif any(ip in net for net in _BLOCKED_V4):
        return False

    return bool(
        ip.is_global
        and not ip.is_private
        and not ip.is_loopback
        and not ip.is_link_local
        and not ip.is_multicast
        and not ip.is_reserved
        and not ip.is_unspecified
    )


# --------------------------------------------------------------------------- #
# Hostname policy
# --------------------------------------------------------------------------- #

_BLOCKED_HOSTNAMES = frozenset({"localhost", "localhost.localdomain", "broadcasthost"})
_BLOCKED_SUFFIXES = (
    ".localhost",
    ".local",
    ".internal",
    ".localdomain",
    ".home.arpa",
    ".arpa",
    ".onion",
)
_LABEL_RE = re.compile(r"^(?!-)[a-z0-9_-]{1,63}(?<!-)$")
# A final label that WHATWG/inet_aton would treat as a number: decimal, octal or hex.
_NUMERIC_LABEL_RE = re.compile(r"^(0x[0-9a-f]*|[0-9]+)$")
_FORBIDDEN_URL_CHARS = re.compile(r"[\x00-\x20\x7f\\]")


def _blocked(message: str) -> FetchError:
    return FetchError("blocked_url", message)


def _invalid(message: str) -> FetchError:
    return FetchError("invalid_url", message)


def _encode_host(raw_host: str) -> str:
    host = raw_host.lower()
    if host.endswith("."):
        host = host[:-1]
    if not host or host.startswith(".") or ".." in host:
        raise _invalid("The web address has an empty or malformed host name.")
    try:
        ascii_host = host if host.isascii() else idna.encode(host, uts46=True).decode("ascii")
    except (idna.IDNAError, UnicodeError):
        raise _invalid("The web address has a host name that is not valid.") from None
    ascii_host = ascii_host.lower()
    if len(ascii_host) > MAX_HOST_LENGTH:
        raise _invalid("The web address has a host name that is too long.")
    labels = ascii_host.split(".")
    if not all(_LABEL_RE.match(label) for label in labels):
        raise _invalid("The web address has a host name that is not valid.")
    return ascii_host


def _check_hostname_policy(host: str) -> None:
    labels = host.split(".")
    # Alternate IPv4 encodings ("2130706433", "0177.0.0.1", "0x7f.1", "127.1"): any
    # host whose last label is numeric is parsed as an address by browsers and by
    # inet_aton. Refuse them outright instead of letting the OS interpret them.
    if _NUMERIC_LABEL_RE.match(labels[-1]):
        raise _blocked("Web addresses that use a numeric IP address are not allowed.")
    if host in _BLOCKED_HOSTNAMES or host.endswith(_BLOCKED_SUFFIXES):
        raise _blocked("That web address points to a local or internal network name.")
    if len(labels) < 2:
        raise _blocked("That web address uses a single-label (intranet) host name.")


# --------------------------------------------------------------------------- #
# Path canonicalization
# --------------------------------------------------------------------------- #
#
# The URL that check_url returns is the ONLY form used afterwards: for the robots
# decision, the request line, the redirect chain and final_url. So the path is
# canonicalized here, once, into a form that the HTTP client will not rewrite:
#   1. percent-encoding normalized (RFC 3986 6.2.2): escapes of unreserved
#      characters are decoded (so "%2e" / "%2E" become "."), all other escapes get
#      upper-case hex, a stray "%" becomes "%25", and characters not allowed in a
#      path are UTF-8 percent-encoded. "%2F" stays encoded: it is never a separator.
#   2. runs of "/" are collapsed to one ("//private" -> "/private"), because many
#      servers collapse them and a robots rule for "/private" must cover them too.
#   3. dot segments removed per RFC 3986 5.2.4; an empty path becomes "/".

_UNRESERVED = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
_PATH_SAFE = _UNRESERVED | frozenset("!$&'()*+,;=:@/")
_QUERY_SAFE = _PATH_SAFE | frozenset("?")
_HEX = frozenset("0123456789abcdefABCDEF")


def _normalize_percent(value: str, safe: frozenset[str], *, decode_unreserved: bool) -> str:
    out: list[str] = []
    i = 0
    while i < len(value):
        ch = value[i]
        if ch == "%" and i + 2 < len(value) and value[i + 1] in _HEX and value[i + 2] in _HEX:
            decoded = chr(int(value[i + 1 : i + 3], 16))
            if decode_unreserved and decoded in _UNRESERVED:
                out.append(decoded)
            else:
                out.append("%" + value[i + 1 : i + 3].upper())
            i += 3
            continue
        if ch in safe:
            out.append(ch)
        else:
            out.extend(f"%{byte:02X}" for byte in ch.encode("utf-8"))
        i += 1
    return "".join(out)


def _remove_dot_segments(path: str) -> str:
    """RFC 3986 section 5.2.4, on an already percent-normalized path."""

    output: list[str] = []
    for segment in path.split("/")[1:]:
        if segment == "..":
            if output:
                output.pop()
        elif segment != ".":
            output.append(segment)
    trailing = path.endswith(("/.", "/.."))
    result = "/" + "/".join(output)
    if trailing and not result.endswith("/"):
        result += "/"
    return result


def canonical_path(path: str) -> str:
    """Canonical request path; idempotent. See the comment block above."""

    normalized = _normalize_percent(path or "/", _PATH_SAFE, decode_unreserved=True)
    normalized = re.sub(r"/{2,}", "/", normalized)
    if not normalized.startswith("/"):
        normalized = "/" + normalized
    return _remove_dot_segments(normalized)


def _canonical_query(query: str) -> str:
    # Existing escapes are kept as sent (only hex case is upper-cased); only
    # characters that are illegal in a query are encoded.
    return _normalize_percent(query, _QUERY_SAFE, decode_unreserved=False)


# --------------------------------------------------------------------------- #
# Tracking parameters
# --------------------------------------------------------------------------- #

_TRACKING_KEYS = frozenset(
    {
        "fbclid",
        "gclid",
        "dclid",
        "msclkid",
        "mc_cid",
        "mc_eid",
        "igshid",
        "traffic_source",
        "ref_src",
        "ref_url",
        "cmpid",
        "ito",
        "smid",
        "at_medium",
        "at_campaign",
        "ocid",
        "ncid",
        "sr_share",
        "taid",
    }
)
_TRACKING_PREFIXES = ("utm_", "at_custom")


def _is_tracking_key(raw_key: str) -> bool:
    key = unquote(raw_key.replace("+", " ")).strip().lower()
    return key in _TRACKING_KEYS or key.startswith(_TRACKING_PREFIXES)


def strip_tracking_params(query: str) -> str:
    """Drop known tracking parameters; keep every other parameter verbatim and in order."""

    if not query:
        return ""
    kept = [piece for piece in query.split("&") if not _is_tracking_key(piece.split("=", 1)[0])]
    if not any(kept):
        return ""
    return "&".join(kept)


# --------------------------------------------------------------------------- #
# Resolution
# --------------------------------------------------------------------------- #


def default_resolver(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    seen: dict[str, None] = {}
    for _family, _type, _proto, _canon, sockaddr in infos:
        seen.setdefault(str(sockaddr[0]), None)
    return list(seen)


# DNS lookups run in a small bounded pool so the caller can stop waiting when
# its time budget runs out. A lookup that is abandoned keeps its worker until it
# finishes on its own. At most _MAX_LOOKUPS lookups (running or abandoned) exist
# at once; when all slots are taken, new callers wait for a slot only for their
# remaining time and then get a "timeout" error. Nothing queues without bound.
_MAX_LOOKUPS = 8
DEFAULT_DNS_TIMEOUT = 5.0
_lookup_slots = threading.BoundedSemaphore(_MAX_LOOKUPS)
_lookup_pool = ThreadPoolExecutor(max_workers=_MAX_LOOKUPS, thread_name_prefix="lumen-dns")


def _timeout_error() -> FetchError:
    return FetchError("timeout", "The site took too long to respond.")


def _lookup(host: str, port: int, resolver: Resolver, timeout: float) -> list[str]:
    if timeout <= 0:
        raise _timeout_error()
    started = time.monotonic()
    if not _lookup_slots.acquire(timeout=timeout):
        raise _timeout_error()  # pool saturated by slow or abandoned lookups
    try:
        future = _lookup_pool.submit(resolver, host, port)
    except BaseException:
        _lookup_slots.release()
        raise
    future.add_done_callback(lambda _f: _lookup_slots.release())
    remaining = timeout - (time.monotonic() - started)
    try:
        return list(future.result(timeout=max(remaining, 0)))
    except FutureTimeout:
        future.cancel()  # no-op if already running; the slot frees when it ends
        raise _timeout_error() from None


def _resolve(host: str, port: int, resolver: Resolver, timeout: float) -> tuple[str, ...]:
    try:
        raw = _lookup(host, port, resolver, timeout)
    except (OSError, UnicodeError, ValueError):
        raise FetchError("dns_failure", "The site's address could not be found.") from None
    if not raw:
        raise FetchError("dns_failure", "The site's address could not be found.")

    vetted: list[str] = []
    for value in raw:
        try:
            ip = ipaddress.ip_address(str(value).split("%", 1)[0])
        except ValueError:
            raise FetchError("dns_failure", "The site's address could not be understood.") from None
        if not is_public_ip(ip):
            # Reject if ANY address is non-public: a mixed answer is a rebinding/SSRF signal.
            raise _blocked("That web address points to a private or reserved network address.")
        text = str(ip)
        if text not in vetted:
            vetted.append(text)
    return tuple(vetted)


# --------------------------------------------------------------------------- #
# Public entry point
# --------------------------------------------------------------------------- #


def check_url(url: str, *, resolver: Resolver | None = None, timeout: float | None = None) -> CheckedUrl:
    """Validate, canonicalize and resolve ``url``. Raises ``FetchError`` on refusal.

    ``timeout`` bounds the DNS lookup (default ``DEFAULT_DNS_TIMEOUT`` seconds);
    when it passes, ``FetchError("timeout")`` is raised without waiting further.
    """

    if not isinstance(url, str):
        raise _invalid("The web address must be text.")
    url = url.strip()
    if not url:
        raise _invalid("The web address is empty.")
    if len(url) > MAX_URL_LENGTH:
        raise _invalid("The web address is too long.")
    if _FORBIDDEN_URL_CHARS.search(url):
        raise _invalid("The web address contains spaces, control characters or backslashes.")

    try:
        parts = urlsplit(url)
    except ValueError:
        raise _invalid("The web address could not be read.") from None

    scheme = parts.scheme.lower()
    if not scheme:
        raise _invalid("The web address must start with http:// or https://.")
    if scheme not in ALLOWED_SCHEMES:
        raise _blocked("Only http:// and https:// web addresses can be fetched.")
    if not parts.netloc:
        raise _invalid("The web address has no host name.")
    if "@" in parts.netloc or parts.username is not None or parts.password is not None:
        raise _blocked("Web addresses that contain a user name or login details are not allowed.")

    netloc = parts.netloc
    if netloc.startswith("["):
        raise _blocked("Web addresses that use a numeric IP address are not allowed.")
    host_part, sep, port_part = netloc.rpartition(":") if ":" in netloc else (netloc, "", "")
    if sep and not port_part:
        raise _invalid("The web address has an empty port.")
    if port_part and not port_part.isdigit():
        raise _invalid("The web address has an invalid port.")
    port = int(port_part) if port_part else DEFAULT_PORTS[scheme]
    if port not in ALLOWED_PORTS:
        raise _blocked("Only the standard web ports (80 and 443) are allowed.")

    raw_host = host_part
    try:
        ipaddress.ip_address(raw_host)
    except ValueError:
        pass
    else:
        raise _blocked("Web addresses that use a numeric IP address are not allowed.")

    host = _encode_host(raw_host)
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise _blocked("Web addresses that use a numeric IP address are not allowed.")
    _check_hostname_policy(host)

    netloc_out = host if port == DEFAULT_PORTS[scheme] else f"{host}:{port}"
    path = canonical_path(parts.path)
    query = strip_tracking_params(_canonical_query(parts.query))
    normalized = urlunsplit((scheme, netloc_out, path, query, ""))
    if httpx.URL(normalized).raw_path != (path + (f"?{query}" if query else "")).encode("ascii"):
        # The HTTP client would send something other than what was checked: refuse.
        raise _invalid("The web address could not be read.")

    budget = DEFAULT_DNS_TIMEOUT if timeout is None else timeout
    addresses = _resolve(host, port, resolver or default_resolver, budget)
    return CheckedUrl(url=normalized, host=host, port=port, addresses=addresses)
