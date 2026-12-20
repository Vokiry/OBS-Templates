"""Wave 2 regression tests: config schema, adapter isolation, session pooling, security gating."""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "bridge"))

from core.adapter_manager import AdapterManager, AdapterRuntimeState  # noqa: E402
from core.broadcaster import Broadcaster  # noqa: E402
from core.security import set_api_key  # noqa: E402
from server.app import NETWORK_SERVICE_KEY, build_app  # noqa: E402
from services.doctor_service import collect_doctor_diagnostics  # noqa: E402
from services.network_service import NetworkService, ResolvedYouTubeStream  # noqa: E402
from services.sound_service import save_sounds_catalog  # noqa: E402
from services.toml_service import serialize_toml, validate_config  # noqa: E402


def test_toml_validation_rejects_invalid_enums_and_serializes_empty_blacklist():
    for bad_cfg in (
        {"twitch_chat": {"seven_tv_source": "invalid"}},
        {"tts": {"mode": "invalid"}},
        {"tts": {"emotion": "angry"}},
        {"tts": {"speed": "not-a-number"}},
        {"tts": {"speed": "9.5"}},
        {"appearance": {"theme": "neon-rainbow"}},
        {"transitions": {"effect": "star-wipe"}},
        {"media": {"ignore": [123]}},
    ):
        with pytest.raises(ValueError):
            validate_config(bad_cfg)

    raw = serialize_toml({"tts": {"blacklist": []}})
    assert "blacklist = []" in raw


def test_save_sounds_catalog_preserves_custom_per_sound_volumes(tmp_path: Path):
    sounds_dir = tmp_path / "sounds"
    sounds_dir.mkdir(parents=True)
    (sounds_dir / "sounds.json").write_text(
        json.dumps(
            {
                "masterVolume": 0.7,
                "sounds": {
                    "donate": {"file": "../sounds/donate.wav", "volume": 0.35},
                    "sub": {"file": "../sounds/sub.wav", "volume": 0.95},
                },
            }
        ),
        encoding="utf-8",
    )

    saved = save_sounds_catalog(tmp_path, {"donate": "custom.wav", "sub": "sub.wav", "raid": "raid.wav"}, 0.6)
    assert saved["sounds"]["donate"]["volume"] == pytest.approx(0.35)
    assert saved["sounds"]["sub"]["volume"] == pytest.approx(0.95)
    assert saved["sounds"]["raid"]["volume"] == pytest.approx(0.8)


@pytest.mark.asyncio
async def test_adapter_manager_isolated_state_and_no_eager_imports():
    mgr = AdapterManager(AsyncMock())
    # Disabled skip actions must no-op without touching adapter modules
    assert await mgr.skip_media_track() is False
    assert await mgr.skip_donations() is False

    # Simulate an old runtime state mutating after a new generation replaced it
    old_rt = AdapterRuntimeState(connected=True, error="old err")
    new_rt = AdapterRuntimeState(connected=True, error=None)
    mgr.configs["twitch"] = {"enabled": True}
    mgr._runtime["twitch"] = new_rt

    # Old task finishing must not affect new generation's status
    old_rt.connected = False
    old_rt.error = "stale failure"
    statuses = mgr.get_adapter_statuses()
    assert statuses["twitch"]["connected"] is True
    assert statuses["twitch"]["status"] == "connected"
    assert statuses["twitch"]["error"] is None


def test_doctor_does_not_require_twitch_chat_import_and_checks_da_secret(tmp_path: Path):
    b = Broadcaster()
    cfg = {
        "donationalerts": {"enabled": True, "client_id": "12345", "client_secret": ""},
        "goal": {"enabled": False},
    }
    diag = collect_doctor_diagnostics(
        config=cfg,
        broadcaster=b,
        project_root=ROOT,
        src_dir=ROOT / "src",
        config_path=tmp_path / "config.toml",
    )
    # client_id alone without client_secret or manual token is NOT configured
    assert diag["donationalerts"]["configured"] is False
    assert diag["goal"]["title"] == "Сбор на цель"

    cfg["donationalerts"]["client_secret"] = "my_secret"
    diag2 = collect_doctor_diagnostics(
        config=cfg,
        broadcaster=b,
        project_root=ROOT,
        src_dir=ROOT / "src",
        config_path=tmp_path / "config.toml",
    )
    assert diag2["donationalerts"]["configured"] is True


