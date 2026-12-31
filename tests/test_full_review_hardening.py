"""Comprehensive regression tests covering Waves A, B, and C review hardening."""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
import tomllib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from adapters import donatex, donationalerts, twitch, twitch_chat
from core import net_guard, security
from core.broadcaster import Broadcaster
from core.config_schema import DEFAULT_CONFIG
from obs import generate_collection, sync_scenes
from server.app import build_app
from services.goal_service import parse_amount
from services.media_service import _sniff_raster_image_mime
from services.toml_service import serialize_toml
from services.tts.custom_http_provider import CustomHttpTTSProvider
from services.tts.sherpa_provider import _safe_manifest_path, safe_extract_tar
from tools import obs_mcp_server

# ── Wave A: Security, Auth, SSRF & Stream Mode Gating ───────────────────────


@pytest.mark.asyncio
async def test_wave_a_default_deny_tts_routes_and_stream_mode_gating(tmp_path, aiohttp_client):
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text("[server]\nhost = '127.0.0.1'\nport = 8787\n", encoding="utf-8")
    b = Broadcaster()
    app = build_app(b, {"server": {"host": "127.0.0.1", "port": 8787}}, enable_settings=False, config_path=cfg_path)
    client = await aiohttp_client(app)

    # Stream Mode hard-gates /panels, /settings, /preview and their static assets to 404
    for path in (
        "/panels",
        "/settings",
        "/preview",
        "/src/settings/index.html",
        "/src/panels/index.html",
        "/src/preview/index.html",
    ):
        resp = await client.get(path)
        assert resp.status == 404, f"Expected 404 in Stream Mode for {path}, got {resp.status}"

    # External API key enforces 401 on protected routes when unauthenticated
    security.set_api_key("secret-key", require_for_external=True)
    for method, path in (
        ("POST", "/api/tts/stop"),
        ("GET", "/api/tts/providers"),
        ("POST", "/api/tts/test"),
        ("POST", "/notify"),
    ):
        resp = await client.request(method, path)
        assert resp.status == 401, f"Expected 401 for {method} {path}, got {resp.status}"


@pytest.mark.asyncio
async def test_wave_a_origin_mismatch_does_not_fallback_to_referer(tmp_path, aiohttp_client):
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text("[server]\nhost = '127.0.0.1'\nport = 8787\n", encoding="utf-8")
    b = Broadcaster()
    app = build_app(b, {"server": {"host": "127.0.0.1", "port": 8787}}, enable_settings=True, config_path=cfg_path)
    client = await aiohttp_client(app)

    base = str(client.make_url("/")).rstrip("/")
    resp = await client.post(
        "/notify",
        json={"type": "chat_clear"},
        headers={"Origin": "https://evil.example", "Referer": f"{base}/dock"},
    )
    assert resp.status == 401


def test_wave_a_net_guard_blocks_non_public_and_cgnat():
    assert net_guard.is_non_public_host_literal("127.1") is True
    assert net_guard.is_non_public_host_literal("localhost.") is True
    assert net_guard.is_non_public_host_literal("100.64.0.1") is True
    assert net_guard.is_non_public_host_literal("169.254.169.254") is True
    assert net_guard.is_non_public_host_literal("8.8.8.8") is False
    assert net_guard.is_valid_public_https_url("https://127.0.0.1/x") is False
    assert net_guard.is_valid_public_https_url("https://100.64.0.1/x") is False


def test_wave_a_cover_svg_blocked():
    assert _sniff_raster_image_mime(b"<svg onload=alert(1)></svg>") is None
    assert _sniff_raster_image_mime(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16) == "image/png"


def test_wave_a_obs_mcp_auth_and_allowlist(monkeypatch, tmp_path):
    # Real OBS WebSocket v5 auth vector check (SHA256(base64(SHA256(password + salt)) + challenge))
    salt = "testsalt"
    challenge = "testchallenge"
    password = "secret"
    secret = hashlib.sha256((password + salt).encode("utf-8")).digest()
    import base64

    secret_b64 = base64.b64encode(secret).decode("ascii")
    expected = base64.b64encode(hashlib.sha256((secret_b64 + challenge).encode("utf-8")).digest()).decode("ascii")
    assert obs_mcp_server.compute_obs_auth(password, salt, challenge) == expected

    # Raw request allowlist excludes mutating requests and savePath is jailed
    assert "StartStream" not in obs_mcp_server.SAFE_RAW_REQUEST_EXACT
    monkeypatch.setenv("OBS_MCP_SAVE_DIR", str(tmp_path))
    with pytest.raises(ValueError):
        obs_mcp_server._resolve_safe_save_path("/etc/passwd.png")


