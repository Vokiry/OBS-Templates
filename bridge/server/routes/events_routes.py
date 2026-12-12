"""WebSocket event streaming and notification endpoints."""

import logging

from aiohttp import web

log = logging.getLogger("bridge.routes.events")


def register_events_routes(app: web.Application, broadcaster) -> None:
    """Register /events (WebSocket) and /notify (HTTP alert dispatch) endpoints."""

    async def events_handler(request: web.Request) -> web.WebSocketResponse:
        return await broadcaster.attach(request)

    async def notify_handler(request: web.Request) -> web.Response:
        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"error": "invalid json"}, status=400)
        if not isinstance(payload, dict):
            return web.json_response({"error": "object expected"}, status=400)

        # Route privileged client commands through the same implementation as WS.
        if payload.get("type") in {"alert_replay", "dnd_control", "media_finished", "media_request_ended"}:
            await broadcaster.handle_client_event(payload)
            return web.json_response({"ok": True})

        # Handle media skip directly if requested
        if payload.get("type") == "media_control" and payload.get("action") == "skip":
            if broadcaster.media_coordinator:
                await broadcaster.media_coordinator.skip_current()
                return web.json_response({"ok": True})
            from adapters import donatex

            await donatex.skip_track()
        elif payload.get("type") == "alert_skip":
            from adapters import donatex, donationalerts

            await donatex.skip_donation()
            await donationalerts.skip_donation()
        elif payload.get("type") == "tts_stop":
            await broadcaster.stop_tts()
            return web.json_response({"ok": True})
        elif payload.get("type") == "tts_test":
            broadcaster.enqueue_tts(
                username=str(payload.get("user") or "Tester"),
                text=str(payload.get("text") or "Проверка синтеза речи."),
                force=True,
                force_voice=str(payload["voice"]) if payload.get("voice") is not None else None,
                force_speed=str(payload["speed"]) if payload.get("speed") is not None else None,
                force_emotion=str(payload["emotion"]) if payload.get("emotion") is not None else None,
            )
            return web.json_response({"ok": True})

        await broadcaster.broadcast(payload)
        return web.json_response({"ok": True})

    app.router.add_get("/events", events_handler)
    app.router.add_post("/notify", notify_handler)