@pytest.mark.asyncio
async def test_network_http_session_pool_reuses_and_closes():
    net = NetworkService({"network": {"transport": "direct", "force_ipv4": True}})
    s1 = await net.get_http_session()
    s2 = await net.get_http_session()
    assert s1 is s2
    assert not s1.closed
    await net.stop()
    assert s1.closed


@pytest.mark.asyncio
async def test_security_origin_auth_stream_mode_gating_and_no_wildcard_stream_cors(tmp_path: Path):
    # 1. Stream mode (enable_settings=False) must NOT expose /api/network/proxies or /api/network/diagnose
    set_api_key("wave2-key", require_for_external=False)
    b = Broadcaster()
    app_stream = build_app(b, {"server": {"host": "127.0.0.1", "port": 8787}}, enable_settings=False)
    assert b.last_theme == {"type": "theme_update", "theme": "glacial-harmony"}

    async with TestClient(TestServer(app_stream)) as client:
        headers = {"Authorization": "Bearer wave2-key"}
        assert (await client.get("/api/network/proxies", headers=headers)).status == 404
        assert (await client.post("/api/network/diagnose", headers=headers, json={})).status == 404

        # Same-origin Origin header (without Referer) must satisfy auth_middleware
        origin = str(client.make_url("/")).rstrip("/")
        notify_resp = await client.post(
            "/notify",
            headers={"Origin": origin},
            json={"type": "status", "state": "main"},
        )
        assert notify_resp.status == 200

        # /api/media/stream/{yt_id} must NOT emit Access-Control-Allow-Origin: *
        async def _vid_handler(_req: web.Request) -> web.Response:
            return web.Response(body=b"1234567890", content_type="video/mp4")

        upstream_app = web.Application()
        upstream_app.router.add_get("/vid", _vid_handler)
        upstream_srv = TestServer(upstream_app)
        await upstream_srv.start_server()
        try:
            net_srv = app_stream[NETWORK_SERVICE_KEY]
            fake_stream = ResolvedYouTubeStream(
                yt_id="dQw4w9WgXcQ",
                stream_url=str(upstream_srv.make_url("/vid")),
                title="Test",
                duration=10,
                content_type="video/mp4",
                transport_used="direct",
                expires_at=9e12,
            )
            with patch.object(net_srv, "extract_youtube_stream", AsyncMock(return_value=fake_stream)):
                s_resp = await client.get("/api/media/stream/dQw4w9WgXcQ")
                assert s_resp.status == 200
                assert "Access-Control-Allow-Origin" not in s_resp.headers
        finally:
            await upstream_srv.close()


def test_donatex_prunes_stale_active_music_by_yt():
    from adapters.donatex import DonateXAdapter

    adapter = DonateXAdapter("tok", AsyncMock())
    adapter._active_music_by_yt["stale123456"] = ("old-did", time.monotonic() - 1000.0)
    adapter._active_music_by_yt["fresh123456"] = ("new-did", time.monotonic())
    adapter._prune_recent_donations()
    assert "stale123456" not in adapter._active_music_by_yt
    assert "fresh123456" in adapter._active_music_by_yt


@pytest.mark.asyncio
async def test_tts_test_force_bypasses_dnd():
    b = Broadcaster()
    b.dnd_active = True
    b.init_tts({"mode": "off"})
    delivered: list[dict] = []

    async def capture(payload: dict) -> None:
        delivered.append(payload)

    b.broadcast = capture  # type: ignore[method-assign]
    with patch("core.broadcaster.yandex_tts.generate", AsyncMock(return_value=b"OggS-fake")):
        b.enqueue_tts("Tester", "Привет", force=True)
        await asyncio.sleep(0.05)
        await b.stop_tts()

    assert any(msg.get("type") == "tts_speak" for msg in delivered)