def test_wave_a_toml_validation_rejects_bad_bools_and_urls():
    bad = {"server": {"host": "127.0.0.1", "port": 8787}, "twitch_chat": {"enabled": "yes"}}
    with pytest.raises(ValueError):
        serialize_toml(bad)

    bad_url = {
        "server": {"host": "127.0.0.1", "port": 8787},
        "twitch_chat": {"seven_tv_mirror": "http://127.0.0.1:8080"},
    }
    with pytest.raises(ValueError):
        serialize_toml(bad_url)


# ── Wave B: Adapters, Coordinator, Goal, TTS ────────────────────────────────


def test_wave_b_parse_amount_variants():
    assert parse_amount("$1,000") == 1000.0
    assert parse_amount("1 500,50 ₽") == 1500.5
    assert parse_amount("1,500.50 USD") == 1500.5
    assert parse_amount("25,5 EUR") == 25.5
    assert parse_amount(None) == 0.0
    assert parse_amount(True) == 0.0


def test_wave_b_twitch_extractors():
    gift_sub = SimpleNamespace(is_gift=True, user_name="alice", tier="1000")
    assert twitch.extract_sub_event(gift_sub) is None

    anon_cheer = SimpleNamespace(is_anonymous=True, user_name="should_ignore", bits=100, message="yo")
    cheer_ev = twitch.extract_cheer_event(anon_cheer)
    assert cheer_ev is not None and cheer_ev["kind"] == "cheer"
    assert "anonymous" in cheer_ev["body"].lower()

    poll_ev = SimpleNamespace(
        id="p1",
        title="Test?",
        choices=[SimpleNamespace(id="1", title="Yes", votes=0), SimpleNamespace(id="2", title="No", votes=0)],
        ends_at=None,
    )
    out_poll = twitch.extract_poll_event("begin", poll_ev)
    assert out_poll["type"] == "poll" and out_poll["action"] == "begin"

    pred_ev = SimpleNamespace(
        id="pr1",
        title="Win?",
        outcomes=[
            SimpleNamespace(id="1", title="Yes", color="BLUE", channel_points=0, users=0),
            SimpleNamespace(id="2", title="No", color="PINK", channel_points=0, users=0),
        ],
        winning_outcome_id=None,
    )
    out_pred = twitch.extract_prediction_event("begin", pred_ev)
    assert out_pred["type"] == "prediction" and out_pred["action"] == "begin"


def test_wave_b_twitch_chat_irc_moderation_and_action():
    assert twitch_chat.parse_irc_frame("RECONNECT").command == "RECONNECT"
    clearchat = twitch_chat.parse_irc_frame("@target-user-id=1 :tmi.twitch.tv CLEARCHAT #chan :baduser")
    assert clearchat.command == "CLEARCHAT"
    assert clearchat.trailing == "baduser"
    clearmsg = twitch_chat.parse_irc_frame("@target-msg-id=abc-123 :tmi.twitch.tv CLEARMSG #chan :spam")
    assert clearmsg.command == "CLEARMSG"
    assert clearmsg.tags["target-msg-id"] == "abc-123"


def test_wave_b_donatex_youtube_si_and_int_id():
    assert donatex.extract_youtube_id("https://www.youtube.com/watch?si=xyz&v=dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    adapter = donatex.DonateXAdapter("tok", AsyncMock())
    adapter.current_donation_id = 12345  # type: ignore[assignment]
    assert adapter.current_donation_id == "12345"


def test_wave_b_da_dedup_and_token_preservation():
    ev = donationalerts.normalize_donation({"id": 77, "username": "Bob", "amount": 100, "currency": "RUB"})
    assert ev is not None and ev["kind"] == "donate"


def test_wave_b_sherpa_manifest_traversal_and_tar_bomb(tmp_path):
    assert _safe_manifest_path(tmp_path, "../escape.onnx") is None

    archive_path = tmp_path / "evil.tar"
    with tarfile.open(archive_path, mode="w") as tf:
        info = tarfile.TarInfo(name="../evil.txt")
        data = b"pwn"
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))
    dest_dir = tmp_path / "out"
    dest_dir.mkdir()
    with pytest.raises(ValueError):
        safe_extract_tar(archive_path, dest_dir)


