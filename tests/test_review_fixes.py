"""Regression tests for findings identified during the full-project code review."""

from __future__ import annotations

import io
import json
import zipfile
from tomllib import loads as toml_loads

import pytest
from aiohttp import FormData

from adapters.donationalerts import consume_oauth_state, create_oauth_state
from adapters.twitch_chat import parse_irc_message, unescape_ircv3_tag
from bridge.alerts_bridge import Broadcaster, build_app, parse_amount, serialize_toml
from obs import sync_scenes
from services import backup_service
from services.lyrics_service import LyricsService
from services.sound_service import save_sounds_catalog


def _referer(client, path: str = "/settings") -> dict[str, str]:
    return {"Referer": str(client.make_url(path))}


def test_toml_vip_voices_quotes_special_nicknames():
    cfg = {
        "server": {"host": "127.0.0.1", "port": 8787},
        "tts": {
            "mode": "all",
            "vip_voices": {
                "bad nick = evil": "robot",
                "user.name": "krosh",
                "кириллица": "shitova.us",
            },
            "endpoint": "wss://custom.example/ws",
        },
        "donatex": {
            "enabled": False,
            "token": "tok",
            "api_key": "legacy-key",
        },
    }
    toml_str = serialize_toml(cfg)
    parsed = toml_loads(toml_str)
    assert parsed["tts"]["vip_voices"]["bad nick = evil"] == "robot"
    assert parsed["tts"]["vip_voices"]["user.name"] == "krosh"
    assert parsed["tts"]["vip_voices"]["кириллица"] == "shitova.us"
    assert parsed["tts"]["endpoint"] == "wss://custom.example/ws"
    assert parsed["donatex"]["api_key"] == "legacy-key"


def test_parse_amount_edge_cases():
    assert parse_amount(True) == 0.0
    assert parse_amount(False) == 0.0
    assert parse_amount(float("nan")) == 0.0
    assert parse_amount(float("inf")) == 0.0
    assert parse_amount("1,500.50 USD") == 1500.5
    assert parse_amount("1.500,50 EUR") == 1500.5
    assert parse_amount("1,000,000 RUB") == 1000000.0


def test_backup_rejects_spoofed_zip_file_size(monkeypatch):
    monkeypatch.setattr(backup_service, "MAX_MEMBER_BYTES", 64)

    class FakeArchive:
        def open(self, _info, _mode="r"):
            return io.BytesIO(b"A" * 512)

    info = zipfile.ZipInfo("config.toml")
    info.file_size = 10  # spoofed small size

    with pytest.raises(ValueError, match="too large"):
        backup_service._read_member(FakeArchive(), info, remaining_total=128)


@pytest.mark.asyncio
async def test_post_config_validates_before_mutating_and_preserves_masked_secrets(aiohttp_client, tmp_path):
    cfg_path = tmp_path / "config.toml"
    bak_path = tmp_path / "config.toml.bak"
    cfg_path.write_text('[server]\nhost = "127.0.0.1"\nport = 8787\n', encoding="utf-8")
    bak_path.write_text("original-backup", encoding="utf-8")

    live_config = {
        "server": {"host": "127.0.0.1", "port": 8787},
        "twitch": {"enabled": False, "client_id": "cid", "client_secret": "real-tw-secret"},
        "donatex": {"enabled": False, "token": "real-dx-token", "api_key": "real-dx-key"},
        "goal": {"enabled": True, "title": "Goal", "current": 100.0, "target": 1000.0, "currency": "RUB"},
    }
    broadcaster = Broadcaster()
    app = build_app(broadcaster, live_config, enable_settings=True, config_path=cfg_path)
    client = await aiohttp_client(app)

    # 1. Invalid target returns 400 and does NOT mutate live state or overwrite .bak
    bad_res = await client.post(
        "/api/config",
        json={"goal": {"target": -50}},
        headers=_referer(client),
    )
    assert bad_res.status == 400
    assert live_config["goal"]["target"] == 1000.0
    assert bak_path.read_text(encoding="utf-8") == "original-backup"

    # 2. GET /api/config masks donatex.api_key too
    get_res = await client.get("/api/config", headers=_referer(client))
    assert get_res.status == 200
    body = await get_res.json()
    assert body["config"]["donatex"]["token"] == "********"
    assert body["config"]["donatex"]["api_key"] == "********"

    # 3. Round-tripping masked secrets does NOT overwrite real secrets
    ok_res = await client.post(
        "/api/config",
        json={
            "twitch": {"client_secret": "********"},
            "donatex": {"token": "********", "api_key": "********"},
        },
        headers=_referer(client),
    )
    assert ok_res.status == 200
    assert live_config["twitch"]["client_secret"] == "real-tw-secret"
    assert live_config["donatex"]["token"] == "real-dx-token"
    assert live_config["donatex"]["api_key"] == "real-dx-key"


