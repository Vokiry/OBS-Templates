"""Media playback control, drisnya link resolver, 7TV emote proxy, and album art routes."""

import sys

import aiohttp
from aiohttp import web


def register_media_routes(
    app: web.Application,
    broadcaster,
    config: dict,
    media_service=None,
    media_coordinator=None,
) -> None:
    """Register media resolver, 7TV proxy, album art, and playback control endpoints."""

    async def resolve_media_handler(request: web.Request) -> web.Response:
        url = request.query.get("url", "")
        if not url:
            return web.json_response({"url": ""}, headers={"Access-Control-Allow-Origin": "*"})
        from adapters.twitch_chat import resolve_drisnya_media

        resolved = await resolve_drisnya_media(url)
        return web.json_response({"url": resolved}, headers={"Access-Control-Allow-Origin": "*"})

    def _get_7tv_cfg() -> tuple[str, str]:
        tc_cfg = config.get("twitch_chat", {})
        source = str(tc_cfg.get("seven_tv_source", "direct")).strip().lower()
        mirror = str(tc_cfg.get("seven_tv_mirror", "https://enhanced.jeetbot.cc")).strip().rstrip("/")
        return source, mirror

    async def get_7tv_config_handler(request: web.Request) -> web.Response:
        tv_source, tv_mirror = _get_7tv_cfg()
        cdn = (
            "https://cdn.7tv.app/emote" if tv_source != "mirror" else f"{tv_mirror}/https://cdn.7tv.app/emote"
        )
        return web.json_response(
            {
                "source": tv_source,
                "cdnBase": cdn,
                "mirror": tv_mirror,
            },
            headers={"Access-Control-Allow-Origin": "*"},
        )

    async def proxy_7tv_global_handler(request: web.Request) -> web.Response:
        tv_source, tv_mirror = _get_7tv_cfg()
        direct_url = "https://7tv.io/v3/emote-sets/global"
        mirror_url = f"{tv_mirror}/https://7tv.io/v3/emote-sets/global"

        if tv_source == "mirror":
            urls = [(mirror_url, f"{tv_mirror}/https://cdn.7tv.app/emote")]
        elif tv_source == "direct":
            urls = [(direct_url, "https://cdn.7tv.app/emote")]
        else:  # auto
            urls = [
                (direct_url, "https://cdn.7tv.app/emote"),
                (mirror_url, f"{tv_mirror}/https://cdn.7tv.app/emote"),
            ]

        for u, cdn in urls:
            try:
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3.5)) as s:
                    async with s.get(u) as resp:
                        if resp.status == 200:
                            data = await resp.read()
                            return web.Response(
                                body=data,
                                content_type="application/json",
                                headers={
                                    "Access-Control-Allow-Origin": "*",
                                    "X-7TV-CDN-Base": cdn,
                                },
                            )
            except Exception:
                pass
        return web.json_response({"emotes": []}, headers={"Access-Control-Allow-Origin": "*"})

    async def proxy_7tv_channel_handler(request: web.Request) -> web.Response:
        room_id = request.match_info["room_id"]
        if not room_id.isdigit():
            return web.json_response({"error": "invalid room_id"}, status=400)
        tv_source, tv_mirror = _get_7tv_cfg()
        direct_url = f"https://7tv.io/v3/users/twitch/{room_id}"
        mirror_url = f"{tv_mirror}/https://7tv.io/v3/users/twitch/{room_id}"

        if tv_source == "mirror":
            urls = [(mirror_url, f"{tv_mirror}/https://cdn.7tv.app/emote")]
        elif tv_source == "direct":
            urls = [(direct_url, "https://cdn.7tv.app/emote")]
        else:  # auto
            urls = [
                (direct_url, "https://cdn.7tv.app/emote"),
                (mirror_url, f"{tv_mirror}/https://cdn.7tv.app/emote"),
            ]

        for u, cdn in urls:
            try:
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=3.5)) as s:
                    async with s.get(u) as resp:
                        if resp.status == 200:
                            data = await resp.read()
                            return web.Response(
                                body=data,
                                content_type="application/json",
                                headers={
                                    "Access-Control-Allow-Origin": "*",
                                    "X-7TV-CDN-Base": cdn,
                                },
                            )
            except Exception:
                pass
        return web.json_response({}, headers={"Access-Control-Allow-Origin": "*"})

    async def media_skip_handler(request: web.Request) -> web.Response:
        if media_coordinator:
            result = await media_coordinator.skip_current()
        else:
            from adapters import donatex

            skipped = await donatex.skip_track()
            await broadcaster.broadcast({"type": "media_control", "action": "skip"})
            result = {"ok": bool(skipped), "donatex_skipped": bool(skipped), "scope": "request"}
        return web.json_response(result)

    async def donation_skip_handler(request: web.Request) -> web.Response:
        from adapters import donatex, donationalerts

        await donatex.skip_donation()
        await donationalerts.skip_donation()
        await broadcaster.broadcast({"type": "alert_skip"})
        return web.json_response({"ok": True})

    async def tts_stop_handler(request: web.Request) -> web.Response:
        await broadcaster.stop_tts()
        return web.json_response({"ok": True})

    async def media_cover_handler(request: web.Request) -> web.Response:
        if not media_service:
            return web.Response(status=404, text="Media service not active")
        cover_bytes, mime = await media_service.get_cover_bytes()
        if not cover_bytes:
            return web.Response(status=404, text="No cover art available")
        return web.Response(
            body=cover_bytes,
            content_type=mime,
            headers={
                "Access-Control-Allow-Origin": "*",
                "Cache-Control": "public, max-age=60",
            },
        )

    async def media_status_handler(request: web.Request) -> web.Response:
        status_data = {
            "enabled": bool(media_service and media_service.enabled),
            "platform": sys.platform,
            "track": media_service.last_track_state if media_service else {},
            "lyrics": media_service.last_lyrics_state if media_service else {},
            "mode": media_coordinator.current_mode if media_coordinator else "local",
        }
        return web.json_response(status_data, headers={"Access-Control-Allow-Origin": "*"})

    async def media_control_handler(request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            body = {}
        action = body.get("action", "toggle") if isinstance(body, dict) else "toggle"
        success = False
        outcome = {}
        if media_coordinator and media_coordinator.current_mode == "request":
            if action == "skip":
                outcome = await media_coordinator.skip_current()
                success = outcome["ok"]
            elif action in ("play", "pause", "resume", "toggle", "play-pause", "toggle_pause", "stop"):
                overlay_action = "toggle_pause" if action in ("toggle", "play-pause") else action
                if action == "play":
                    overlay_action = "resume"
                await broadcaster.broadcast({"type": "media_control", "action": overlay_action})
                success = True
        elif media_service:
            if action == "play":
                success = await media_service.play()
            elif action == "pause":
                success = await media_service.pause()
            elif action in ("toggle", "play-pause", "toggle_pause"):
                success = await media_service.toggle()
            elif action in ("next", "skip"):
                success = await media_service.next_track()
            elif action == "previous":
                success = await media_service.previous_track()
        return web.json_response({"ok": success, "action": action, **outcome})

    async def media_config_handler(request: web.Request) -> web.Response:
        media_cfg = config.get("media", {})
        configured = "youtube_domain" in media_cfg
        domain = str(media_cfg.get("youtube_domain", "youtube-nocookie.com"))
        if domain not in ("youtube.com", "youtube-nocookie.com"):
            domain = "youtube-nocookie.com"
        return web.json_response({"youtubeDomain": domain, "configured": configured})

    app.router.add_get("/api/resolve-media", resolve_media_handler)
    app.router.add_get("/api/7tv/config", get_7tv_config_handler)
    app.router.add_get("/api/7tv/global", proxy_7tv_global_handler)
    app.router.add_get("/api/7tv/channel/{room_id}", proxy_7tv_channel_handler)
    app.router.add_get("/api/media/cover", media_cover_handler)
    app.router.add_get("/api/media/status", media_status_handler)
    app.router.add_get("/api/media/config", media_config_handler)
    app.router.add_post("/api/media/control", media_control_handler)
    app.router.add_post("/api/media/skip", media_skip_handler)
    app.router.add_post("/api/donations/skip", donation_skip_handler)
    app.router.add_post("/api/tts/stop", tts_stop_handler)