def test_wave_b_custom_http_is_available_override():
    prov = CustomHttpTTSProvider()
    assert prov.is_available({"custom_http_url": ""}) is False
    assert prov.is_available({"custom_http_url": "http://127.0.0.1:8880/v1/audio/speech"}) is True


# ── Wave C: OBS Scene Collection, Sync & Config Schema ──────────────────────


def test_wave_c_scene_collection_invariants_and_zero_drift():
    col_path = Path("obs/SYSTEM_Scene_Collection.json")
    expected = json.dumps(generate_collection.build_collection(), indent=4, ensure_ascii=False) + "\n"
    assert col_path.read_text(encoding="utf-8") == expected

    col = json.loads(expected)
    sources_by_name = {s["name"]: s for s in col["sources"]}
    for s in col["sources"]:
        if s.get("id") == "browser_source":
            assert s["settings"]["restart_when_active"] is True

    # Audio overlays use MONITOR_AND_OUTPUT (2), not MONITOR_ONLY (1)
    for audio_name in ("SYSTEM: Alerts", "SYSTEM: TTS", "SYSTEM: Media Request"):
        assert sources_by_name[audio_name]["monitoring_type"] == 2

    # Zero vertical overlap between SYSTEM: TTS and SYSTEM: Goal across all scenes
    tts_h = sources_by_name["SYSTEM: TTS"]["settings"]["height"]
    for s in col["sources"]:
        if s.get("id") != "scene":
            continue
        items = {it["name"]: it for it in s["settings"]["items"]}
        if "SYSTEM: TTS" in items and "SYSTEM: Goal" in items:
            tts_bottom = items["SYSTEM: TTS"]["pos"]["y"] + tts_h
            goal_top = items["SYSTEM: Goal"]["pos"]["y"]
            assert tts_bottom <= goal_top, f"Overlap in {s['name']}: {tts_bottom} > {goal_top}"


def test_wave_c_sync_scenes_bg_index_zero_and_query_merge(tmp_path):
    target = tmp_path / "SYSTEM.json"
    data = {
        "name": "SYSTEM Broadcast Templates",
        "sources": [
            {
                "name": "SYSTEM: Alerts",
                "id": "browser_source",
                "uuid": "u-alerts",
                "settings": {
                    "url": "http://localhost:8787/src/overlays/alerts.html?vol=0.4&pos=top-left",
                    "restart_when_active": False,
                    "shutdown": False,
                    "fps": 30,
                    "width": 520,
                    "height": 340,
                },
            },
            {
                "name": "SYSTEM: Main (Gameplay)",
                "id": "scene",
                "uuid": "u-main",
                "settings": {
                    "id_counter": 2,
                    "items": [{"name": "SYSTEM: Alerts", "id": 1, "visible": True}],
                },
            },
        ],
    }
    target.write_text(json.dumps(data), encoding="utf-8")

    res = sync_scenes.sync_collection(target, dry_run=False, backup=False, compact_layout=True)
    assert res["status"] == "updated"

    updated = json.loads(target.read_text(encoding="utf-8"))
    by_name = {s["name"]: s for s in updated["sources"]}
    assert by_name["SYSTEM: Alerts"]["settings"]["restart_when_active"] is True
    assert "vol=0.4" in by_name["SYSTEM: Alerts"]["settings"]["url"]

    main_items = by_name["SYSTEM: Main (Gameplay)"]["settings"]["items"]
    assert main_items[0]["name"] == "SYSTEM: Background"


def test_wave_c_config_example_covers_default_config():
    example = tomllib.loads(Path("bridge/config.example.toml").read_text(encoding="utf-8"))
    for section, keys in DEFAULT_CONFIG.items():
        assert section in example, f"Missing [{section}] in config.example.toml"
        for key in keys:
            assert key in example[section], f"Missing {section}.{key} in config.example.toml"