@pytest.mark.asyncio
async def test_da_oauth_csrf_state_and_dynamic_redirect_uri(aiohttp_client, monkeypatch):
    config = {
        "server": {"host": "127.0.0.1", "port": 9999},
        "donationalerts": {"enabled": True, "client_id": "da_cid", "client_secret": "da_secret"},
    }
    broadcaster = Broadcaster()
    app = build_app(broadcaster, config, enable_settings=True)
    client = await aiohttp_client(app)

    # /api/da/auth-url requires same-origin / auth
    unauth = await client.get("/api/da/auth-url")
    assert unauth.status == 401

    auth_res = await client.get("/api/da/auth-url", headers=_referer(client))
    assert auth_res.status == 200
    url = (await auth_res.json())["url"]
    assert "localhost%3A9999%2Fapi%2Fda%2Fcallback" in url
    assert "state=" in url

    # Callback without valid state is rejected
    bad_cb = await client.get("/api/da/callback?code=abc123&state=forged")
    assert bad_cb.status == 400

    # Callback with valid state succeeds and consumes the state
    captured = {}

    async def fake_exchange(cid, secret, redirect_uri, code):
        captured.update(
            {"cid": cid, "secret": secret, "redirect_uri": redirect_uri, "code": code}
        )
        return {"access_token": "tok"}

    from adapters import donationalerts

    monkeypatch.setattr(donationalerts, "exchange_da_code", fake_exchange)
    valid_state = create_oauth_state()
    ok_cb = await client.get(f"/api/da/callback?code=goodcode&state={valid_state}")
    assert ok_cb.status == 200
    assert captured["redirect_uri"] == "http://localhost:9999/api/da/callback"
    assert captured["code"] == "goodcode"

    # Replaying the same state fails
    assert consume_oauth_state(valid_state) is False


@pytest.mark.asyncio
async def test_7tv_channel_proxy_rejects_non_numeric_room_id(aiohttp_client):
    app = build_app(Broadcaster(), {"server": {"host": "127.0.0.1", "port": 8787}}, enable_settings=True)
    client = await aiohttp_client(app)

    res = await client.get("/api/7tv/channel/not-a-number")
    assert res.status == 400
    res_trav = await client.get("/api/7tv/channel/123%2F..%2Fadmin")
    assert res_trav.status == 400


def test_ircv3_unescape_single_pass_and_parse():
    # \\s in IRCv3 is an escaped backslash followed by literal 's', NOT backslash + space
    assert unescape_ircv3_tag(r"foo\\sbar\sbaz\:qux") == r"foo\sbar baz;qux"
    line = r"@display-name=User\sOne;color=#FFFFFF;badges=broadcaster/1 :userone!userone@tmi.twitch.tv PRIVMSG #mychan :hello"
    parsed = parse_irc_message(line, "mychan")
    assert parsed is not None
    assert parsed["user"] == "User One"
    assert parsed["text"] == "hello"


def test_persist_goal_current_scoped_to_goal_section(tmp_path):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '[other]\ncurrent = 999.0\n\n[goal]\nenabled = true\ncurrent = 10.0\ntarget = 100.0\n',
        encoding="utf-8",
    )
    b = Broadcaster()
    b.init_goal({"enabled": True, "current": 42.5, "target": 100.0}, cfg_file)
    b._persist_goal_current()
    parsed = toml_loads(cfg_file.read_text(encoding="utf-8"))
    assert parsed["other"]["current"] == 999.0
    assert parsed["goal"]["current"] == 42.5


def test_sound_catalog_sanitizes_path_traversal(tmp_path):
    data = save_sounds_catalog(
        tmp_path,
        {"donate": "../../etc/passwd", "raid": "../../etc/raid.wav", "sub": "sub.wav"},
        0.5,
    )
    assert "donate" not in data["sounds"]
    assert data["sounds"]["raid"]["file"] == "../sounds/raid.wav"
    assert data["sounds"]["sub"]["file"] == "../sounds/sub.wav"


