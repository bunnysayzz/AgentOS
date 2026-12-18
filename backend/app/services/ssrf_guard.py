"""SSRF guardrail for user-supplied URLs.

A custom provider base URL, a remote MCP server URL, a webhook
subscription or a tool endpoint is typed in by a user, so the
backend must never follow it into the private network: no loopback,
no RFC1918, no link-local (including the cloud metadata address),
no multicast, no unspecified or reserved addresses, and no IPv6
forms that smuggle an IPv4 address inside (mapped, NAT64, 6to4,
Teredo). Hosted mode blocks all of those; local mode (the operator
runs the server themselves, loopback-only by default) allows
private targets as an explicit admin override.

Two checks, not one: ``check_url_allowed`` at registration time and
``pinned_target`` at send time. The send-time helper resolves the
host once, checks every answer, and rewrites the URL to the exact
IP it checked, carrying the original hostname in the Host header
and TLS SNI. The HTTP client therefore never resolves the name a
second time, which is what DNS rebinding needs to slip a private
address past a registration-only check. Redirects are never
followed silently by callers: a 3xx is data, and any manual hop
re-runs this guard.
"""

import ipaddress
import re
import socket
from dataclasses import dataclass, field
from urllib.parse import urlparse, urlunparse

from app.core.config import settings


class SSRFBlockedError(ValueError):
    """Raised when a user-supplied URL points at a non-public target."""


_BLOCKED_NETWORKS = [
    ipaddress.ip_network("0.0.0.0/8"),  # "this network" / unspecified
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("127.0.0.0/8"),  # loopback
    ipaddress.ip_network("169.254.0.0/16"),  # link-local, incl. cloud metadata
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.0.0.0/24"),  # IETF special registry
    ipaddress.ip_network("192.0.2.0/24"),  # TEST-NET-1 documentation
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("198.51.100.0/24"),  # TEST-NET-2 documentation
    ipaddress.ip_network("203.0.113.0/24"),  # TEST-NET-3 documentation
    ipaddress.ip_network("224.0.0.0/4"),  # multicast
    ipaddress.ip_network("240.0.0.0/4"),  # reserved, incl. broadcast
    ipaddress.ip_network("::/128"),  # unspecified
    ipaddress.ip_network("::1/128"),  # loopback
    ipaddress.ip_network("64:ff9b::/96"),  # NAT64, embeds an IPv4 address
    ipaddress.ip_network("100::/64"),  # discard-only
    ipaddress.ip_network("2001::/32"),  # Teredo, embeds an IPv4 address
    ipaddress.ip_network("2001:db8::/32"),  # documentation
    ipaddress.ip_network("2002::/16"),  # 6to4, embeds an IPv4 address
    ipaddress.ip_network("fe80::/10"),  # link-local
    ipaddress.ip_network("fc00::/7"),  # unique-local
    ipaddress.ip_network("ff00::/8"),  # multicast
]

# Names that only ever mean "inside", whatever DNS says.
_BLOCKED_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa")
_BLOCKED_HOSTNAMES = {"localhost", "metadata.google.internal", "metadata.google"}

# Numeric host forms some resolvers accept but urlparse does not
# normalize: a bare integer (2130706433), hex (0x7f.1), octal parts
# (0177.0.0.1). A real hostname never looks like this.
_NUMERIC_HOST = re.compile(r"^[0-9a-fx.]+$", re.IGNORECASE)


def _embedded_ipv4(ip) -> ipaddress.IPv4Address | None:
    """The IPv4 address inside an IPv4-mapped IPv6 address, if any."""
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return None


def _is_blocked_ip(value: str) -> bool:
    """True for addresses that can reach this machine or its network.

    Blocked: loopback, RFC1918, link-local (including the 169.254
    cloud metadata address), unique-local IPv6, multicast,
    unspecified, reserved and documentation ranges, and IPv6 forms
    embedding an IPv4 address. Deliberately NOT blocked: CGNAT
    (100.64/10) and the benchmarking range (198.18/15). Real
    providers never serve from those, but egress proxies and
    sandboxed DNS resolvers answer with them for every public host:
    blocking them would reject every legitimate provider behind
    such a proxy. Neither range can address an internal service, so
    allowing them does not open an SSRF hole.
    """
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return True  # unparseable resolved address: fail closed
    embedded = _embedded_ipv4(ip)
    if embedded is not None:
        ip = embedded
    return any(
        ip.version == net.version and ip in net for net in _BLOCKED_NETWORKS
    )


def _resolve_host(hostname: str) -> list[str]:
    """All addresses a hostname resolves to (empty when unresolvable)."""
    try:
        infos = socket.getaddrinfo(hostname, None)
    except (socket.gaierror, UnicodeError):
        return []
    addresses = []
    for info in infos:
        sockaddr = info[4]
        if sockaddr and sockaddr[0] not in addresses:
            addresses.append(sockaddr[0])
    return addresses


