"""Tests for DonateX donor tracking, userspace TLS-split proxy, and YouTube relay."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
import tomllib
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "bridge"))

from adapters import donatex  # noqa: E402
from core.broadcaster import Broadcaster  # noqa: E402
from core.media_coordinator import MediaCoordinator  # noqa: E402
from core.security import set_api_key  # noqa: E402
from server.app import NETWORK_SERVICE_KEY, build_app  # noqa: E402
from services.network_service import (  # noqa: E402
    ResolvedYouTubeStream,
    TlsSplitProxy,
    compute_tls_split_offset,
    is_valid_proxy_url,
    requires_split_proxy,
)
from services.toml_service import serialize_toml, validate_config  # noqa: E402


def _build_tls_client_hello(hostname: str) -> bytes:
    """Construct a minimal RFC-valid TLS 1.2 ClientHello containing an SNI extension."""
    host_bytes = hostname.encode("ascii")
    sni_entry = b"\x00" + len(host_bytes).to_bytes(2, "big") + host_bytes
    sni_list = len(sni_entry).to_bytes(2, "big") + sni_entry
    sni_ext = b"\x00\x00" + len(sni_list).to_bytes(2, "big") + sni_list
    extensions = len(sni_ext).to_bytes(2, "big") + sni_ext

    body = (
        b"\x03\x03"  # legacy_version TLS 1.2
        + (b"\xaa" * 32)  # random
        + b"\x00"  # session_id_len = 0
        + b"\x00\x02\x13\x01"  # cipher_suites (TLS_AES_128_GCM_SHA256)
        + b"\x01\x00"  # compression_methods (null)
        + extensions
    )
    handshake = b"\x01" + len(body).to_bytes(3, "big") + body
    record = b"\x16\x03\x01" + len(handshake).to_bytes(2, "big") + handshake
    return record


# ---------------------------------------------------------------------------
# 1. DonateX donor correlation & MediaCoordinator enrichment
# ---------------------------------------------------------------------------


def test_donatex_placeholder_detection_and_extraction():
    assert donatex.is_placeholder_donor("") is True
    assert donatex.is_placeholder_donor("viewer") is True
    assert donatex.is_placeholder_donor("Anonymous") is True
    assert donatex.is_placeholder_donor("Заказ трека") is True
    assert donatex.is_placeholder_donor("Добавление трека в очередь") is True
    assert donatex.is_placeholder_donor("vokiry_fan") is False

    assert donatex.extract_real_donor({"username": "Заказ трека", "senderName": "RealDonor"}) == "RealDonor"
    assert donatex.extract_real_donor({"donation": {"username": "NestedDonor"}}) == "NestedDonor"
    assert donatex.extract_real_donor({"username": "viewer"}) == ""


@pytest.mark.asyncio
async def test_donatex_correlates_donor_when_donation_arrives_first():
    emitted: list[dict] = []

    async def broadcast(event: dict) -> None:
        emitted.append(event)

    adapter = donatex.DonateXAdapter("test-token", broadcast)
    await adapter.handle_donation_message(
        {
            "type": 1,
            "target": "DonationCreated",
            "arguments": [
                {
                    "id": "don-42",
                    "username": "CoolViewer",
                    "amount": 150,
                    "currency": "RUB",
                    "musicLink": "https://youtu.be/dQw4w9WgXcQ",
                    "message": "Включи трек!",
                }
            ],
        }
    )
    await adapter.handle_music_message(
        {
            "type": 1,
            "target": "ReceiveNewSong",
            "arguments": [
                {
                    "donationId": "don-42",
                    "username": "Заказ трека",
                    "title": "Never Gonna Give You Up",
                    "link": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                }
            ],
        },
        ws=None,
    )

    media_events = [e for e in emitted if e.get("type") == "media_request"]
    assert len(media_events) == 1
    assert media_events[0]["user"] == "CoolViewer"
    assert media_events[0]["title"] == "Never Gonna Give You Up"
    assert media_events[0]["amount"] == "150 RUB"


@pytest.mark.asyncio
async def test_donatex_late_enrichment_when_music_arrives_first():
    emitted: list[dict] = []

    async def broadcast(event: dict) -> None:
        emitted.append(event)

    adapter = donatex.DonateXAdapter("test-token", broadcast)

    # ReceiveNewSong arrives first with placeholder donor; block outbound HTTP fallback
    with patch("adapters.donatex.aiohttp.ClientSession", side_effect=OSError("offline")):
        await adapter.handle_music_message(
            {
                "type": 1,
                "target": "ReceiveNewSong",
                "arguments": [
                    {
                        "donationId": "don-99",
                        "username": "Заказ трека",
                        "title": "Cyberpunk Track",
                        "link": "https://youtu.be/9bZkp7q19f0",
                    }
                ],
            },
            ws=None,
        )

    # DonationCreated arrives a moment later with the real donor nickname
    await adapter.handle_donation_message(
        {
            "type": 1,
            "target": "DonationCreated",
            "arguments": [
                {
                    "id": "don-99",
                    "username": "LateDonor",
                    "amount": 250,
                    "currency": "RUB",
                    "musicLink": "https://youtu.be/9bZkp7q19f0",
                    "message": "Лови клип",
                }
            ],
        }
    )

    media_events = [e for e in emitted if e.get("type") == "media_request"]
    assert len(media_events) == 2
    assert media_events[0]["user"] == "viewer"
    assert media_events[1]["isEnrichment"] is True
    assert media_events[1]["user"] == "LateDonor"
    assert media_events[1]["youtubeId"] == "9bZkp7q19f0"


@pytest.mark.asyncio
async def test_media_coordinator_merges_enrichment_without_duplication():
    broadcaster = Broadcaster()
    coord = MediaCoordinator(media_service=None, broadcaster=broadcaster, auto_pause=False)

    # First event has placeholder donor
    await coord.handle_media_request_started(
        {
            "type": "media_request",
            "requestId": "req-1",
            "youtubeId": "dQw4w9WgXcQ",
            "user": "viewer",
            "title": "Real Song Title",
        }
    )
    assert len(coord._request_queue) == 1
    assert coord._request_queue[0]["user"] == "viewer"

    # Late enrichment provides real donor
    await coord.handle_media_request_started(
        {
            "type": "media_request",
            "youtubeId": "dQw4w9WgXcQ",
            "user": "RealViewer",
            "amount": "200 ₽",
            "title": "YouTube Track",
            "isEnrichment": True,
        }
    )
    assert len(coord._request_queue) == 1
    assert coord._request_queue[0]["user"] == "RealViewer"
    assert coord._request_queue[0]["title"] == "Real Song Title"
    assert coord._request_queue[0]["amount"] == "200 ₽"

    # Subsequent event with placeholder must NOT overwrite real donor
    await coord.handle_media_request_started(
        {
            "type": "media_request",
            "requestId": "req-1",
            "youtubeId": "dQw4w9WgXcQ",
            "user": "Заказ трека",
            "title": "YouTube Track",
        }
    )
    assert coord._request_queue[0]["user"] == "RealViewer"

    # Orphan enrichment for unknown video must not create a phantom queue item
    await coord.handle_media_request_started(
        {
            "type": "media_request",
            "youtubeId": "aaaaaaaaaaa",
            "user": "GhostUser",
            "isEnrichment": True,
        }
    )
    assert len(coord._request_queue) == 1


# ---------------------------------------------------------------------------
# 2. TLS-Split parser, split-routing rules & live loopback proxy
# ---------------------------------------------------------------------------


def test_compute_tls_split_offset_splits_inside_sni():
    assert compute_tls_split_offset(b"GET / HTTP/1.1\r\n\r\n") is None
    assert compute_tls_split_offset(b"\x16\x03") is None

    hostname = "www.youtube.com"
    hello = _build_tls_client_hello(hostname)
    offset = compute_tls_split_offset(hello)
    assert offset is not None
    host_idx = hello.index(hostname.encode("ascii"))
    assert host_idx < offset < host_idx + len(hostname)
    # Splitting must break the contiguous hostname string across two chunks
    assert hostname.encode("ascii") not in hello[:offset]
    assert hostname.encode("ascii") not in hello[offset:]


def test_requires_split_proxy_and_proxy_url_validation():
    assert requires_split_proxy("www.youtube.com") is True
    assert requires_split_proxy("rr2---sn-4g5e6nzz.googlevideo.com") is True
    assert requires_split_proxy("i.ytimg.com") is True
    assert requires_split_proxy("cdn.7tv.app") is True
    assert requires_split_proxy("twitch.tv") is False
    assert requires_split_proxy("donatex.gg") is False
    assert requires_split_proxy("127.0.0.1") is False

    assert is_valid_proxy_url("") is True
    assert is_valid_proxy_url("socks5h://127.0.0.1:10808") is True
    assert is_valid_proxy_url("http://127.0.0.1:10809") is True
    assert is_valid_proxy_url("ftp://127.0.0.1:21") is False
    assert is_valid_proxy_url("http://127.0.0.1") is False


def test_parse_ytdlp_info_extracts_available_at_and_sefc():
    from services.network_service import NetworkService

    explicit = NetworkService._parse_ytdlp_info(
        {
            "url": "https://rr1.googlevideo.com/videoplayback?itag=18",
            "ext": "mp4",
            "available_at": 1799999999,
        }
    )
    assert explicit["available_at"] == 1799999999.0

    inferred = NetworkService._parse_ytdlp_info(
        {
            "url": "https://rr1.googlevideo.com/videoplayback?itag=18&sefc=1",
            "ext": "mp4",
        }
    )
    assert inferred["available_at"] > 0.0


@pytest.mark.asyncio
async def test_tls_split_proxy_http_connect_and_socks5_loopback():
    received_chunks: list[bytes] = []

    async def echo_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                data = await reader.read(4096)
                if not data:
                    break
                received_chunks.append(data)
                writer.write(data)
                await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    echo_server = await asyncio.start_server(echo_handler, "127.0.0.1", 0)
    echo_port = echo_server.sockets[0].getsockname()[1]

    proxy = TlsSplitProxy(split_enabled=True, split_all=True, allow_loopback=True)
    await proxy.start()
    try:
        hello = _build_tls_client_hello("www.youtube.com")

        # 1) HTTP CONNECT test
        reader, writer = await asyncio.open_connection("127.0.0.1", proxy.port)
        writer.write(f"CONNECT 127.0.0.1:{echo_port} HTTP/1.1\r\nHost: 127.0.0.1:{echo_port}\r\n\r\n".encode())
        await writer.drain()
        resp = await reader.readuntil(b"\r\n\r\n")
        assert b"200 Connection Established" in resp

        writer.write(hello)
        await writer.drain()
        echoed = await asyncio.wait_for(reader.readexactly(len(hello)), timeout=3.0)
        assert echoed == hello
        writer.close()
        await writer.wait_closed()

        # 2) SOCKS5 CONNECT test
        reader2, writer2 = await asyncio.open_connection("127.0.0.1", proxy.port)
        writer2.write(b"\x05\x01\x00")
        await writer2.drain()
        assert await reader2.readexactly(2) == b"\x05\x00"

        host_b = b"127.0.0.1"
        writer2.write(b"\x05\x01\x00\x03" + bytes([len(host_b)]) + host_b + echo_port.to_bytes(2, "big"))
        await writer2.drain()
        reply = await reader2.readexactly(10)
        assert reply[:2] == b"\x05\x00"

        writer2.write(hello)
        await writer2.drain()
        echoed2 = await asyncio.wait_for(reader2.readexactly(len(hello)), timeout=3.0)
        assert echoed2 == hello
        writer2.close()
        await writer2.wait_closed()
    finally:
        await proxy.stop()
        echo_server.close()
        await echo_server.wait_closed()


@pytest.mark.asyncio
async def test_tls_split_proxy_blocks_loopback_by_default():
    proxy = TlsSplitProxy(split_enabled=True, allow_loopback=False)
    await proxy.start()
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", proxy.port)
        writer.write(b"CONNECT 127.0.0.1:8787 HTTP/1.1\r\nHost: 127.0.0.1:8787\r\n\r\n")
        await writer.drain()
        status_line = await reader.readline()
        assert b"403 Forbidden" in status_line
        writer.close()
        await writer.wait_closed()
    finally:
        await proxy.stop()


# ---------------------------------------------------------------------------
# 3. TOML validation & HTTP routes (/api/media/stream, /api/network/*, /api/config)
# ---------------------------------------------------------------------------


def test_network_toml_validation_and_roundtrip():
    cfg = {
        "server": {"host": "127.0.0.1", "port": 8787},
        "network": {
            "transport": "tls_split",
            "proxy_url": "socks5h://127.0.0.1:10808",
            "force_ipv4": True,
            "playback_mode": "relay",
        },
    }
    raw = serialize_toml(cfg)
    parsed = tomllib.loads(raw)
    assert parsed["network"] == cfg["network"]

    with pytest.raises(ValueError):
        validate_config({"network": {"transport": "bogus"}})
    with pytest.raises(ValueError):
        validate_config({"network": {"playback_mode": "bogus"}})
    with pytest.raises(ValueError):
        validate_config({"network": {"proxy_url": "not-a-proxy"}})


@pytest.mark.asyncio
async def test_media_stream_relay_and_network_endpoints(tmp_path: Path):
    # Spin up a tiny upstream video server supporting HTTP Range requests
    video_payload = b"0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ" * 100

    async def upstream_video(request: web.Request) -> web.Response:
        rng = request.headers.get("Range", "")
        if rng.startswith("bytes="):
            start_s, end_s = rng[6:].split("-", 1)
            start = int(start_s) if start_s else 0
            end = int(end_s) if end_s else len(video_payload) - 1
            chunk = video_payload[start : end + 1]
            return web.Response(
                body=chunk,
                status=206,
                headers={
                    "Content-Type": "video/mp4",
                    "Accept-Ranges": "bytes",
                    "Content-Range": f"bytes {start}-{end}/{len(video_payload)}",
                },
            )
        return web.Response(body=video_payload, content_type="video/mp4", headers={"Accept-Ranges": "bytes"})

    upstream_app = web.Application()
    upstream_app.router.add_get("/videoplayback", upstream_video)
    upstream_server = TestServer(upstream_app)
    await upstream_server.start_server()

    set_api_key("test-secret-key", require_for_external=False)
    cfg_path = tmp_path / "config.toml"
    cfg = {
        "server": {"host": "127.0.0.1", "port": 8787},
        "media": {"youtube_domain": "youtube-nocookie.com"},
        "network": {"transport": "direct", "proxy_url": "", "force_ipv4": True, "playback_mode": "auto"},
    }
    broadcaster = Broadcaster()
    app = build_app(broadcaster, cfg, enable_settings=True, config_path=cfg_path)
    net_srv = app[NETWORK_SERVICE_KEY]

    fake_resolved = ResolvedYouTubeStream(
        yt_id="dQw4w9WgXcQ",
        stream_url=str(upstream_server.make_url("/videoplayback")),
        title="Mock Video",
        duration=12,
        content_type="video/mp4",
        transport_used="direct",
        proxy_url="",
        expires_at=9e12,
    )

    try:
        async with TestClient(TestServer(app)) as client:
            # 1. /api/media/config exposes playbackMode and ytDlpAvailable
            resp = await client.get("/api/media/config")
            assert resp.status == 200
            data = await resp.json()
            assert data["playbackMode"] == "auto"
            assert "ytDlpAvailable" in data

            # 2. Invalid yt_id rejected
            bad = await client.get("/api/media/stream/not-valid")
            assert bad.status == 400

            # 3. Range streaming works cleanly with no_cache_middleware
            with patch.object(net_srv, "extract_youtube_stream", AsyncMock(return_value=fake_resolved)):
                stream_resp = await client.get(
                    "/api/media/stream/dQw4w9WgXcQ",
                    headers={"Range": "bytes=0-19"},
                )
                assert stream_resp.status == 206
                assert stream_resp.headers["Content-Range"] == f"bytes 0-19/{len(video_payload)}"
                assert stream_resp.headers["X-System-Transport"] == "direct"
                assert await stream_resp.read() == video_payload[:20]

            # 4. /api/network/proxies & /api/network/diagnose require auth
            unauth = await client.get("/api/network/proxies")
            assert unauth.status == 401
            unauth_diag = await client.post("/api/network/diagnose", json={})
            assert unauth_diag.status == 401

            auth_headers = {"Authorization": "Bearer test-secret-key"}
            proxies_resp = await client.get("/api/network/proxies", headers=auth_headers)
            assert proxies_resp.status == 200
            proxies_data = await proxies_resp.json()
            assert "detected_proxies" in proxies_data
            assert "system_dpi_bypass" in proxies_data

            # 5. Saving [network] via /api/config updates live NetworkService
            save_resp = await client.post(
                "/api/config",
                headers=auth_headers,
                json={
                    "network": {
                        "transport": "tls_split",
                        "proxy_url": "",
                        "force_ipv4": True,
                        "playback_mode": "relay",
                    }
                },
            )
            assert save_resp.status == 200
            assert net_srv.transport == "tls_split"
            assert net_srv.playback_mode == "relay"
            # Lazy proxy: no listening socket bound until an actual request asks for one
            assert net_srv.proxy_running is False
            proxy_url = await net_srv.get_aiohttp_proxy_url()
            assert proxy_url and proxy_url.startswith("http://127.0.0.1:")
            assert net_srv.proxy_running is True
    finally:
        await upstream_server.close()


# ---------------------------------------------------------------------------
# 4. Wave 1 audit regressions: lazy loading, media guards, Dock resume, OBS sync
# ---------------------------------------------------------------------------


def test_has_yt_dlp_does_not_eagerly_import_yt_dlp():
    from services.network_service import has_yt_dlp

    had_mod = "yt_dlp" in sys.modules
    saved = sys.modules.pop("yt_dlp", None)
    try:
        assert has_yt_dlp() is True
        assert "yt_dlp" not in sys.modules
    finally:
        if had_mod and saved is not None:
            sys.modules["yt_dlp"] = saved


@pytest.mark.asyncio
async def test_disabled_media_service_is_lazy_and_blocks_controls(tmp_path: Path):
    from services.lyrics_service import LyricsService
    from services.media_service import DummyMediaTracker, MediaService

    cache_dir = tmp_path / ".lyrics_cache"
    lyrics = LyricsService(cache_dir=cache_dir)
    assert not cache_dir.exists()

    broadcaster = Broadcaster()
    tracker = DummyMediaTracker(lambda _s: None)
    tracker.play = AsyncMock(return_value=True)
    tracker.pause = AsyncMock(return_value=True)
    srv = MediaService(broadcaster, {"media": {"enabled": False}}, lyrics_service=lyrics, tracker=tracker)

    assert await srv.play() is False
    assert await srv.pause() is False
    assert await srv.toggle() is False
    assert await srv.next_track() is False
    assert await srv.previous_track() is False
    tracker.play.assert_not_awaited()
    tracker.pause.assert_not_awaited()
    assert not cache_dir.exists()


@pytest.mark.asyncio
async def test_dock_resume_action_resumes_local_media_service(tmp_path: Path):
    from services.media_service import DummyMediaTracker, MediaService

    set_api_key("resume-test-key", require_for_external=False)
    broadcaster = Broadcaster()
    tracker = DummyMediaTracker(lambda _s: None)
    tracker.play = AsyncMock(return_value=True)
    srv = MediaService(broadcaster, {"media": {"enabled": True}}, tracker=tracker)
    app = build_app(
        broadcaster,
        {"server": {"host": "127.0.0.1", "port": 8787}, "media": {"enabled": True}},
        config_path=tmp_path / "config.toml",
        media_service=srv,
    )
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            "/api/media/control",
            headers={"Authorization": "Bearer resume-test-key"},
            json={"action": "resume"},
        )
        assert resp.status == 200
        body = await resp.json()
        assert body["ok"] is True
        tracker.play.assert_awaited_once()


def test_obs_collection_persistent_sources_do_not_restart_and_no_orphans():
    from obs.generate_collection import build_collection

    col = build_collection()
    browser_sources = [s for s in col["sources"] if s.get("id") == "browser_source"]
    scenes = [s for s in col["sources"] if s.get("id") == "scene"]
    referenced = {
        it["name"] for sc in scenes for it in sc.get("settings", {}).get("items", [])
    }

    for src in browser_sources:
        name = src["name"]
        assert name in referenced, f"orphan source not placed in any scene: {name}"
        if not src["settings"]["shutdown"]:
            assert src["settings"]["restart_when_active"] is False, (
                f"persistent source {name} must not set restart_when_active=True"
            )

