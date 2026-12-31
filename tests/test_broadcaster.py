import asyncio
import json

import pytest
from aiohttp import web

from bridge.alerts_bridge import Broadcaster


@pytest.mark.asyncio
async def test_broadcaster_chat_history_buffer():
    b = Broadcaster()
    assert len(b.chat_history) == 0

    # Add 35 chat messages
    for i in range(35):
        await b.broadcast({"type": "chat", "user": f"user_{i}", "text": f"message {i}"})

    # Circular buffer maxlen=30: only the last 30 messages should remain
    assert len(b.chat_history) == 30
    assert b.chat_history[0]["user"] == "user_5"
    assert b.chat_history[-1]["user"] == "user_34"

    # chat_clear should wipe the buffer
    await b.broadcast({"type": "chat_clear"})
    assert len(b.chat_history) == 0


@pytest.mark.asyncio
async def test_broadcaster_caches_and_delivers_on_attach(aiohttp_client):
    b = Broadcaster()
    b.last_sounds_config = {"type": "sounds_update", "masterVolume": 0.8, "sounds": {}}
    await b.broadcast({"type": "chat", "user": "voki", "text": "hello stream"})

    app = web.Application()

    async def ws_handler(request):
        return await b.attach(request)

    app.router.add_get("/events", ws_handler)
    client = await aiohttp_client(app)

    async with client.ws_connect("/events") as ws:
        # Client should receive cached dnd_status, sounds_update, and chat_history
        received_types = []
        for _ in range(3):
            raw = await ws.receive_str()
            data = json.loads(raw)
            received_types.append(data.get("type"))

        assert "dnd_status" in received_types
        assert "sounds_update" in received_types
        assert "chat_history" in received_types


@pytest.mark.asyncio
async def test_broadcaster_connection_limit(aiohttp_client):
    b = Broadcaster()
    # Force client set to 50
    b.clients = set(range(50))

    app = web.Application()

    async def ws_handler(request):
        return await b.attach(request)

    app.router.add_get("/events", ws_handler)
    client = await aiohttp_client(app)

    # 51st client should receive HTTP 503
    resp = await client.get("/events")
    assert resp.status == 503
    text = await resp.text()
    assert "Too many connections" in text


@pytest.mark.asyncio
async def test_broadcaster_cswsh_origin_protection(aiohttp_client):
    b = Broadcaster()
    app = web.Application()
    app.router.add_get("/events", b.attach)
    client = await aiohttp_client(app)

    # 1. Foreign origin must be rejected with 403 Forbidden
    evil_resp = await client.get("/events", headers={"Origin": "http://evil-hacker.com"})
    assert evil_resp.status == 403
    assert "Origin not allowed" in (await evil_resp.text())

    # 2. Localhost origin must be allowed
    origin = str(client.make_url("/")).rstrip("/")
    async with client.ws_connect("/events", headers={"Origin": origin}) as ws:
        assert not ws.closed

    # 3. No origin (OBS Browser Source native) must be allowed
    async with client.ws_connect("/events") as ws:
        assert not ws.closed


@pytest.mark.asyncio
async def test_broadcaster_client_events_handling(aiohttp_client):
    b = Broadcaster()
    b.init_tts({"mode": "all"})
    # Put something in TTS queue
    b._tts_queue.append({"username": "u1", "text": "t1", "voice": "ermil", "show_card": False})
    assert len(b._tts_queue) == 1

    app = web.Application()
    app.router.add_get("/events", b.attach)
    client = await aiohttp_client(app)

    async with client.ws_connect("/events") as ws:
        # Client sends tts_stop event without Origin: connection is read-only.
        await ws.send_str(json.dumps({"type": "tts_stop"}))
        await asyncio.sleep(0.05)
        # Unauthenticated native clients cannot execute privileged commands.
        assert len(b._tts_queue) == 1


@pytest.mark.asyncio
async def test_broadcaster_normalizes_untyped_alerts_before_topic_filtering(aiohttp_client):
    """Real adapter alerts (even without explicit type='alert') must reach topic-filtered overlays."""
    from adapters.donationalerts import normalize_donation
    from adapters.twitch import normalize_twitch

    b = Broadcaster()
    b.init_goal({"enabled": True, "title": "Goal", "current": 100.0, "target": 1000.0, "currency": "RUB"})

    app = web.Application()
    app.router.add_get("/events", b.attach)
    client = await aiohttp_client(app)

    # Exact topic filter used by src/overlays/alerts.html
    async with client.ws_connect("/events?topics=theme_update,alert,alert_skip,sounds_update") as ws:
        # 1. Raw legacy payload without explicit type="alert"
        await b.broadcast({"kind": "raid", "body": "raider_legacy · 15 viewers"})
        msg1 = json.loads(await asyncio.wait_for(ws.receive_str(), timeout=2.0))
        assert msg1["type"] == "alert"
        assert msg1["kind"] == "raid"
        assert msg1["title"] == "RAID"
        assert b.last_alert["title"] == "RAID"

        # 2. Twitch EventSub raid payload
        await b.broadcast(normalize_twitch("raid", "vokiry_friend", "42 viewers"))
        msg2 = json.loads(await asyncio.wait_for(ws.receive_str(), timeout=2.0))
        assert msg2["type"] == "alert"
        assert msg2["kind"] == "raid"
        assert msg2["title"] == "RAID"
        assert "42 viewers" in msg2["body"]

        # 3. DonationAlerts real donation payload (must deliver + update donation goal)
        await b.broadcast(
            normalize_donation({"username": "donor1", "amount": 250, "currency": "RUB", "message": "gg"})
        )
        msg3 = json.loads(await asyncio.wait_for(ws.receive_str(), timeout=2.0))
        assert msg3["type"] == "alert"
        assert msg3["kind"] == "donate"
        assert msg3["title"] == "DONATION"
        assert b.last_goal["current"] == 350.0
