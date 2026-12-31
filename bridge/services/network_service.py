"""YouTube DPI circumvention, local proxy discovery, diagnostics, and stream relay service.

Inherited from twitch-musicbot (pure-userspace TLS ClientHello SNI splitting,
local proxy auto-detection, 3-tier YouTube diagnostic probe) and gnupret
(muxed MP4 videoplayback extraction via yt-dlp and Linux DPI tool detection).

All operations run 100% in userspace with zero root privileges and zero
system-wide firewall or routing changes.
"""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import json
import logging
import re
import shutil
import socket
import ssl
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import aiohttp

from core.net_guard import is_non_public_host_literal, resolve_public_addrs

log = logging.getLogger("bridge.services.network")

YOUTUBE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")

# Domains routed through TLS-split / local proxy (Twitch, VK, local services stay direct)
SPLIT_DOMAIN_SUFFIXES: tuple[str, ...] = (
    "youtube.com",
    "youtu.be",
    "googlevideo.com",
    "ytimg.com",
    "youtube-nocookie.com",
    "ggpht.com",
    "soundcloud.com",
    "sndcdn.com",
    "7tv.io",
    "cdn.7tv.app",
)

# Common local proxy ports used by popular circumvention tools
KNOWN_LOCAL_PROXIES: tuple[tuple[int, str, str], ...] = (
    (10808, "socks5h", "v2rayN / Hiddify / Sing-box (SOCKS5)"),
    (10809, "http", "v2rayN / Hiddify (HTTP)"),
    (2080, "socks5h", "Nekoray / Nekobox (SOCKS5)"),
    (2081, "http", "Nekoray / Nekobox (HTTP)"),
    (12334, "http", "Hiddify Mixed"),
    (7890, "http", "Clash / Mihomo"),
    (1080, "socks5h", "ByeDPI / Local SOCKS5"),
)

# Linux userspace/system DPI bypass process names (read-only detection via /proc)
DPI_BYPASS_PROCESS_NAMES: frozenset[str] = frozenset(
    {
        "nfqws",
        "tpws",
        "ciadpi",
        "byedpi",
        "zapret",
        "gnupret",
        "sing-box",
        "xray",
    }
)

# Muxed MP4 format selector (inherited from gnupret/src/youtube_extract.py)
# Plays natively in HTML5 <video> with zero ffmpeg muxing overhead.
YTDLP_MUXED_FORMAT = (
    "18/best[ext=mp4][height<=720][vcodec!=none][acodec!=none]"
    "/best[ext=mp4][vcodec!=none][acodec!=none]"
    "/best[vcodec!=none][acodec!=none]"
)

YOUTUBE_PROBE_URL = "https://www.youtube.com/generate_204"
VALID_TRANSPORTS = ("auto", "direct", "tls_split", "local_proxy")
VALID_PLAYBACK_MODES = ("auto", "relay", "iframe")
STREAM_CACHE_TTL_SEC = 20 * 60
STREAM_CACHE_MAX_ENTRIES = 32


def requires_split_proxy(host: str) -> bool:
    """Return True if *host* belongs to a domain that should use TLS-split or proxy."""
    clean = host.strip().lower().rstrip(".")
    if not clean or clean in ("localhost", "127.0.0.1", "::1"):
        return False
    for suffix in SPLIT_DOMAIN_SUFFIXES:
        if clean == suffix or clean.endswith("." + suffix):
            return True
    return False


