"""SSRF guardrail for user-supplied URLs.

A custom provider base URL or a remote MCP server URL is typed in by a user,
so the backend must never follow it into the private network: no loopback,
no RFC1918, no link-local (including the cloud metadata address), no
multicast, no unspecified addresses. Hosted mode blocks all of those;
local mode (the operator runs the server themselves, loopback-only by
default) allows private targets as an explicit admin override. DNS is
resolved here, before any HTTP client touches the URL, and every resolved
address is checked.
"""

import ipaddress
import socket
from urllib.parse import urlparse

from app.core.config import settings


class SSRFBlockedError(ValueError):
    """Raised when a user-supplied URL points at a non-public target."""


def _is_blocked_ip(value: str) -> bool:
    """True for addresses that can reach this machine or its network.

    Blocked: loopback, RFC1918, link-local (including the 169.254 cloud
    metadata address), unique-local IPv6, multicast, unspecified.
    Deliberately NOT blocked: CGNAT (100.64/10) and the benchmarking
    range (198.18/15). Real providers never serve from those, but egress
    proxies and sandboxed DNS resolvers answer with them for every public
    host: blocking them would reject every legitimate provider behind
    such a proxy. Neither range can address an internal service, so
    allowing them does not open an SSRF hole.
    """
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return False
    return any(ip in net for net in _BLOCKED_NETWORKS)


_BLOCKED_NETWORKS = [
    ipaddress.ip_network("0.0.0.0/8"),  # "this network" / unspecified
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("127.0.0.0/8"),  # loopback
    ipaddress.ip_network("169.254.0.0/16"),  # link-local, incl. cloud metadata
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("224.0.0.0/4"),  # multicast
    ipaddress.ip_network("::/128"),  # unspecified
    ipaddress.ip_network("::1/128"),  # loopback
    ipaddress.ip_network("fe80::/10"),  # link-local
    ipaddress.ip_network("fc00::/7"),  # unique-local
    ipaddress.ip_network("ff00::/8"),  # multicast
]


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


def check_url_allowed(url: str, allow_private: bool | None = None) -> str:
    """Validate a user-supplied URL for outbound use.

    Returns the normalized URL when it is safe. Raises SSRFBlockedError
    for a bad scheme, a missing host, an unresolvable host, or any
    resolved address that is not public (unless ``allow_private``).
    ``allow_private`` defaults to local mode, where the operator runs
    the server themselves.
    """
    if allow_private is None:
        allow_private = settings.is_local_mode
    parsed = urlparse((url or "").strip())
    if parsed.scheme not in ("http", "https"):
        raise SSRFBlockedError("URL must start with http:// or https://")
    hostname = (parsed.hostname or "").strip().lower()
    if not hostname:
        raise SSRFBlockedError("URL must include a host")
    if hostname == "localhost":
        if allow_private:
            return (url or "").strip()
        raise SSRFBlockedError(
            "localhost targets are blocked in hosted mode. Run in local "
            "mode to point at a server on this machine."
        )
    try:
        literal = ipaddress.ip_address(hostname)
    except ValueError:
        literal = None
    if literal is not None:
        if _is_blocked_ip(hostname) and not allow_private:
            raise SSRFBlockedError(
                f"Refusing non-public target {hostname}: private, loopback "
                "and link-local addresses are blocked in hosted mode."
            )
        return (url or "").strip()
    addresses = _resolve_host(hostname)
    if not addresses:
        raise SSRFBlockedError(f"Could not resolve host {hostname}")
    if not allow_private:
        bad = [a for a in addresses if _is_blocked_ip(a)]
        if bad:
            raise SSRFBlockedError(
                f"Refusing non-public target {hostname}: it resolves to "
                f"{', '.join(bad)}, which is not a public address."
            )
    return (url or "").strip()
