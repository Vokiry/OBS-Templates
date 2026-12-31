"""Shared SSRF, public-IP, and URL validation helpers."""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from urllib.parse import urlparse


def _unwrap_ip(raw: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    clean = str(raw or "").strip().strip("[]").rstrip(".").lower()
    if not clean:
        return None
    try:
        addr = ipaddress.ip_address(clean)
    except ValueError:
        return None
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        return addr.ipv4_mapped
    return addr


def is_public_ip(ip_str: str) -> bool:
    """Return True strictly for globally routable public IP addresses."""
    addr = _unwrap_ip(ip_str)
    if addr is None:
        return False
    return bool(addr.is_global)


def is_non_public_host_literal(host: str) -> bool:
    """Return True if *host* is localhost or a non-public IP literal (incl. short/octal IPv4)."""
    clean = str(host or "").strip().strip("[]").rstrip(".").lower()
    if not clean:
        return True
    if clean in ("localhost", "localhost.localdomain") or clean.endswith(".localhost"):
        return True
    addr = _unwrap_ip(clean)
    if addr is not None:
        return not addr.is_global
    # Catch non-canonical IPv4 forms like "127.1", "0177.0.0.1", "2130706433"
    try:
        packed = socket.inet_aton(clean)
        canonical = socket.inet_ntoa(packed)
        return not is_public_ip(canonical)
    except OSError:
        return False


async def resolve_public_addrs(
    host: str,
    port: int,
    *,
    force_ipv4: bool = False,
) -> list[tuple[int, str]]:
    """Resolve *host* and verify every resolved IP is globally routable.

    Returns list of ``(family, ip_string)`` tuples safe to connect to directly.
    """
    clean = str(host or "").strip().strip("[]").rstrip(".")
    if not clean:
        raise ValueError("empty target host")
    if clean.lower() in ("localhost", "localhost.localdomain") or clean.lower().endswith(".localhost"):
        raise ValueError(f"blocked non-public host: {clean}")

    # Direct IP literal (including canonical check for short/octal IPv4)
    direct_addr = _unwrap_ip(clean)
    if direct_addr is not None:
        if not direct_addr.is_global:
            raise ValueError(f"blocked non-public IP: {direct_addr}")
        family = socket.AF_INET if direct_addr.version == 4 else socket.AF_INET6
        return [(family, str(direct_addr))]

    try:
        packed = socket.inet_aton(clean)
        canonical = socket.inet_ntoa(packed)
        if not is_public_ip(canonical):
            raise ValueError(f"blocked non-public IPv4 literal: {canonical}")
        return [(socket.AF_INET, canonical)]
    except OSError:
        pass

    loop = asyncio.get_running_loop()
    family = socket.AF_INET if force_ipv4 else 0
    infos = await loop.getaddrinfo(clean, port, family=family, type=socket.SOCK_STREAM)
    if not infos:
        raise ValueError(f"could not resolve host: {clean}")

    results: list[tuple[int, str]] = []
    seen: set[str] = set()
    for info in infos:
        fam, _stype, _proto, _canon, sockaddr = info
        ip_str = str(sockaddr[0])
        if not is_public_ip(ip_str):
            raise ValueError(f"host {clean} resolved to non-public address {ip_str}")
        if ip_str not in seen:
            seen.add(ip_str)
            results.append((fam, ip_str))
    return results


def is_safe_http_url(url: str) -> bool:
    """Return True if *url* is a well-formed http/https URL without credentials or control chars."""
    clean = str(url or "").strip()
    if not clean:
        return False
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in clean):
        return False
    try:
        parsed = urlparse(clean)
        _ = parsed.port
    except ValueError:
        return False
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    return True


def is_valid_public_https_url(url: str, *, allow_empty: bool = True) -> bool:
    """Return True if *url* is an https URL pointing to a public host (no userinfo/private IPs)."""
    clean = str(url or "").strip()
    if not clean:
        return allow_empty
    if not is_safe_http_url(clean):
        return False
    parsed = urlparse(clean)
    if parsed.scheme.lower() != "https":
        return False
    host = parsed.hostname or ""
    if is_non_public_host_literal(host):
        return False
    return True


def is_safe_tts_http_url(url: str, *, blocked_loopback_port: int | None = None) -> bool:
    """Return True if *url* is empty or a safe http/https TTS endpoint URL.

    Loopback (e.g. 127.0.0.1:8880 for Kokoro-FastAPI) is intentionally allowed, while
    credentials, control chars, unspecified/link-local/metadata IPs, and optionally the
    bridge's own loopback port are blocked.
    """
    clean = str(url or "").strip()
    if not clean:
        return True
    if not is_safe_http_url(clean):
        return False
    parsed = urlparse(clean)
    host = (parsed.hostname or "").strip("[]").rstrip(".").lower()
    if not host:
        return False

    # Reject metadata / unspecified / link-local literals
    addr = _unwrap_ip(host)
    if addr is None:
        try:
            addr = _unwrap_ip(socket.inet_ntoa(socket.inet_aton(host)))
        except OSError:
            addr = None

    if addr is not None:
        if addr.is_unspecified or addr.is_link_local or addr.is_multicast:
            return False
        if blocked_loopback_port is not None and addr.is_loopback:
            eff_port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
            if eff_port == blocked_loopback_port:
                return False
    elif blocked_loopback_port is not None and host in ("localhost", "localhost.localdomain"):
        eff_port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
        if eff_port == blocked_loopback_port:
            return False
    return True


def is_valid_ws_url(url: str, *, allow_empty: bool = True) -> bool:
    """Return True if *url* is empty or a valid ws/wss URL without credentials/control chars."""
    clean = str(url or "").strip()
    if not clean:
        return allow_empty
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in clean):
        return False
    try:
        parsed = urlparse(clean)
        _ = parsed.port
    except ValueError:
        return False
    if parsed.scheme.lower() not in ("ws", "wss") or not parsed.hostname:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    return True


def url_origin_key(url: str) -> tuple[str, str, int] | None:
    """Return normalized ``(scheme, hostname, effective_port)`` for origin comparison."""
    clean = str(url or "").strip()
    if not clean:
        return None
    try:
        parsed = urlparse(clean)
        if not parsed.scheme or not parsed.hostname:
            return None
        scheme = parsed.scheme.lower()
        port = parsed.port or (443 if scheme in ("https", "wss") else 80)
        return (scheme, parsed.hostname.strip("[]").rstrip(".").lower(), port)
    except ValueError:
        return None
