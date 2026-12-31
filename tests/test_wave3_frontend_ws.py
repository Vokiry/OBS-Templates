"""Wave 3 tests: WebSocket ?topics= filtering, overlay integrity, and frontend hygiene."""

import asyncio
import re
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from core.broadcaster import Broadcaster
from server.app import build_app

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = PROJECT_ROOT / "src"


async def _make_client(tmp_path: Path):
    cfg = tmp_path / "config.toml"
    cfg.write_text("[server]\nhost = '127.0.0.1'\nport = 8787\n", encoding="utf-8")
    broadcaster = Broadcaster()
    broadcaster.init_appearance({"theme": "mocha-teal"})
    broadcaster.init_goal(
        {"enabled": True, "title": "Mic", "current": 100.0, "target": 1000.0, "currency": "RUB"}
    )
    broadcaster.last_status = {"type": "status", "state": "main"}
    broadcaster.last_7tv_emotes = {"type": "7tv_emotes", "emotes": {"RainTime": "https://cdn.7tv.app/emote/1/2x.webp"}}
    broadcaster.last_twitch_badges = {"type": "twitch_badges", "badges": {"broadcaster/1": "https://example.test/b.png"}}
    broadcaster.last_now_playing = {"type": "now_playing", "available": True, "title": "Track"}
    broadcaster.chat_history.append({"type": "chat", "user": "alice", "text": "hello"})

    app = build_app(
        broadcaster=broadcaster,
        config={"server": {"host": "127.0.0.1", "port": 8787}},
        config_path=cfg,
        enable_settings=True,
    )
    server = TestServer(app)
    client = TestClient(server)
    await client.start_server()
    return client, broadcaster


async def _drain_json(ws, timeout: float = 0.15) -> list[dict]:
    items = []
    while True:
        try:
            items.append(await asyncio.wait_for(ws.receive_json(), timeout=timeout))
        except TimeoutError:
            break
    return items


@pytest.mark.asyncio
async def test_ws_topic_filtering_on_attach_and_broadcast(tmp_path):
    """Clients passing ?topics=... receive only subscribed cached and live events."""
    client, broadcaster = await _make_client(tmp_path)
    try:
        async with (
            client.ws_connect("/events?topics=theme_update,goal_update") as ws_filtered,
            client.ws_connect("/events") as ws_all,
        ):
            # Filtered client gets ONLY theme_update and goal_update on attach
            filtered_initial = [m["type"] for m in await _drain_json(ws_filtered)]
            assert set(filtered_initial) == {"theme_update", "goal_update"}

            # Unfiltered client gets all cached items on attach
            all_initial = {m["type"] for m in await _drain_json(ws_all)}
            assert {
                "status",
                "theme_update",
                "7tv_emotes",
                "twitch_badges",
                "chat_history",
                "goal_update",
                "now_playing",
            } <= all_initial

            # Broadcast irrelevant + relevant events
            await broadcaster.broadcast({"type": "chat", "user": "bob", "text": "hi"})
            await broadcaster.broadcast({"type": "tts_speak", "audio_b64": "AAAA", "nickname": "bob", "text": "hi"})
            await broadcaster.broadcast({"type": "now_playing", "available": True, "title": "Song 2"})
            await broadcaster.broadcast({"type": "goal_update", "enabled": True, "title": "Mic", "current": 250.0, "target": 1000.0, "currency": "RUB", "percent": 25.0})

            # Filtered client should receive ONLY goal_update
            got_filtered = await _drain_json(ws_filtered)
            assert len(got_filtered) == 1
            assert got_filtered[0]["type"] == "goal_update"
            assert got_filtered[0]["current"] == 250.0

            # Unfiltered client receives all 4 broadcasts in order
            got_all = [m["type"] for m in await _drain_json(ws_all)]
            assert got_all == ["chat", "tts_speak", "now_playing", "goal_update"]

        # Give server loop a tick to process close & verify cleanup
        await asyncio.sleep(0.05)
        assert len(broadcaster._client_topics) == 0
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_ws_empty_topics_param_subscribes_to_all(tmp_path):
    """An empty ?topics= parameter behaves like subscribing to all topics."""
    client, broadcaster = await _make_client(tmp_path)
    try:
        async with client.ws_connect("/events?topics=") as ws:
            received = {m["type"] for m in await _drain_json(ws)}
            assert {"chat_history", "goal_update", "theme_update", "now_playing"} <= received
    finally:
        await client.close()


def test_all_overlays_wire_api_client_and_system_ws():
    """Every overlay loads api-client.js before overlay.js and uses SystemWS without raw WebSocket."""
    overlay_htmls = sorted((SRC_DIR / "overlays").glob("*.html"))
    assert len(overlay_htmls) == 10

    for html_path in overlay_htmls:
        text = html_path.read_text("utf-8")
        api_idx = text.find("../components/api-client.js")
        ovl_idx = text.find('src="overlay.js"')
        assert api_idx != -1, f"{html_path.name} missing api-client.js"
        assert ovl_idx != -1, f"{html_path.name} missing overlay.js"
        assert api_idx < ovl_idx, f"{html_path.name} must load api-client.js before overlay.js"
        assert "new WebSocket(" not in text, f"{html_path.name} still uses raw WebSocket"
        assert "transitions.css" not in text
        assert "typography.css" not in text