def compute_tls_split_offset(data: bytes) -> int | None:
    """Parse a TLS ClientHello record and return an optimal byte split offset inside SNI.

    Port of twitch-musicbot/src/network/tls_split.rs:
    - Returns None if *data* does not begin with a TLS Handshake record (0x16 0x03 ...).
    - Walks ClientHello extensions to locate SNI (extension 0x0000) and splits
      in the middle of the hostname so passive DPI cannot match the SNI string in one segment.
    - Falls back to byte offset 2 if it is a TLS Handshake record without a parseable SNI.
    """
    if len(data) < 6:
        return None
    # TLS Record Layer: ContentType=Handshake (0x16), LegacyVersion=0x03xx
    if data[0] != 0x16 or data[1] != 0x03:
        return None
    # HandshakeType=ClientHello (0x01)
    if data[5] != 0x01:
        return 2

    # Minimum offset to ClientHello body:
    # 5 (record hdr) + 4 (handshake hdr) + 2 (version) + 32 (random) = 43
    pos = 43
    try:
        if pos >= len(data):
            return 2
        session_id_len = data[pos]
        pos += 1 + session_id_len

        if pos + 2 > len(data):
            return 2
        cipher_suites_len = int.from_bytes(data[pos : pos + 2], "big")
        pos += 2 + cipher_suites_len

        if pos >= len(data):
            return 2
        comp_methods_len = data[pos]
        pos += 1 + comp_methods_len

        if pos + 2 > len(data):
            return 2
        ext_total_len = int.from_bytes(data[pos : pos + 2], "big")
        pos += 2
        ext_end = min(len(data), pos + ext_total_len)

        while pos + 4 <= ext_end:
            ext_type = int.from_bytes(data[pos : pos + 2], "big")
            ext_len = int.from_bytes(data[pos + 2 : pos + 4], "big")
            ext_data_start = pos + 4
            ext_data_end = ext_data_start + ext_len
            if ext_data_end > len(data):
                break
            if ext_type == 0x0000 and ext_len >= 5:
                # server_name extension: list_len (2), name_type (1, 0=host_name), name_len (2), host_name
                name_type = data[ext_data_start + 2]
                name_len = int.from_bytes(data[ext_data_start + 3 : ext_data_start + 5], "big")
                sni_start = ext_data_start + 5
                if name_type == 0x00 and name_len >= 2 and sni_start + name_len <= len(data):
                    return sni_start + (name_len // 2)
            pos = ext_data_end
    except IndexError:
        return 2
    return 2


def is_valid_proxy_url(url: str) -> bool:
    """Validate optional proxy URL syntax (empty string is valid and means unset)."""
    clean = url.strip()
    if not clean:
        return True
    try:
        parsed = urlparse(clean)
    except ValueError:
        return False
    if parsed.scheme.lower() not in ("http", "https", "socks5", "socks5h"):
        return False
    if not parsed.hostname:
        return False
    try:
        port = parsed.port
    except ValueError:
        return False
    return port is not None and 1 <= port <= 65535


def _is_loopback_or_private_host(host: str) -> bool:
    """Return True if *host* is localhost or a non-public IP literal (incl. short/octal/CGNAT)."""
    return is_non_public_host_literal(host)


def _set_tcp_nodelay(writer: asyncio.StreamWriter) -> None:
    sock = writer.get_extra_info("socket")
    if sock is not None:
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass


async def _dial_via_upstream_proxy(
    proxy_url: str,
    target_host: str,
    target_port: int,
    timeout: float = 10.0,
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """Open a TCP tunnel to *target_host*:*target_port* through an HTTP(S) or SOCKS5 proxy."""
    parsed = urlparse(proxy_url)
    scheme = (parsed.scheme or "").lower()
    proxy_host = parsed.hostname or "127.0.0.1"
    proxy_port = parsed.port or (1080 if scheme.startswith("socks") else (443 if scheme == "https" else 8080))
    username = unquote(parsed.username) if parsed.username is not None else None
    password = unquote(parsed.password) if parsed.password is not None else ""

    ssl_ctx = ssl.create_default_context() if scheme == "https" else None
    reader, writer = await asyncio.wait_for(
        asyncio.open_connection(proxy_host, proxy_port, ssl=ssl_ctx),
        timeout=timeout,
    )
    try:
        _set_tcp_nodelay(writer)
        if scheme in ("socks5", "socks5h"):
            if username is not None:
                writer.write(b"\x05\x02\x00\x02")
            else:
                writer.write(b"\x05\x01\x00")
            await writer.drain()
            resp = await asyncio.wait_for(reader.readexactly(2), timeout=timeout)
            if resp[0] != 0x05 or resp[1] not in (0x00, 0x02):
                raise ConnectionError(f"SOCKS5 proxy rejected auth: {resp!r}")
            if resp[1] == 0x02:
                if username is None:
                    raise ConnectionError("SOCKS5 proxy requires credentials")
                u_bytes = username.encode("utf-8")
                p_bytes = password.encode("utf-8")
                if len(u_bytes) > 255 or len(p_bytes) > 255:
                    raise ValueError("SOCKS5 credentials exceed 255 bytes")
                writer.write(b"\x01" + bytes([len(u_bytes)]) + u_bytes + bytes([len(p_bytes)]) + p_bytes)
                await writer.drain()
                auth_resp = await asyncio.wait_for(reader.readexactly(2), timeout=timeout)
                if auth_resp[1] != 0x00:
                    raise ConnectionError("SOCKS5 username/password authentication failed")

            host_bytes = target_host.encode("idna")
            if len(host_bytes) > 255:
                raise ValueError("target hostname exceeds 255 bytes")
            req = (
                b"\x05\x01\x00\x03"
                + bytes([len(host_bytes)])
                + host_bytes
                + int(target_port).to_bytes(2, "big")
            )
            writer.write(req)
            await writer.drain()

            hdr = await asyncio.wait_for(reader.readexactly(4), timeout=timeout)
            if hdr[0] != 0x05 or hdr[1] != 0x00:
                raise ConnectionError(f"SOCKS5 CONNECT failed with code {hdr[1]}")
            atyp = hdr[3]
            if atyp == 0x01:
                await asyncio.wait_for(reader.readexactly(4 + 2), timeout=timeout)
            elif atyp == 0x03:
                dlen = (await asyncio.wait_for(reader.readexactly(1), timeout=timeout))[0]
                await asyncio.wait_for(reader.readexactly(dlen + 2), timeout=timeout)
            elif atyp == 0x04:
                await asyncio.wait_for(reader.readexactly(16 + 2), timeout=timeout)
            else:
                raise ConnectionError(f"SOCKS5 unknown ATYP {atyp}")
            return reader, writer

        if scheme in ("http", "https"):
            host_fmt = f"[{target_host}]" if ":" in target_host else target_host
            auth_line = ""
            if username is not None:
                token = base64.b64encode(f"{username}:{password}".encode()).decode("ascii")
                auth_line = f"Proxy-Authorization: Basic {token}\r\n"
            connect_req = (
                f"CONNECT {host_fmt}:{target_port} HTTP/1.1\r\n"
                f"Host: {host_fmt}:{target_port}\r\n"
                f"{auth_line}"
                f"Proxy-Connection: keep-alive\r\n\r\n"
            ).encode("ascii")
            writer.write(connect_req)
            await writer.drain()
            status_line = await asyncio.wait_for(reader.readline(), timeout=timeout)
            if not status_line:
                raise ConnectionError("upstream HTTP proxy closed connection")
            parts = status_line.decode("latin-1", errors="replace").split()
            if len(parts) < 2 or not parts[1].startswith("2"):
                raise ConnectionError(f"upstream HTTP CONNECT failed: {status_line!r}")
            # Drain remaining response headers (bounded to prevent DoS)
            for _ in range(64):
                line = await asyncio.wait_for(reader.readline(), timeout=timeout)
                if not line or line in (b"\r\n", b"\n"):
                    break
            else:
                raise ConnectionError("upstream HTTP proxy returned too many headers")
            return reader, writer

        raise ValueError(f"unsupported upstream proxy scheme: {scheme}")
    except Exception:
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
        raise


class TlsSplitProxy:
    """Lightweight pure-Python local proxy supporting both HTTP CONNECT and SOCKS5.

    Features:
    - Speaks HTTP CONNECT and SOCKS5 on the same 127.0.0.1 ephemeral port.
    - Splits outbound TLS ClientHello packets across two TCP segments (with TCP_NODELAY
      + 2ms pause) for target domains matching SPLIT_DOMAIN_SUFFIXES.
    - Can optionally chain matching domains to an upstream HTTP/SOCKS5 proxy, allowing
      aiohttp and yt-dlp to speak plain HTTP CONNECT even when the user's proxy is SOCKS5.
    """

    def __init__(
        self,
        *,
        split_enabled: bool = True,
        upstream_proxy_url: str = "",
        force_ipv4: bool = True,
        split_all: bool = False,
        allow_loopback: bool = False,
        connect_timeout: float = 10.0,
    ) -> None:
        self.split_enabled = split_enabled
        self.upstream_proxy_url = upstream_proxy_url.strip()
        self.force_ipv4 = force_ipv4
        self.split_all = split_all
        self.allow_loopback = allow_loopback
        self.connect_timeout = connect_timeout
        self._server: asyncio.AbstractServer | None = None
        self._port: int = 0
        self._active_tasks: set[asyncio.Task] = set()
        self._conn_sem: asyncio.Semaphore | None = None

    @property
    def running(self) -> bool:
        return self._server is not None and self._port > 0

    @property
    def port(self) -> int:
        return self._port

    @property
    def http_proxy_url(self) -> str:
        return f"http://127.0.0.1:{self._port}" if self.running else ""

    @property
    def socks5_proxy_url(self) -> str:
        return f"socks5h://127.0.0.1:{self._port}" if self.running else ""

    async def start(self) -> int:
        if self._server is not None:
            return self._port
        self._server = await asyncio.start_server(self._on_client, "127.0.0.1", 0)
        sockets = self._server.sockets
        self._port = int(sockets[0].getsockname()[1]) if sockets else 0
        log.info(
            "userspace proxy listening on 127.0.0.1:%d (split=%s, upstream=%s, ipv4=%s)",
            self._port,
            self.split_enabled,
            bool(self.upstream_proxy_url),
            self.force_ipv4,
        )
        return self._port

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            try:
                await asyncio.wait_for(self._server.wait_closed(), timeout=1.5)
            except Exception:
                pass
            self._server = None
            self._port = 0
        for task in list(self._active_tasks):
            task.cancel()
        if self._active_tasks:
            await asyncio.gather(*self._active_tasks, return_exceptions=True)
            self._active_tasks.clear()

    def _on_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self._conn_sem is None:
            self._conn_sem = asyncio.Semaphore(128)
        task = asyncio.create_task(self._handle_client_bounded(reader, writer))
        self._active_tasks.add(task)
        task.add_done_callback(self._active_tasks.discard)

    async def _handle_client_bounded(
        self, client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter
    ) -> None:
        assert self._conn_sem is not None
        if self._conn_sem.locked():
            await self._send_error(client_writer, "http", forbidden=False)
            client_writer.close()
            try:
                await client_writer.wait_closed()
            except Exception:
                pass
            return
        async with self._conn_sem:
            await self._handle_client(client_reader, client_writer)

    async def _handle_client(
        self, client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter
    ) -> None:
        up_writer: asyncio.StreamWriter | None = None
        try:
            _set_tcp_nodelay(client_writer)
            first_byte = await asyncio.wait_for(client_reader.readexactly(1), timeout=5.0)
            if first_byte == b"\x05":
                target = await self._negotiate_socks5(client_reader, client_writer)
                proto = "socks5"
            else:
                target = await self._negotiate_http_connect(first_byte, client_reader, client_writer)
                proto = "http"

            if target is None:
                return
            host, port = target
            if not self.allow_loopback and _is_loopback_or_private_host(host):
                await self._send_error(client_writer, proto, forbidden=True)
                return

            should_route = self.split_all or requires_split_proxy(host)
            try:
                if self.upstream_proxy_url and should_route:
                    up_reader, up_writer = await _dial_via_upstream_proxy(
                        self.upstream_proxy_url, host, port, timeout=self.connect_timeout
                    )
                    do_split = False
                else:
                    if not self.allow_loopback:
                        try:
                            addrs = await asyncio.wait_for(
                                resolve_public_addrs(host, port, force_ipv4=self.force_ipv4),
                                timeout=self.connect_timeout,
                            )
                        except ValueError:
                            await self._send_error(client_writer, proto, forbidden=True)
                            return
                        dial_family, dial_host = addrs[0]
                    else:
                        dial_family = socket.AF_INET if self.force_ipv4 else 0
                        dial_host = host
                    up_reader, up_writer = await asyncio.wait_for(
                        asyncio.open_connection(dial_host, port, family=dial_family),
                        timeout=self.connect_timeout,
                    )
                    do_split = self.split_enabled and should_route
            except Exception as exc:
                log.debug("proxy connect to %s:%d failed: %s", host, port, exc)
                await self._send_error(client_writer, proto, forbidden=False)
                return

            _set_tcp_nodelay(up_writer)
            if proto == "socks5":
                client_writer.write(b"\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00")
            else:
                client_writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await client_writer.drain()

            if do_split:
                try:
                    first_chunk = await asyncio.wait_for(client_reader.read(16384), timeout=10.0)
                except asyncio.TimeoutError:
                    return
                if not first_chunk:
                    return
                split_at = compute_tls_split_offset(first_chunk)
                if split_at is not None and 0 < split_at < len(first_chunk):
                    up_writer.write(first_chunk[:split_at])
                    await up_writer.drain()
                    await asyncio.sleep(0.002)
                    up_writer.write(first_chunk[split_at:])
                    await up_writer.drain()
                else:
                    up_writer.write(first_chunk)
                    await up_writer.drain()

            await asyncio.gather(
                self._pipe(client_reader, up_writer),
                self._pipe(up_reader, client_writer),
                return_exceptions=True,
            )
        except (asyncio.IncompleteReadError, asyncio.TimeoutError, ConnectionError, OSError):
            pass
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.debug("proxy session error: %s", exc)
        finally:
            for w in (up_writer, client_writer):
                if w is not None:
                    try:
                        w.close()
                        await w.wait_closed()
                    except Exception:
                        pass

    @staticmethod
    async def _send_error(writer: asyncio.StreamWriter, proto: str, *, forbidden: bool) -> None:
        try:
            if proto == "socks5":
                code = 0x02 if forbidden else 0x05
                writer.write(bytes([0x05, code, 0x00, 0x01, 0, 0, 0, 0, 0, 0]))
            else:
                if forbidden:
                    writer.write(b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n")
                else:
                    writer.write(b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n")
            await writer.drain()
        except Exception:
            pass

    @staticmethod
    async def _negotiate_socks5(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> tuple[str, int] | None:
        nmethods = (await asyncio.wait_for(reader.readexactly(1), timeout=5.0))[0]
        if nmethods:
            await asyncio.wait_for(reader.readexactly(nmethods), timeout=5.0)
        writer.write(b"\x05\x00")
        await writer.drain()

        hdr = await asyncio.wait_for(reader.readexactly(4), timeout=5.0)
        ver, cmd, _rsv, atyp = hdr[0], hdr[1], hdr[2], hdr[3]
        if ver != 0x05 or cmd != 0x01:
            writer.write(b"\x05\x07\x00\x01\x00\x00\x00\x00\x00\x00")
            await writer.drain()
            return None

        if atyp == 0x01:
            raw = await asyncio.wait_for(reader.readexactly(4), timeout=5.0)
            host = socket.inet_ntop(socket.AF_INET, raw)
        elif atyp == 0x03:
            dlen = (await asyncio.wait_for(reader.readexactly(1), timeout=5.0))[0]
            raw = await asyncio.wait_for(reader.readexactly(dlen), timeout=5.0)
            host = raw.decode("utf-8", errors="replace")
        elif atyp == 0x04:
            raw = await asyncio.wait_for(reader.readexactly(16), timeout=5.0)
            host = socket.inet_ntop(socket.AF_INET6, raw)
        else:
            writer.write(b"\x05\x08\x00\x01\x00\x00\x00\x00\x00\x00")
            await writer.drain()
            return None

        port_bytes = await asyncio.wait_for(reader.readexactly(2), timeout=5.0)
        port = int.from_bytes(port_bytes, "big")
        return host, port

    @staticmethod
    async def _negotiate_http_connect(
        first_byte: bytes, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> tuple[str, int] | None:
        rest_of_line = await asyncio.wait_for(reader.readline(), timeout=5.0)
        request_line = (first_byte + rest_of_line).decode("latin-1", errors="replace").strip()
        parts = request_line.split()
        if len(parts) < 2 or parts[0].upper() != "CONNECT":
            writer.write(b"HTTP/1.1 405 Method Not Allowed\r\nConnection: close\r\n\r\n")
            await writer.drain()
            return None

        # Drain request headers (capped at 64 lines)
        for _ in range(64):
            line = await asyncio.wait_for(reader.readline(), timeout=5.0)
            if not line or line in (b"\r\n", b"\n"):
                break
        else:
            writer.write(b"HTTP/1.1 431 Request Header Fields Too Large\r\nConnection: close\r\n\r\n")
            await writer.drain()
            return None

        authority = parts[1]
        try:
            if authority.startswith("["):
                end_bracket = authority.find("]")
                if end_bracket == -1:
                    return None
                host = authority[1:end_bracket]
                port_part = authority[end_bracket + 1 :]
                port = int(port_part[1:]) if port_part.startswith(":") else 443
            elif ":" in authority:
                host, port_str = authority.rsplit(":", 1)
                port = int(port_str)
            else:
                host, port = authority, 443
        except ValueError:
            return None
        if not host or not (1 <= port <= 65535):
            return None
        return host, port

    @staticmethod
    async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                chunk = await asyncio.wait_for(reader.read(65536), timeout=300.0)
                if not chunk:
                    break
                writer.write(chunk)
                await writer.drain()
        except asyncio.CancelledError:
            raise
        except (ConnectionError, OSError, asyncio.TimeoutError):
            pass
        finally:
            try:
                if writer.can_write_eof():
                    writer.write_eof()
            except Exception:
                pass


async def detect_local_proxies(timeout: float = 0.2) -> list[dict[str, Any]]:
    """Concurrently probe well-known localhost proxy ports (200ms timeout)."""

    async def _probe(port: int, scheme: str, label: str) -> dict[str, Any] | None:
        try:
            _reader, writer = await asyncio.wait_for(
                asyncio.open_connection("127.0.0.1", port),
                timeout=timeout,
            )
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass
            return {
                "port": port,
                "scheme": scheme,
                "url": f"{scheme}://127.0.0.1:{port}",
                "label": label,
            }
        except Exception:
            return None

    results = await asyncio.gather(
        *(_probe(port, scheme, label) for port, scheme, label in KNOWN_LOCAL_PROXIES)
    )
    return [item for item in results if item is not None]


_DPI_CACHE: tuple[float, dict[str, Any]] | None = None
_DPI_CACHE_TTL_SEC = 20.0


def detect_system_dpi_bypass(*, use_cache: bool = True) -> dict[str, Any]:
    """Read-only detection of external Linux DPI bypass tools (gnupret/nfqws/zapret/etc.)."""
    global _DPI_CACHE
    now = time.monotonic()
    if use_cache and _DPI_CACHE is not None and (now - _DPI_CACHE[0]) < _DPI_CACHE_TTL_SEC:
        return dict(_DPI_CACHE[1])
    found: set[str] = set()
    if sys.platform.startswith("linux"):
        proc_dir = Path("/proc")
        if proc_dir.is_dir():
            for entry in proc_dir.iterdir():
                if not entry.name.isdigit():
                    continue
                try:
                    comm = (entry / "comm").read_text(encoding="utf-8", errors="ignore").strip().lower()
                except OSError:
                    continue
                if comm in DPI_BYPASS_PROCESS_NAMES:
                    found.add(comm)
    result = {"active": bool(found), "tools": sorted(found)}
    _DPI_CACHE = (now, result)
    return dict(result)


def has_yt_dlp() -> bool:
    """Return True if yt_dlp Python package or yt-dlp CLI binary is available (without importing yt_dlp)."""
    if importlib.util.find_spec("yt_dlp") is not None:
        return True
    return bool(shutil.which("yt-dlp"))


async def _probe_youtube_url(
    *,
    proxy_url: str | None = None,
    force_ipv4: bool = True,
    timeout_sec: float = 5.0,
) -> tuple[bool, int | None, int, str]:
    """Probe YouTube connectivity and return (ok, http_status, latency_ms, detail)."""
    started = time.monotonic()
    connector = aiohttp.TCPConnector(family=socket.AF_INET if force_ipv4 else 0)
    timeout = aiohttp.ClientTimeout(total=timeout_sec)
    try:
        async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:
            async with session.get(
                YOUTUBE_PROBE_URL,
                proxy=proxy_url or None,
                allow_redirects=False,
            ) as resp:
                elapsed_ms = int((time.monotonic() - started) * 1000)
                ok = 200 <= resp.status < 400
                return ok, resp.status, elapsed_ms, f"HTTP {resp.status}"
    except asyncio.TimeoutError:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        return False, None, elapsed_ms, "timeout (возможна DPI-блокировка)"
    except Exception as exc:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        return False, None, elapsed_ms, str(exc)[:140]


async def run_youtube_diagnostic(
    *,
    configured_proxy: str = "",
    force_ipv4: bool = True,
    timeout_sec: float = 5.0,
) -> dict[str, Any]:
    """Run the 3-tier YouTube connectivity diagnostic (inherited from twitch-musicbot).

    Tiers:
    1. Direct connection
    2. Built-in userspace TLS ClientHello SNI-splitting proxy
    3. Configured or auto-detected local proxy (v2rayN/Hiddify/Nekoray/Clash/ByeDPI)
    """
    detected_proxies = await detect_local_proxies()
    system_dpi = detect_system_dpi_bypass()
    ytdlp_ready = has_yt_dlp()

    steps: list[dict[str, Any]] = []

    # 1. Direct probe
    direct_ok, direct_status, direct_ms, direct_detail = await _probe_youtube_url(
        proxy_url=None, force_ipv4=force_ipv4, timeout_sec=timeout_sec
    )
    steps.append(
        {
            "id": "direct",
            "label": "Прямое соединение (Direct)",
            "ok": direct_ok,
            "status": direct_status,
            "latency_ms": direct_ms,
            "detail": direct_detail,
        }
    )

    # 2. Built-in TLS-split probe
    split_proxy = TlsSplitProxy(split_enabled=True, force_ipv4=force_ipv4)
    try:
        await split_proxy.start()
        split_ok, split_status, split_ms, split_detail = await _probe_youtube_url(
            proxy_url=split_proxy.http_proxy_url,
            force_ipv4=force_ipv4,
            timeout_sec=timeout_sec,
        )
    finally:
        await split_proxy.stop()
    steps.append(
        {
            "id": "tls_split",
            "label": "Встроенный TLS-Split (userspace)",
            "ok": split_ok,
            "status": split_status,
            "latency_ms": split_ms,
            "detail": split_detail,
        }
    )

    # 3. Local proxy probe (configured first, otherwise first detected)
    candidate_proxy = configured_proxy.strip()
    if not candidate_proxy and detected_proxies:
        candidate_proxy = detected_proxies[0]["url"]

    proxy_ok = False
    if candidate_proxy:
        chain_proxy = TlsSplitProxy(
            split_enabled=False,
            upstream_proxy_url=candidate_proxy,
            force_ipv4=force_ipv4,
        )
        try:
            await chain_proxy.start()
            proxy_ok, proxy_status, proxy_ms, proxy_detail = await _probe_youtube_url(
                proxy_url=chain_proxy.http_proxy_url,
                force_ipv4=force_ipv4,
                timeout_sec=timeout_sec,
            )
        finally:
            await chain_proxy.stop()
        steps.append(
            {
                "id": "local_proxy",
                "label": f"Локальный прокси ({candidate_proxy})",
                "ok": proxy_ok,
                "status": proxy_status,
                "latency_ms": proxy_ms,
                "detail": proxy_detail,
            }
        )
    else:
        steps.append(
            {
                "id": "local_proxy",
                "label": "Локальный прокси",
                "ok": False,
                "status": None,
                "latency_ms": 0,
                "detail": "локальные прокси не найдены (v2rayN/Hiddify/Nekoray/ByeDPI)",
            }
        )

    if direct_ok:
        recommended_mode = "direct"
        recommended_proxy_url = ""
        summary = "YouTube доступен напрямую — можно использовать Auto или Direct."
    elif split_ok:
        recommended_mode = "tls_split"
        recommended_proxy_url = ""
        summary = "Прямой доступ ограничен, но встроенный TLS-Split работает! Рекомендуется режим Auto или TLS-Split."
    elif proxy_ok and candidate_proxy:
        recommended_mode = "local_proxy"
        recommended_proxy_url = candidate_proxy
        summary = f"YouTube доступен через локальный прокси {candidate_proxy}."
    else:
        recommended_mode = "local_proxy" if detected_proxies else "tls_split"
        recommended_proxy_url = candidate_proxy
        summary = (
            "YouTube недоступен всеми методами. Запустите локальный прокси "
            "(Hiddify / Nekoray / ByeDPI) или системный DPI-обход (gnupret/zapret)."
        )

    return {
        "ok": direct_ok or split_ok or proxy_ok,
        "recommended_mode": recommended_mode,
        "recommended_proxy_url": recommended_proxy_url,
        "summary": summary,
        "steps": steps,
        "detected_proxies": detected_proxies,
        "system_dpi_bypass": system_dpi,
        "yt_dlp_available": ytdlp_ready,
    }


@dataclass
class ResolvedYouTubeStream:
    """Cached resolved direct media stream URL from yt-dlp."""

    yt_id: str
    stream_url: str
    title: str
    duration: int
    content_type: str
    http_headers: dict[str, str] = field(default_factory=dict)
    transport_used: str = "direct"
    proxy_url: str = ""
    expires_at: float = 0.0
    available_at: float = 0.0
    available_at_mono: float = 0.0


class NetworkService:
    """Unified runtime manager for YouTube DPI circumvention and video stream relay."""

    def __init__(self, config: dict | None = None) -> None:
        net_cfg = (config or {}).get("network", {})
        self.transport: str = "auto"
        self.proxy_url: str = ""
        self.force_ipv4: bool = True
        self.playback_mode: str = "auto"

        self._split_proxy: TlsSplitProxy | None = None
        self._chain_proxy: TlsSplitProxy | None = None
        self._http_session_ipv4: aiohttp.ClientSession | None = None
        self._http_session_any: aiohttp.ClientSession | None = None
        self._auto_effective_mode: str | None = None
        self._auto_mode_expires_at: float = 0.0
        self._auto_detected_proxy_url: str = ""
        self._stream_cache: dict[str, ResolvedYouTubeStream] = {}
        self._inflight: dict[str, asyncio.Task] = {}
        self._proxy_lock = asyncio.Lock()

        self._apply_config_values(net_cfg)

    def _apply_config_values(self, net_cfg: dict) -> None:
        transport = str(net_cfg.get("transport", "auto")).strip().lower()
        self.transport = transport if transport in VALID_TRANSPORTS else "auto"
        self.proxy_url = str(net_cfg.get("proxy_url", "")).strip()
        self.force_ipv4 = bool(net_cfg.get("force_ipv4", True))
        playback_mode = str(net_cfg.get("playback_mode", "auto")).strip().lower()
        self.playback_mode = playback_mode if playback_mode in VALID_PLAYBACK_MODES else "auto"

    @property
    def yt_dlp_available(self) -> bool:
        return has_yt_dlp()

    @property
    def proxy_running(self) -> bool:
        return bool(
            (self._split_proxy and self._split_proxy.running)
            or (self._chain_proxy and self._chain_proxy.running)
        )

    @property
    def local_http_proxy_url(self) -> str:
        if self.transport == "local_proxy" and self._chain_proxy and self._chain_proxy.running:
            return self._chain_proxy.http_proxy_url
        if self._split_proxy and self._split_proxy.running:
            return self._split_proxy.http_proxy_url
        if self._chain_proxy and self._chain_proxy.running:
            return self._chain_proxy.http_proxy_url
        return ""

    async def start(self) -> None:
        """Prepare service without eagerly binding proxy sockets (proxies start lazily on demand)."""
        return None

    async def _cancel_inflight(self) -> None:
        tasks = list(self._inflight.values())
        self._inflight.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def get_http_session(self, *, force_ipv4: bool | None = None) -> aiohttp.ClientSession:
        """Return a lazily-initialized pooled aiohttp.ClientSession for outbound HTTP requests."""
        use_ipv4 = self.force_ipv4 if force_ipv4 is None else bool(force_ipv4)
        attr = "_http_session_ipv4" if use_ipv4 else "_http_session_any"
        session: aiohttp.ClientSession | None = getattr(self, attr)
        if session is None or session.closed:
            connector = aiohttp.TCPConnector(
                family=socket.AF_INET if use_ipv4 else 0,
                limit=32,
                ttl_dns_cache=300,
            )
            session = aiohttp.ClientSession(connector=connector)
            setattr(self, attr, session)
        return session

    async def stop(self) -> None:
        """Stop the local userspace proxies, pooled HTTP sessions, and in-flight extractions."""
        await self._cancel_inflight()
        for session_attr in ("_http_session_ipv4", "_http_session_any"):
            session: aiohttp.ClientSession | None = getattr(self, session_attr)
            if session is not None:
                if not session.closed:
                    await session.close()
                setattr(self, session_attr, None)
        for proxy_attr in ("_split_proxy", "_chain_proxy"):
            proxy = getattr(self, proxy_attr)
            if proxy is not None:
                await proxy.stop()
                setattr(self, proxy_attr, None)

    async def reconfigure(self, net_cfg: dict | None) -> None:
        """Apply updated [network] configuration live without server restart."""
        await self._cancel_inflight()
        self._apply_config_values(net_cfg or {})
        self._auto_effective_mode = None
        self._auto_mode_expires_at = 0.0
        self._auto_detected_proxy_url = ""
        self._stream_cache.clear()
        for session_attr in ("_http_session_ipv4", "_http_session_any"):
            session: aiohttp.ClientSession | None = getattr(self, session_attr)
            if session is not None:
                if not session.closed:
                    await session.close()
                setattr(self, session_attr, None)
        await self._sync_proxy_state()

    async def _ensure_split_proxy(self) -> str:
        async with self._proxy_lock:
            if self._split_proxy is None:
                proxy = TlsSplitProxy(
                    split_enabled=True,
                    upstream_proxy_url="",
                    force_ipv4=self.force_ipv4,
                )
                await proxy.start()
                self._split_proxy = proxy
            else:
                self._split_proxy.force_ipv4 = self.force_ipv4
            return self._split_proxy.http_proxy_url

    async def _ensure_chain_proxy(self, upstream_url: str) -> str:
        clean = upstream_url.strip()
        if not clean:
            return ""
        async with self._proxy_lock:
            if self._chain_proxy is None:
                proxy = TlsSplitProxy(
                    split_enabled=False,
                    upstream_proxy_url=clean,
                    force_ipv4=self.force_ipv4,
                )
                await proxy.start()
                self._chain_proxy = proxy
            else:
                self._chain_proxy.upstream_proxy_url = clean
                self._chain_proxy.force_ipv4 = self.force_ipv4
            return self._chain_proxy.http_proxy_url

    async def _sync_proxy_state(self) -> None:
        """Tear down or update already-running proxies on reconfigure without eager startup."""
        if self.transport == "direct":
            for proxy_attr in ("_split_proxy", "_chain_proxy"):
                proxy = getattr(self, proxy_attr)
                if proxy is not None:
                    await proxy.stop()
                    setattr(self, proxy_attr, None)
            return

        if self._split_proxy is not None:
            if self.transport not in ("auto", "tls_split"):
                await self._split_proxy.stop()
                self._split_proxy = None
            else:
                self._split_proxy.force_ipv4 = self.force_ipv4

        if self._chain_proxy is not None:
            upstream = self.proxy_url or self._auto_detected_proxy_url
            if self.transport not in ("auto", "local_proxy") or not upstream:
                await self._chain_proxy.stop()
                self._chain_proxy = None
            else:
                self._chain_proxy.upstream_proxy_url = upstream
                self._chain_proxy.force_ipv4 = self.force_ipv4

    def get_public_status(self) -> dict[str, Any]:
        """Return diagnostic summary for /api/media/config and /api/system/doctor."""
        dpi = detect_system_dpi_bypass()
        return {
            "transport": self.transport,
            "effectiveTransport": self._auto_effective_mode or self.transport,
            "playbackMode": self.playback_mode,
            "forceIpv4": self.force_ipv4,
            "proxyConfigured": bool(self.proxy_url),
            "tlsSplitRunning": bool(self._split_proxy and self._split_proxy.running),
            "ytDlpAvailable": self.yt_dlp_available,
            "systemDpiBypass": dpi,
        }

    async def get_http_proxy_for_mode(self, mode: str) -> str:
        """Return HTTP proxy URL usable by aiohttp/yt-dlp for the requested *mode*."""
        if mode == "direct":
            return ""
        if mode == "tls_split":
            return await self._ensure_split_proxy()
        if mode == "local_proxy":
            upstream = self.proxy_url or self._auto_detected_proxy_url
            if not upstream:
                return ""
            return await self._ensure_chain_proxy(upstream)
        return ""

    async def get_aiohttp_proxy_url(self) -> str | None:
        """Return proxy URL suitable for aiohttp outbound requests (7TV, relay, etc.)."""
        if self.transport == "direct":
            return None
        if self.transport == "tls_split":
            return (await self.get_http_proxy_for_mode("tls_split")) or None
        if self.transport == "local_proxy":
            if not self.proxy_url and not self._auto_detected_proxy_url:
                detected = await detect_local_proxies()
                if detected:
                    self._auto_detected_proxy_url = detected[0]["url"]
            return (await self.get_http_proxy_for_mode("local_proxy")) or None
        # auto mode
        now = time.monotonic()
        if self._auto_effective_mode and now < self._auto_mode_expires_at:
            return (await self.get_http_proxy_for_mode(self._auto_effective_mode)) or None
        if self.proxy_url:
            return (await self.get_http_proxy_for_mode("local_proxy")) or None
        if detect_system_dpi_bypass()["active"]:
            return None
        return (await self.get_http_proxy_for_mode("tls_split")) or None

    async def extract_youtube_stream(self, yt_id: str, *, force_refresh: bool = False) -> ResolvedYouTubeStream:
        """Resolve a muxed playable stream URL for *yt_id* with caching and single-flight dedup."""
        if not YOUTUBE_ID_RE.match(yt_id):
            raise ValueError("invalid youtube video id")

        now = time.monotonic()
        if not force_refresh:
            cached = self._stream_cache.get(yt_id)
            if cached and cached.expires_at > now:
                return cached

        existing_task = self._inflight.get(yt_id)
        if existing_task is not None and not existing_task.done():
            return await asyncio.shield(existing_task)

        task = asyncio.create_task(self._extract_with_cascade(yt_id))
        self._inflight[yt_id] = task
        try:
            result = await asyncio.shield(task)
            if len(self._stream_cache) >= STREAM_CACHE_MAX_ENTRIES:
                oldest_key = min(self._stream_cache, key=lambda k: self._stream_cache[k].expires_at)
                self._stream_cache.pop(oldest_key, None)
            self._stream_cache[yt_id] = result
            return result
        finally:
            if task.done() and self._inflight.get(yt_id) is task:
                self._inflight.pop(yt_id, None)

    def invalidate_stream_cache(self, yt_id: str) -> None:
        self._stream_cache.pop(yt_id, None)

    async def _build_candidate_modes(self) -> list[str]:
        if self.transport == "direct":
            return ["direct"]
        if self.transport == "tls_split":
            await self._sync_proxy_state()
            return ["tls_split"]
        if self.transport == "local_proxy":
            await self._sync_proxy_state()
            if not self.proxy_url and not self._auto_detected_proxy_url:
                detected = await detect_local_proxies()
                if detected:
                    self._auto_detected_proxy_url = detected[0]["url"]
            return ["local_proxy"]

        # auto mode
        await self._sync_proxy_state()
        now = time.monotonic()
        modes: list[str] = []
        if self._auto_effective_mode and now < self._auto_mode_expires_at:
            modes.append(self._auto_effective_mode)

        if self.proxy_url:
            order = ["local_proxy", "tls_split", "direct"]
        elif detect_system_dpi_bypass()["active"]:
            order = ["direct", "tls_split", "local_proxy"]
        else:
            order = ["tls_split", "direct", "local_proxy"]

        for m in order:
            if m not in modes:
                modes.append(m)
        return modes

    async def _extract_with_cascade(self, yt_id: str) -> ResolvedYouTubeStream:
        modes = await self._build_candidate_modes()
        last_err: Exception | None = None

        for mode in modes:
            if mode == "local_proxy" and not self.proxy_url and not self._auto_detected_proxy_url:
                detected = await detect_local_proxies()
                if detected:
                    self._auto_detected_proxy_url = detected[0]["url"]
                else:
                    continue

            proxy_for_mode = await self.get_http_proxy_for_mode(mode)
            try:
                info = await self._run_yt_dlp_extract(
                    yt_id, proxy_url=proxy_for_mode, force_ipv4=self.force_ipv4
                )
                if self.transport == "auto":
                    self._auto_effective_mode = mode
                    self._auto_mode_expires_at = time.monotonic() + 600.0
                now_wall = time.time()
                now_mono = time.monotonic()
                avail_wall = float(info.get("available_at") or 0.0)
                avail_mono = now_mono + max(0.0, avail_wall - now_wall) if avail_wall > 0.0 else 0.0
                ttl = STREAM_CACHE_TTL_SEC
                try:
                    expire_qs = parse_qs(urlparse(info["stream_url"]).query).get("expire")
                    if expire_qs:
                        url_ttl = int(expire_qs[0]) - now_wall - 60.0
                        if url_ttl > 30.0:
                            ttl = min(ttl, url_ttl)
                except (ValueError, TypeError):
                    pass
                return ResolvedYouTubeStream(
                    yt_id=yt_id,
                    stream_url=info["stream_url"],
                    title=info.get("title", ""),
                    duration=int(info.get("duration") or 0),
                    content_type=info.get("content_type", "video/mp4"),
                    http_headers=info.get("http_headers", {}),
                    transport_used=mode,
                    proxy_url=proxy_for_mode,
                    expires_at=now_mono + ttl,
                    available_at=avail_wall,
                    available_at_mono=avail_mono,
                )
            except Exception as exc:
                last_err = exc
                log.warning("yt-dlp extract for %s via %s failed: %s", yt_id, mode, exc)
                if self.transport == "auto" and mode == self._auto_effective_mode:
                    self._auto_effective_mode = None

        raise RuntimeError(f"failed to resolve YouTube stream {yt_id}: {last_err}")

    async def _run_yt_dlp_extract(
        self, yt_id: str, *, proxy_url: str, force_ipv4: bool
    ) -> dict[str, Any]:
        """Run yt-dlp via Python library (imported inside worker thread) or CLI subprocess fallback."""
        watch_url = f"https://www.youtube.com/watch?v={yt_id}"

        if importlib.util.find_spec("yt_dlp") is not None:
            return await asyncio.wait_for(
                asyncio.to_thread(
                    self._extract_via_python_ytdlp,
                    watch_url,
                    proxy_url,
                    force_ipv4,
                ),
                timeout=20.0,
            )

        binary = shutil.which("yt-dlp")
        if not binary:
            raise RuntimeError("yt-dlp is not installed")
        return await self._extract_via_cli_ytdlp(binary, watch_url, proxy_url, force_ipv4)

    @staticmethod
    def _extract_via_python_ytdlp(
        watch_url: str, proxy_url: str, force_ipv4: bool
    ) -> dict[str, Any]:
        import yt_dlp  # type: ignore[import-untyped]

        base_opts: dict[str, Any] = {
            "format": YTDLP_MUXED_FORMAT,
            "remote_components": ["ejs:github"],
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "skip_download": True,
            "socket_timeout": 12,
            "retries": 1,
        }
        if proxy_url:
            base_opts["proxy"] = proxy_url
        if force_ipv4:
            base_opts["source_address"] = "0.0.0.0"

        # 1st pass: yt-dlp default YouTube clients (works reliably with yt-dlp-ejs + node/deno).
        # 2nd pass: fallback to mobile clients if no JS runtime is installed on the host.
        attempts = [
            base_opts,
            {**base_opts, "extractor_args": {"youtube": {"player_client": ["android", "ios", "web"]}}},
        ]
        last_err: Exception | None = None
        for opts in attempts:
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(watch_url, download=False)
                if isinstance(info, dict):
                    return NetworkService._parse_ytdlp_info(info)
            except Exception as exc:
                last_err = exc
        raise RuntimeError(str(last_err or "yt-dlp returned empty info"))

    @staticmethod
    async def _extract_via_cli_ytdlp(
        binary: str, watch_url: str, proxy_url: str, force_ipv4: bool
    ) -> dict[str, Any]:
        base_args = [
            binary,
            "--no-playlist",
            "--no-warnings",
            "--skip-download",
            "-j",
            "-f",
            YTDLP_MUXED_FORMAT,
            "--socket-timeout",
            "12",
            "--retries",
            "1",
        ]
        if force_ipv4:
            base_args.append("--force-ipv4")
        if proxy_url:
            base_args.extend(["--proxy", proxy_url])

        cmd_attempts = [
            [*base_args, "--remote-components", "ejs:github", watch_url],
            [*base_args, "--extractor-args", "youtube:player_client=android,ios,web", watch_url],
        ]
        last_err = "yt-dlp CLI failed"
        for cmd in cmd_attempts:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=20.0)
            except BaseException as exc:
                try:
                    proc.kill()
                    await proc.wait()
                except Exception:
                    pass
                if isinstance(exc, asyncio.TimeoutError):
                    last_err = "yt-dlp CLI timed out"
                    continue
                raise

            if proc.returncode == 0:
                raw = stdout.decode("utf-8", errors="replace").strip().splitlines()
                if raw:
                    info = json.loads(raw[0])
                    return NetworkService._parse_ytdlp_info(info)
                last_err = "yt-dlp CLI produced empty output"
            else:
                err_msg = stderr.decode("utf-8", errors="replace").strip().splitlines()
                last_err = err_msg[-1] if err_msg else f"exit code {proc.returncode}"

        raise RuntimeError(last_err)

    @staticmethod
    def _parse_ytdlp_info(info: dict[str, Any]) -> dict[str, Any]:
        stream_url = str(info.get("url") or "").strip()
        ext = str(info.get("ext") or "mp4").lower()
        headers = dict(info.get("http_headers") or {})
        try:
            available_at = float(info.get("available_at") or 0.0)
        except (TypeError, ValueError):
            available_at = 0.0

        if not stream_url:
            req_formats = info.get("requested_formats") or []
            if req_formats and isinstance(req_formats[0], dict):
                stream_url = str(req_formats[0].get("url") or "").strip()
                ext = str(req_formats[0].get("ext") or ext).lower()
                headers = dict(req_formats[0].get("http_headers") or headers)
                try:
                    available_at = max(available_at, float(req_formats[0].get("available_at") or 0.0))
                except (TypeError, ValueError):
                    pass

        if not stream_url or not stream_url.startswith(("http://", "https://")):
            raise RuntimeError("no playable HTTP(S) stream URL found")
        parsed_stream = urlparse(stream_url)
        stream_host = (parsed_stream.hostname or "").lower()
        if not stream_host or is_non_public_host_literal(stream_host):
            raise RuntimeError("extracted stream URL points to non-public host")

        # YouTube sets sefc=1 (Server-Enforced First-Connect delay ~5s) on certain signed URLs;
        # hitting GoogleVideo immediately returns HTTP 403 until the window elapses.
        if available_at <= 0.0 and parse_qs(parsed_stream.query).get("sefc") == ["1"]:
            available_at = time.time() + 5.2

        content_type_map = {
            "mp4": "video/mp4",
            "webm": "video/webm",
            "m4a": "audio/mp4",
            "mp3": "audio/mpeg",
        }
        return {
            "stream_url": stream_url,
            "title": str(info.get("title") or "").strip(),
            "duration": int(info.get("duration") or 0),
            "content_type": content_type_map.get(ext, "video/mp4"),
            "available_at": available_at,
            "http_headers": {
                str(k): str(v)
                for k, v in headers.items()
                if str(k).lower() in ("user-agent", "accept", "accept-language", "referer", "origin")
            },
        }