def test_sync_scenes_persists_settings_only_updates(tmp_path):
    from obs.generate_collection import build_collection

    col = build_collection()
    # Mutate fps on an existing SYSTEM source so only settings differ
    for src in col["sources"]:
        if src.get("name") == "SYSTEM: Alerts":
            src["settings"]["fps"] = 30
            break
    target = tmp_path / "SYSTEM.json"
    target.write_text(json.dumps(col), encoding="utf-8")

    res = sync_scenes.sync_collection(target, dry_run=False, backup=False)
    assert res["status"] == "updated"
    assert "SYSTEM: Alerts" in res["settings_updated"]
    reloaded = json.loads(target.read_text(encoding="utf-8"))
    alerts_src = next(s for s in reloaded["sources"] if s.get("name") == "SYSTEM: Alerts")
    assert alerts_src["settings"]["fps"] == 60


@pytest.mark.asyncio
async def test_lyrics_service_does_not_cache_network_errors(tmp_path, monkeypatch):
    service = LyricsService(cache_dir=tmp_path / "lyrics_cache")

    class BrokenSession:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            raise OSError("temporary outage")

        async def __aexit__(self, *args):
            return False

    import services.lyrics_service as ls_mod

    monkeypatch.setattr(ls_mod.aiohttp, "ClientSession", BrokenSession)
    res = await service.get_lyrics("Artist", "Track")
    assert res["source"] == "none"
    # Must NOT have written a permanent negative cache file on transient failure
    assert list((tmp_path / "lyrics_cache").glob("*.json")) == []


@pytest.mark.asyncio
async def test_backup_import_broadcasts_valid_sounds_schema_and_goal(aiohttp_client, tmp_path, monkeypatch):
    monkeypatch.setattr(sync_scenes, "get_default_obs_path", lambda: tmp_path / "no_obs.json")
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text('[server]\nhost = "127.0.0.1"\nport = 8787\n', encoding="utf-8")

    b = Broadcaster()
    seen: list[dict] = []
    orig_broadcast = b.broadcast

    async def spy_broadcast(payload: dict):
        seen.append(payload)
        await orig_broadcast(payload)

    b.broadcast = spy_broadcast  # type: ignore[method-assign]
    app = build_app(b, {"server": {"host": "127.0.0.1", "port": 8787}}, enable_settings=True, config_path=cfg_path)
    client = await aiohttp_client(app)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "config.toml",
            '[server]\nhost = "127.0.0.1"\nport = 8787\n'
            '[goal]\nenabled = true\ntitle = "Restored Goal"\ncurrent = 500.0\ntarget = 2000.0\ncurrency = "RUB"\n',
        )
    form = FormData()
    form.add_field("file", buf.getvalue(), filename="backup.zip", content_type="application/zip")
    res = await client.post("/api/backup/import", data=form, headers=_referer(client))
    assert res.status == 200

    goal_msgs = [m for m in seen if m.get("type") == "goal_update"]
    assert any(m.get("title") == "Restored Goal" and m.get("current") == 500.0 for m in goal_msgs)

    sound_msgs = [m for m in seen if m.get("type") == "sounds_update"]
    assert sound_msgs
    for entry in sound_msgs[-1]["sounds"].values():
        assert isinstance(entry, dict)
        assert "file" in entry


@pytest.mark.asyncio
async def test_ending_card_config_broadcast_and_toml(aiohttp_client, tmp_path):
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text('[server]\nhost = "127.0.0.1"\nport = 8787\n', encoding="utf-8")

    b = Broadcaster()
    live_cfg = {
        "server": {"host": "127.0.0.1", "port": 8787},
        "twitch_chat": {"enabled": True, "channel": "my_stream"},
    }
    app = build_app(b, live_cfg, enable_settings=True, config_path=cfg_path)
    # Default twitch link auto-derived from twitch_chat.channel
    assert b.last_ending_config is not None
    assert b.last_ending_config["twitch"] == "twitch.tv/my_stream"

    client = await aiohttp_client(app)
    res = await client.post(
        "/api/config",
        json={
            "ending": {
                "message": "see you soon",
                "next_stream": "sat 19:00",
                "twitch": "twitch.tv/vokiry",
                "discord": "discord.gg/vokiry",
            }
        },
        headers=_referer(client),
    )
    assert res.status == 200
    assert b.last_ending_config["message"] == "see you soon"
    assert b.last_ending_config["next_stream"] == "sat 19:00"
    assert b.last_ending_config["discord"] == "discord.gg/vokiry"

    parsed = toml_loads(cfg_path.read_text(encoding="utf-8"))
    assert parsed["ending"]["message"] == "see you soon"
    assert parsed["ending"]["discord"] == "discord.gg/vokiry"


