"""WebSocket event streaming and notification endpoints."""

import logging

from aiohttp import web

log = logging.getLogger("bridge.routes.events")

CLIENT_COMMAND_TYPES = frozenset(
    {
        "alert_replay",
        "alert_skip",
        "dnd_control",
        "media_finished",
        "media_request_ended",
        "media_control",
        "tts_stop",
        "tts_test",
    }
)


def register_events_routes(app: web.Application, broadcaster) -> None:
    """Register /events (WebSocket) and /notify (HTTP alert dispatch) endpoints."""

    async def events_handler(request: web.Request) -> web.WebSocketResponse:
        return await broadcaster.attach(request)

    async def notify_handler(request: web.Request) -> web.Response:
        if request.content_length is not None and request.content_length > 1024 * 1024:
            return web.json_response({"error": "payload too large"}, status=413)
        raw = await request.read()
        if len(raw) > 1024 * 1024:
            return web.json_response({"error": "payload too large"}, status=413)
        try:
            import json as _json

            payload = _json.loads(raw)
        except Exception:
            return web.json_response({"error": "invalid json"}, status=400)
        if not isinstance(payload, dict):
            return web.json_response({"error": "object expected"}, status=400)

        # Route all privileged client commands through Broadcaster.handle_client_event()
        if payload.get("type") in CLIENT_COMMAND_TYPES:
            await broadcaster.handle_client_event(payload)
            return web.json_response({"ok": True})

        await broadcaster.broadcast(payload)
        return web.json_response({"ok": True})

    app.router.add_get("/events", events_handler)
    app.router.add_post("/notify", notify_handler)
