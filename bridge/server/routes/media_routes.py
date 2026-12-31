"""Media playback control, drisnya link resolver, 7TV emote proxy, YouTube relay, and network diagnostics."""

import asyncio
import logging
import sys
import time

import aiohttp
from aiohttp import web

from services.network_service import (
    YOUTUBE_ID_RE,
    detect_local_proxies,
    detect_system_dpi_bypass,
    is_valid_proxy_url,
    run_youtube_diagnostic,
)
from services.seven_tv_service import (
    fetch_7tv_raw,
    get_7tv_cdn_base,
    resolve_drisnya_media,
)

log = logging.getLogger("bridge.routes.media")


def register_media_routes(
    app: web.Application,
    broadcaster,
    config: dict,
    media_service=None,
    media_coordinator=None,
    network_service=None,
    adapter_mgr=None,
    enable_settings: bool = False,
) -> None:
    """Register media resolver, 7TV proxy, album art, stream relay, and playback control endpoints."""

    async def resolve_media_handler(request: web.Request) -> web.Response:
        url = request.query.get("url", "")
        if not url:
            return web.json_response({"url": ""}, headers={"Access-Control-Allow-Origin": "*"})
        resolved = await resolve_drisnya_media(url, network_service=network_service)
        return web.json_response({"url": resolved}, headers={"Access-Control-Allow-Origin": "*"})

    def _get_7tv_cfg() -> tuple[str, str]:
        tc_cfg = config.get("twitch_chat", {})
        source = str(tc_cfg.get("seven_tv_source", "direct")).strip().lower()
        mirror = str(tc_cfg.get("seven_tv_mirror", "https://enhanced.jeetbot.cc")).strip().rstrip("/")
        return source, mirror

    async def get_7tv_config_handler(request: web.Request) -> web.Response:
        tv_source, tv_mirror = _get_7tv_cfg()
        cdn = get_7tv_cdn_base(tv_source, tv_mirror)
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
        data, cdn, _mode = await fetch_7tv_raw(
            "v3/emote-sets/global",
            source=tv_source,
            mirror=tv_mirror,
            network_service=network_service,
        )
        if data is not None:
            return web.Response(
                body=data,
                content_type="application/json",
                headers={
                    "Access-Control-Allow-Origin": "*",
                    "X-7TV-CDN-Base": cdn,
                },
            )
        return web.json_response({"emotes": []}, headers={"Access-Control-Allow-Origin": "*"})

    async def proxy_7tv_channel_handler(request: web.Request) -> web.Response:
        room_id = request.match_info["room_id"]
        if not room_id.isdigit():
            return web.json_response({"error": "invalid room_id"}, status=400)
        tv_source, tv_mirror = _get_7tv_cfg()
        data, cdn, _mode = await fetch_7tv_raw(
            f"v3/users/twitch/{room_id}",
            source=tv_source,
            mirror=tv_mirror,
            network_service=network_service,
        )
        if data is not None:
            return web.Response(
                body=data,
                content_type="application/json",
                headers={
                    "Access-Control-Allow-Origin": "*",
                    "X-7TV-CDN-Base": cdn,
                },
            )
        return web.json_response({}, headers={"Access-Control-Allow-Origin": "*"})

    async def media_skip_handler(request: web.Request) -> web.Response:
        if media_coordinator:
            result = await media_coordinator.skip_current()
        else:
            if adapter_mgr is not None:
                skipped = await adapter_mgr.skip_media_track()
            else:
                from adapters import donatex

                skipped = await donatex.skip_track()
            await broadcaster.broadcast({"type": "media_control", "action": "skip"})
            result = {"ok": bool(skipped), "donatex_skipped": bool(skipped), "scope": "request"}
        return web.json_response(result)

    async def donation_skip_handler(request: web.Request) -> web.Response:
        if adapter_mgr is not None:
            await adapter_mgr.skip_donations()
        else:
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
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'none'; sandbox",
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
        elif media_service and media_service.enabled:
            if action in ("play", "resume"):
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
        net_status = network_service.get_public_status() if network_service else {}
        return web.json_response(
            {
                "youtubeDomain": domain,
                "configured": configured,
                "playbackMode": net_status.get("playbackMode", config.get("network", {}).get("playback_mode", "auto")),
                "ytDlpAvailable": bool(net_status.get("ytDlpAvailable", False)),
                "transport": net_status.get("transport", config.get("network", {}).get("transport", "auto")),
            },
            headers={"Access-Control-Allow-Origin": "*"},
        )

    async def media_stream_handler(request: web.Request) -> web.StreamResponse:
        """Relay a YouTube videoplayback stream to OBS HTML5 <video> with HTTP Range support."""
        yt_id = request.match_info["yt_id"]
        if not YOUTUBE_ID_RE.match(yt_id):
            return web.json_response({"error": "invalid youtube id"}, status=400)
        if not network_service:
            return web.json_response({"error": "network service unavailable"}, status=503)

        force_refresh = False
        for attempt in range(2):
            try:
                resolved = await network_service.extract_youtube_stream(
                    yt_id, force_refresh=force_refresh
                )
            except ValueError as exc:
                return web.json_response({"error": str(exc)}, status=400)
            except Exception as exc:
                log.warning("stream resolve failed for %s: %s", yt_id, exc)
                return web.json_response({"error": f"stream unavailable: {exc}"}, status=502)

            # Honor YouTube's server-enforced available_at / sefc=1 activation window (typically ~5s)
            avail_mono = getattr(resolved, "available_at_mono", 0.0)
            if avail_mono > 0.0:
                wait_sec = avail_mono - time.monotonic()
            else:
                wait_sec = resolved.available_at - time.time()
            if wait_sec > 0:
                await asyncio.sleep(min(wait_sec + 0.15, 20.0))

            req_headers = dict(resolved.http_headers)
            range_hdr = request.headers.get("Range")
            if range_hdr:
                req_headers["Range"] = range_hdr

            timeout = aiohttp.ClientTimeout(total=None, sock_connect=12, sock_read=30)
            try:
                session = await network_service.get_http_session()
                async with session.get(
                    resolved.stream_url,
                    headers=req_headers,
                    proxy=resolved.proxy_url or None,
                    timeout=timeout,
                    allow_redirects=False,
                ) as upstream:
                    if upstream.status in (403, 410) and attempt == 0:
                        network_service.invalidate_stream_cache(yt_id)
                        force_refresh = True
                        continue
                    if upstream.status >= 400:
                        return web.json_response(
                            {"error": f"upstream returned HTTP {upstream.status}"},
                            status=502,
                        )

                    # Same-origin only: omit Access-Control-Allow-Origin wildcard on stream relay
                    out_headers = {
                        "Content-Type": upstream.headers.get("Content-Type", resolved.content_type),
                        "Accept-Ranges": upstream.headers.get("Accept-Ranges", "bytes"),
                        "Cache-Control": "no-store",
                        "X-System-Transport": resolved.transport_used,
                    }
                    for passthrough in ("Content-Length", "Content-Range"):
                        if passthrough in upstream.headers:
                            out_headers[passthrough] = upstream.headers[passthrough]

                    resp = web.StreamResponse(status=upstream.status, headers=out_headers)
                    await resp.prepare(request)
                    try:
                        async for chunk in upstream.content.iter_chunked(65536):
                            if not chunk:
                                continue
                            await resp.write(chunk)
                        await resp.write_eof()
                    except (
                        ConnectionResetError,
                        BrokenPipeError,
                        aiohttp.ClientConnectionResetError,
                    ):
                        pass
                    except asyncio.CancelledError:
                        raise
                    return resp
            except asyncio.CancelledError:
                raise
            except ConnectionResetError:
                return web.Response(status=499)
            except Exception as exc:
                if attempt == 0:
                    network_service.invalidate_stream_cache(yt_id)
                    force_refresh = True
                    continue
                log.warning("stream relay error for %s: %s", yt_id, exc)
                return web.json_response({"error": f"relay failed: {exc}"}, status=502)

        return web.json_response({"error": "relay failed"}, status=502)

    async def network_proxies_handler(request: web.Request) -> web.Response:
        detected = await detect_local_proxies()
        status = network_service.get_public_status() if network_service else {}
        dpi = status.get("systemDpiBypass") if status else await asyncio.to_thread(detect_system_dpi_bypass)
        return web.json_response(
            {
                "detected_proxies": detected,
                "system_dpi_bypass": dpi,
                "status": status,
            }
        )

    async def network_diagnose_handler(request: web.Request) -> web.Response:
        try:
            body = await request.json() if request.can_read_body else {}
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        net_cfg = config.get("network", {})
        proxy_url = str(body.get("proxy_url", net_cfg.get("proxy_url", ""))).strip()
        if proxy_url and not is_valid_proxy_url(proxy_url):
            return web.json_response({"error": "invalid proxy_url"}, status=400)
        force_ipv4 = bool(body.get("force_ipv4", net_cfg.get("force_ipv4", True)))
        report = await run_youtube_diagnostic(
            configured_proxy=proxy_url,
            force_ipv4=force_ipv4,
        )
        return web.json_response(report)

    app.router.add_get("/api/resolve-media", resolve_media_handler)
    app.router.add_get("/api/7tv/config", get_7tv_config_handler)
    app.router.add_get("/api/7tv/global", proxy_7tv_global_handler)
    app.router.add_get("/api/7tv/channel/{room_id}", proxy_7tv_channel_handler)
    app.router.add_get("/api/media/cover", media_cover_handler)
    app.router.add_get("/api/media/status", media_status_handler)
    app.router.add_get("/api/media/config", media_config_handler)
    app.router.add_get("/api/media/stream/{yt_id}", media_stream_handler)
    app.router.add_post("/api/media/control", media_control_handler)
    app.router.add_post("/api/media/skip", media_skip_handler)
    app.router.add_post("/api/donations/skip", donation_skip_handler)
    app.router.add_post("/api/tts/stop", tts_stop_handler)

    if enable_settings:
        app.router.add_get("/api/network/proxies", network_proxies_handler)
        app.router.add_post("/api/network/diagnose", network_diagnose_handler)