@pytest.mark.asyncio
async def test_preview_route_only_in_settings_mode(aiohttp_client):
    app_stream = build_app(Broadcaster(), {"server": {"host": "127.0.0.1", "port": 8787}}, enable_settings=False)
    client_stream = await aiohttp_client(app_stream)
    res_off = await client_stream.get("/preview", allow_redirects=False)
    assert res_off.status == 404

    app_cfg = build_app(Broadcaster(), {"server": {"host": "127.0.0.1", "port": 8787}}, enable_settings=True)
    client_cfg = await aiohttp_client(app_cfg)
    res_on = await client_cfg.get("/preview", allow_redirects=False)
    assert res_on.status == 302
    assert res_on.headers["Location"] == "/src/preview/index.html"


def test_sync_scenes_compact_layout_migration_preserves_user_sources(tmp_path):
    legacy = {
        "name": "SYSTEM Broadcast Templates",
        "sources": [
            {
                "name": "SYSTEM: State [Main]",
                "id": "browser_source",
                "uuid": "legacy-state-main",
                "settings": {
                    "url": "http://localhost:8787/src/overlays/scene-indicator.html?state=main&pos=top-left",
                    "width": 1920,
                    "height": 1080,
                    "fps": 60,
                    "shutdown": False,
                },
            },
            {
                "name": "SYSTEM: Goal",
                "id": "browser_source",
                "uuid": "legacy-goal",
                "settings": {
                    "url": "http://localhost:8787/src/overlays/goal.html?pos=bottom-left",
                    "width": 1920,
                    "height": 1080,
                    "fps": 60,
                    "shutdown": False,
                },
            },
            {
                "name": "DroidCam OBS",
                "id": "droidcam_obs",
                "uuid": "user-cam",
                "settings": {},
            },
            {
                "name": "SYSTEM: Main (Gameplay)",
                "id": "scene",
                "uuid": "scene-main",
                "settings": {
                    "id_counter": 5,
                    "items": [
                        {"name": "DroidCam OBS", "id": 1, "visible": True, "pos": {"x": 10.0, "y": 20.0}},
                        {"name": "SYSTEM: State [Main]", "id": 2, "visible": False, "pos": {"x": 0.0, "y": 0.0}},
                        {"name": "SYSTEM: Goal", "id": 3, "visible": True, "pos": {"x": 0.0, "y": 0.0}},
                    ],
                },
            },
        ],
    }
    target = tmp_path / "SYSTEM.json"
    target.write_text(json.dumps(legacy), encoding="utf-8")

    # 1. Default sync (compact_layout=False) MUST NOT shrink legacy 1080p Goal without ?fit=1
    sync_scenes.sync_collection(target, dry_run=False, backup=False, compact_layout=False)
    after_default = json.loads(target.read_text(encoding="utf-8"))
    goal_default = next(s for s in after_default["sources"] if s["name"] == "SYSTEM: Goal")
    assert goal_default["settings"]["width"] == 1920
    assert goal_default["settings"]["height"] == 1080

    # 2. Compact migration upgrades Goal + consolidates State [Main] -> State, preserving visibility & DroidCam
    res = sync_scenes.sync_collection(target, dry_run=False, backup=False, compact_layout=True)
    assert res["status"] == "updated"
    migrated = json.loads(target.read_text(encoding="utf-8"))

    names = [s["name"] for s in migrated["sources"]]
    assert "DroidCam OBS" in names
    assert "SYSTEM: State" in names
    assert "SYSTEM: State [Main]" not in names

    goal_compact = next(s for s in migrated["sources"] if s["name"] == "SYSTEM: Goal")
    assert goal_compact["settings"]["width"] == 440
    assert goal_compact["settings"]["height"] == 124
    assert "fit=1" in goal_compact["settings"]["url"]

    main_scene = next(s for s in migrated["sources"] if s["name"] == "SYSTEM: Main (Gameplay)")
    cam_item = next(it for it in main_scene["settings"]["items"] if it["name"] == "DroidCam OBS")
    assert cam_item["pos"] == {"x": 10.0, "y": 20.0}
    state_item = next(it for it in main_scene["settings"]["items"] if it["name"] == "SYSTEM: State")
    assert state_item["visible"] is False  # preserved user visibility
    assert state_item["pos"] == {"x": 48.0, "y": 44.0}
    assert state_item["pos_rel"]["x"] == pytest.approx((48.0 - 960.0) / 540.0)
    assert state_item["pos_rel"]["y"] == pytest.approx((44.0 - 540.0) / 540.0)