def _parse_and_check_host(url: str, allow_private: bool):
    """Shared first half: scheme, credentials, host shape.

    Returns (parsed, hostname, literal_ip_or_None). Raises
    SSRFBlockedError for anything that is not a public http(s) URL
    shape. DNS is the caller's half.
    """
    parsed = urlparse((url or "").strip())
    if parsed.scheme not in ("http", "https"):
        raise SSRFBlockedError("URL must start with http:// or https://")
    if parsed.username or parsed.password:
        raise SSRFBlockedError(
            "URLs with embedded credentials are blocked. Send the "
            "credential as a header instead."
        )
    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        raise SSRFBlockedError("URL must include a host")
    if allow_private:
        try:
            return parsed, hostname, ipaddress.ip_address(hostname)
        except ValueError:
            return parsed, hostname, None
    if hostname in _BLOCKED_HOSTNAMES or hostname.endswith(_BLOCKED_HOST_SUFFIXES):
        raise SSRFBlockedError(
            f"Refusing internal target {hostname}: localhost and "
            "internal names are blocked in hosted mode. Run in local "
            "mode to point at a server on this machine."
        )
    if "." not in hostname and ":" not in hostname:
        raise SSRFBlockedError(
            f"Refusing internal target {hostname}: single-label names "
            "only resolve inside a private network."
        )
    try:
        literal = ipaddress.ip_address(hostname)
    except ValueError:
        literal = None
    if literal is None and _NUMERIC_HOST.match(hostname):
        # 2130706433, 0x7f.1, 0177.0.0.1 and friends: not a hostname,
        # an obfuscated address. Refuse instead of guessing.
        raise SSRFBlockedError(
            f"Refusing obfuscated address {hostname}: write the host "
            "as a normal hostname or a plain IP address."
        )
    if literal is not None and _is_blocked_ip(hostname):
        raise SSRFBlockedError(
            f"Refusing non-public target {hostname}: private, loopback "
            "and link-local addresses are blocked in hosted mode."
        )
    return parsed, hostname, literal


def check_url_allowed(url: str, allow_private: bool | None = None) -> str:
    """Validate a user-supplied URL for outbound use.

    Returns the normalized URL when it is safe. Raises
    SSRFBlockedError for a bad scheme, embedded credentials, a
    missing or internal host, an unresolvable host, or any resolved
    address that is not public (unless ``allow_private``).
    ``allow_private`` defaults to local mode, where the operator
    runs the server themselves. Registration-time check: send-time
    code should use :func:`pinned_target` so the checked address is
    the connected address.
    """
    if allow_private is None:
        allow_private = settings.is_local_mode
    _parsed, hostname, literal = _parse_and_check_host(url, allow_private)
    if allow_private or literal is not None:
        return (url or "").strip()
    addresses = _resolve_host(hostname)
    if not addresses:
        raise SSRFBlockedError(f"Could not resolve host {hostname}")
    bad = [a for a in addresses if _is_blocked_ip(a)]
    if bad:
        raise SSRFBlockedError(
            f"Refusing non-public target {hostname}: it resolves to "
            f"{', '.join(bad)}, which is not a public address."
        )
    return (url or "").strip()


@dataclass(frozen=True)
class PinnedTarget:
    """A send-time URL pinned to the exact IP the guard checked.

    ``url`` connects to the checked address. ``headers`` carries the
    original Host, ``extensions`` carries the TLS SNI hostname, so
    virtual hosting and certificate validation still see the name
    the user typed. For IP literals and local mode there is nothing
    to pin: url is the original and headers/extensions are empty.
    """

    url: str
    headers: dict = field(default_factory=dict)
    extensions: dict = field(default_factory=dict)


def pinned_target(url: str, allow_private: bool | None = None) -> PinnedTarget:
    """Resolve once, check every answer, pin the connection to it.

    This is the send-time half of the guard. Without it the HTTP
    client resolves the hostname again at connect time and a DNS
    rebinding answer can swap a public address for a private one
    between the check and the connection.
    """
    if allow_private is None:
        allow_private = settings.is_local_mode
    clean = (url or "").strip()
    parsed, hostname, literal = _parse_and_check_host(clean, allow_private)
    if allow_private or literal is not None:
        return PinnedTarget(url=clean)
    addresses = _resolve_host(hostname)
    if not addresses:
        raise SSRFBlockedError(f"Could not resolve host {hostname}")
    bad = [a for a in addresses if _is_blocked_ip(a)]
    if bad:
        raise SSRFBlockedError(
            f"Refusing non-public target {hostname}: it resolves to "
            f"{', '.join(bad)}, which is not a public address."
        )
    pinned_ip = addresses[0]
    host_for_url = f"[{pinned_ip}]" if ":" in pinned_ip else pinned_ip
    netloc = host_for_url + (f":{parsed.port}" if parsed.port else "")
    pinned_url = urlunparse(parsed._replace(netloc=netloc))
    host_header = hostname + (f":{parsed.port}" if parsed.port else "")
    extensions = {"sni_hostname": hostname} if parsed.scheme == "https" else {}
    return PinnedTarget(
        url=pinned_url,
        headers={"Host": host_header},
        extensions=extensions,
    )


def pin_if_custom(url: str, default_url: str | None) -> PinnedTarget:
    """Pin a send-time URL unless it is the provider's built-in endpoint.

    Built-in provider hosts are operator-trusted constants. Any other
    base_url was typed by an admin, so resolve once, validate every
    answer and connect to the checked IP with Host/SNI preserved.
    Redirects stay unfollowed by callers (httpx default), so a 3xx
    cannot bounce the request to a private hop.
    """
    def norm(value: str | None) -> str:
        return (value or "").strip().rstrip("/").lower()

    if default_url and norm(url).startswith(norm(default_url)):
        return PinnedTarget(url=url)
    return pinned_target(url)
