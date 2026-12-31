#!/usr/bin/env python3
"""SYSTEM — OBS Broadcast Templates unified aiohttp server & WebSocket bridge."""

import argparse
import asyncio
import logging
import secrets
import signal
import sys
from pathlib import Path

from aiohttp import web
from tomllib import load as toml_load

# Ensure bridge directory and project root are on sys.path for direct script execution
sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))

from core.adapter_manager import AdapterManager, watch
from core.broadcaster import Broadcaster
from core.security import API_KEY, configure_allowed_host, set_api_key
from server.app import MEDIA_SERVICE_KEY, NETWORK_SERVICE_KEY, build_app
from services import yandex_tts
from services.goal_service import parse_amount
from services.network_service import NetworkService
from services.sound_service import get_sounds_catalog, save_sounds_catalog
from services.toml_service import serialize_toml, toml_escape

log = logging.getLogger("bridge")

__all__ = [
    "Broadcaster",
    "AdapterManager",
    "build_app",
    "parse_amount",
    "toml_escape",
    "serialize_toml",
    "get_sounds_catalog",
    "save_sounds_catalog",
    "watch",
    "API_KEY",
    "yandex_tts",
]


async def main() -> None:
    parser = argparse.ArgumentParser(description="SYSTEM alerts bridge")
    parser.add_argument("--config", default=str(Path(__file__).parent / "config.toml"))
    parser.add_argument(
        "--settings", action="store_true", help="Enable web settings panel and configuration API"
    )
    parser.add_argument(
        "--open-browser", action="store_true", help="Open default web browser to dashboard on start"
    )
    args = parser.parse_args()

    config_path = Path(args.config).resolve()
    if not config_path.exists():
        log.error("config not found: %s (copy config.example.toml)", config_path)
        sys.exit(1)
    for sensitive_path in (config_path, config_path.with_name(f"{config_path.name}.bak")):
        if sensitive_path.exists():
            try:
                sensitive_path.chmod(0o600)
            except OSError as exc:
                log.warning("could not restrict permissions on %s: %s", sensitive_path, exc)
    with open(config_path, "rb") as handle:
        config = toml_load(handle)

    server_cfg = config.get("server", {})
    host = str(server_cfg.get("host", "127.0.0.1")).strip() or "127.0.0.1"
    port = int(server_cfg.get("port", 8787))

    log.info("initializing bridge on http://%s:%d...", host, port)

    # Generate session API key for protecting state-changing endpoints
    session_key = secrets.token_urlsafe(24)
    is_loopback = host in ("127.0.0.1", "localhost", "::1")
    configure_allowed_host(host, port=port)
    set_api_key(session_key, require_for_external=not is_loopback)

    broadcaster = Broadcaster()
    network_service = NetworkService(config)
    adapter_mgr = AdapterManager(
        broadcaster.broadcast,
        network_service=network_service,
        data_dir=config_path.parent,
    )

    # Wire the complete application graph BEFORE starting background services and adapters
    app = build_app(
        broadcaster=broadcaster,
        config=config,
        enable_settings=args.settings,
        adapter_mgr=adapter_mgr,
        config_path=config_path,
        network_service=network_service,
    )
    if args.settings:
        log.info("SETTINGS MODE ACTIVE: web dashboard at http://%s:%d/settings", host, port)
    else:
        log.info("STREAM MODE ACTIVE: lightweight broadcast server (use --settings to configure)")

    network_service = app.get(NETWORK_SERVICE_KEY)
    media_service = app.get(MEDIA_SERVICE_KEY)

    # Start dependencies before adapters and HTTP/WS listener
    if network_service:
        await network_service.start()
    if media_service and media_service.enabled:
        await media_service.start()
    await adapter_mgr.start_all(config)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, host, port)
    await site.start()
    log.info("unified server ready at ws://%s:%d/events", host, port)

    loop = asyncio.get_running_loop()
    stop_event = asyncio.Event()

    if args.open_browser:
        import webbrowser

        browser_host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
        if ":" in browser_host and not browser_host.startswith("["):
            browser_host = f"[{browser_host}]"
        target_url = f"http://{browser_host}:{port}/settings" if args.settings else f"http://{browser_host}:{port}/dock"
        if not is_loopback:
            from urllib.parse import urlencode

            target_url = f"{target_url}?{urlencode({'key': session_key})}"
        loop.call_later(0.6, webbrowser.open, target_url)
    if not is_loopback:
        log.info("API key required for external access: %s", session_key)

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass  # Windows doesn't support add_signal_handler

    try:
        await stop_event.wait()
    except (asyncio.CancelledError, KeyboardInterrupt):
        pass
    finally:
        log.info("shutting down...")
        # Strict reverse shutdown order: adapters -> broadcaster tasks/WS -> media -> network -> runner
        await adapter_mgr.stop_all()
        for t in list(broadcaster._background_tasks):
            t.cancel()
        if broadcaster._background_tasks:
            try:
                await asyncio.wait_for(
                    asyncio.gather(*broadcaster._background_tasks, return_exceptions=True),
                    timeout=1.5,
                )
            except asyncio.TimeoutError:
                pass
        for ws in list(broadcaster.clients):
            try:
                await ws.close()
            except Exception:
                pass
        if media_service:
            await media_service.stop()
        if network_service:
            await network_service.stop()
        try:
            await asyncio.wait_for(runner.cleanup(), timeout=2.0)
        except Exception:
            pass
        log.info("shutdown complete")


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] [%(name)s] %(message)s",
        datefmt="%H:%M:%S",
    )
    # Silence repetitive HTTP polling access logs (such as GET /health every 3s)
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)

    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
    except Exception:
        log.exception("fatal server error")
        raise SystemExit(1) from None