def test_all_html_relative_assets_exist_on_disk():
    """No broken relative stylesheet or script links remain in any frontend HTML page."""
    html_files = list(SRC_DIR.rglob("*.html"))
    assert html_files
    asset_re = re.compile(r"""(?:href|src)=["']([^"']+\.(?:css|js))(?:\?[^"']*)?["']""")

    for html_path in html_files:
        text = html_path.read_text("utf-8")
        for rel in asset_re.findall(text):
            if rel.startswith(("http://", "https://", "/")):
                continue
            target = (html_path.parent / rel).resolve()
            assert target.exists(), f"{html_path.relative_to(PROJECT_ROOT)} references missing asset: {rel}"


def test_wave3_frontend_hygiene_and_dead_files_removed():
    """Dead CSS files are removed and no monkey-patch, backdrop-filter, or personal handles remain."""
    assert not (SRC_DIR / "components" / "transitions.css").exists()
    assert not (SRC_DIR / "base" / "typography.css").exists()

    overlay_js = (SRC_DIR / "overlays" / "overlay.js").read_text("utf-8")
    assert "OriginalWebSocket" not in overlay_js
    assert "window.SystemWS" in overlay_js

    settings_html = (SRC_DIR / "settings" / "index.html").read_text("utf-8")
    assert "btn-secondary" not in settings_html
    for section in ("doctor", "appearance", "chat-tts", "alerts-goal", "integrations", "media-network"):
        assert f'data-section="{section}"' in settings_html, f"Missing settings section: {section}"

    for path in SRC_DIR.rglob("*"):
        if not path.is_file() or path.suffix not in {".html", ".css", ".js"}:
            continue
        content = path.read_text("utf-8")
        assert "backdrop-filter" not in content, f"backdrop-filter found in {path}"
        assert "vk-cross" not in content, f"Removed crosshair class vk-cross found in {path}"
        assert not re.search(r"transition:\s*all\b", content), f"transition: all found in {path}"
        assert "vokkiry" not in content.lower(), f"personal handle found in {path}"
        assert "RTX 4070" not in content, f"personal GPU spec found in {path}"
        if path.name != "tokens.css":
            assert "rgba(99, 230, 190" not in content, f"hardcoded Classic accent rgba in {path}"
            assert "rgba(11, 15, 20" not in content, f"hardcoded Classic base rgba in {path}"


def test_vokiry_brandbook_compliance_hygiene():
    """Verify Vokiry Design System v1.0 (Swiss Obsidian / Glacial Harmony) invariants across src/."""
    # 1. Brand SVG assets, studio backdrop, and all woff2 fonts referenced by fonts.css exist on disk
    for asset in ("favicon.svg", "vokiry-mark.svg", "vokiry-mark-mono-light.svg", "vokiry-lockup.svg"):
        assert (SRC_DIR / "assets" / "brand" / asset).exists(), f"Missing brand asset: {asset}"
    assert (SRC_DIR / "assets" / "bg" / "studio-backdrop.webp").exists(), "Missing studio backdrop asset"

    fonts_css = (SRC_DIR / "base" / "fonts.css").read_text("utf-8")
    font_refs = sorted(set(re.findall(r"url\(\.\./(fonts/[^)]+\.woff2)\)", fonts_css)))
    assert len(font_refs) >= 40
    for rel_font in font_refs:
        assert (SRC_DIR / rel_font).exists(), f"Missing font file referenced in fonts.css: {rel_font}"

    # 2. Zero forbidden legacy fonts, fake telemetry, or diagonal 45deg stripes in src/
    for path in SRC_DIR.rglob("*"):
        if not path.is_file() or path.suffix not in {".html", ".css", ".js"}:
            continue
        content = path.read_text("utf-8")
        assert "Space Grotesk" not in content, f"Legacy Space Grotesk found in {path}"
        assert "IBM Plex" not in content, f"Legacy IBM Plex found in {path}"
        assert "0x7F45" not in content, f"Fake hex telemetry 0x7F45 found in {path}"
        assert "CH_01" not in content, f"Fake telemetry CH_01 found in {path}"
        assert "repeating-linear-gradient(45deg" not in content, f"Forbidden 45deg stripe found in {path}"

    # 3. Broadcast density + favicon on every OBS overlay
    for html_path in sorted((SRC_DIR / "overlays").glob("*.html")):
        content = html_path.read_text("utf-8")
        assert 'data-density="broadcast"' in content, f"{html_path.name} missing data-density=broadcast"
        assert "favicon.svg" in content, f"{html_path.name} missing favicon.svg"

    # 4. Cockpit density + Swiss Obsidian primitives + favicon on every web tool page
    cockpit_pages = [
        SRC_DIR / "settings" / "index.html",
        SRC_DIR / "dock" / "index.html",
        SRC_DIR / "panels" / "index.html",
        SRC_DIR / "preview" / "index.html",
        SRC_DIR / "transitions" / "preview.html",
    ]
    for page in cockpit_pages:
        content = page.read_text("utf-8")
        assert 'data-density="cockpit"' in content, f"{page} missing data-density=cockpit"
        assert "swiss-obsidian.css" in content, f"{page} missing swiss-obsidian.css"
        assert "favicon.svg" in content, f"{page} missing favicon.svg"

    # 5. Hero-only 1.5px top beam discipline: secondary overlays must not use --vk-grad-beam
    for comp in ("chat.css", "goal.css", "alerts.css", "tts.css"):
        css = (SRC_DIR / "components" / comp).read_text("utf-8")
        assert "--vk-grad-beam" not in css, f"Non-hero overlay {comp} must not render top hero beam"
    for hero in ("now-playing.css", "ending-card.css"):
        css = (SRC_DIR / "components" / hero).read_text("utf-8")
        assert "--vk-grad-beam" in css, f"Hero overlay {hero} missing --vk-grad-beam"
