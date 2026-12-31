"""Application factory assembling middlewares, services, and route modules."""

import asyncio
import json
import logging
from pathlib import Path

from aiohttp import web

from core.broadcaster import Broadcaster
from core.media_coordinator import MediaCoordinator
from core.security import auth_middleware, make_stream_mode_guard_middleware, no_cache_middleware
from server.routes.auth_routes import register_auth_routes
from server.routes.config_routes import register_config_routes
from server.routes.events_routes import register_events_routes
from server.routes.media_routes import register_media_routes
from server.routes.static_routes import register_static_routes
from server.routes.system_routes import register_system_routes
from server.routes.tts_routes import register_tts_routes
from services.media_service import MediaService
from services.network_service import NetworkService

log = logging.getLogger("bridge.server.app")


MEDIA_SERVICE_KEY = web.AppKey("media_service", object)
MEDIA_COORDINATOR_KEY = web.AppKey("media_coordinator", object)
NETWORK_SERVICE_KEY = web.AppKey("network_service", object)


def build_app(
    broadcaster: Broadcaster,
    config: dict,
    enable_settings: bool = False,
    adapter_mgr=None,
    config_path: Path | None = None,
    media_service: MediaService | None = None,
    media_coordinator: MediaCoordinator | None = None,
    network_service: NetworkService | None = None,
) -> web.Application:
    """Build and configure the aiohttp web application."""
    project_root = Path(__file__).parent.parent.parent
    src_dir = project_root / "src"
    target_config_path = config_path or (project_root / "bridge" / "config.toml")
    target_backup_path = target_config_path.with_name(f"{target_config_path.name}.bak")

    # Initialize Media Service, Media Coordinator & Network Service
    config_lock = asyncio.Lock()
    broadcaster.bind_config(config, config_lock)
    net_srv = network_service or NetworkService(config)
    media_srv = media_service or MediaService(broadcaster, config, network_service=net_srv)
    if getattr(media_srv, "network_service", None) is None:
        media_srv.network_service = net_srv
    media_coord = media_coordinator or MediaCoordinator(
        media_srv,
        broadcaster,
        auto_pause=bool(config.get("media", {}).get("auto_pause", True)),
        adapter_mgr=adapter_mgr,
    )
    if media_coord.adapter_mgr is None and adapter_mgr is not None:
        media_coord.adapter_mgr = adapter_mgr
    broadcaster.media_coordinator = media_coord
    broadcaster.adapter_mgr = adapter_mgr
    if adapter_mgr is not None and getattr(adapter_mgr, "network_service", None) is None:
        adapter_mgr.network_service = net_srv

    # 1. Pre-cache sound catalog
    sounds_json_path = src_dir / "sounds" / "sounds.json"
    if sounds_json_path.exists():
        try:
            raw_sounds = json.loads(sounds_json_path.read_text(encoding="utf-8"))
            broadcaster.last_sounds_config = {
                "type": "sounds_update",
                "sounds": raw_sounds.get("sounds", {}),
                "masterVolume": raw_sounds.get("masterVolume", 0.7),
            }
        except Exception:
            pass

    # 2. Pre-cache chat config
    tc_cfg_init = config.get("twitch_chat", {})
    broadcaster.last_chat_config = {
        "type": "chat_config",
        "fadeSeconds": int(tc_cfg_init.get("fade_seconds", 45)),
    }

    # 3. Pre-cache donation goal
    goal_cfg = dict(config.get("goal", {}))
    broadcaster.init_goal(goal_cfg, broadcaster.config_path or target_config_path)

    # 4. Initialize TTS
    tts_cfg = dict(config.get("tts", {}))
    broadcaster.init_tts(tts_cfg)

    # 5. Initialize Appearance, Theme & Ending Card (always emit canonical default theme)
    broadcaster.init_appearance(config.get("appearance", {}))
    broadcaster.init_ending(config.get("ending"), tc_cfg_init.get("channel", ""))

    adapter_states = {
        name: bool(config.get(name, {}).get("enabled"))
        for name in ("twitch", "twitch_chat", "donationalerts", "donatex")
    }

    # 6. Create web application with security middlewares
    app = web.Application(
        middlewares=[
            make_stream_mode_guard_middleware(enable_settings),
            auth_middleware,
            no_cache_middleware,
        ],
        client_max_size=64 * 1024 * 1024,
    )

    # 7. Register modular routes
    register_static_routes(app, src_dir, enable_settings)
    register_events_routes(app, broadcaster)
    register_system_routes(
        app=app,
        broadcaster=broadcaster,
        config=config,
        adapter_mgr=adapter_mgr,
        adapter_states=adapter_states,
        project_root=project_root,
        src_dir=src_dir,
        target_config_path=target_config_path,
        target_backup_path=target_backup_path,
        enable_settings=enable_settings,
        media_service=media_srv,
        media_coordinator=media_coord,
        network_service=net_srv,
        config_lock=config_lock,
    )
    register_config_routes(
        app=app,
        broadcaster=broadcaster,
        config=config,
        adapter_mgr=adapter_mgr,
        project_root=project_root,
        src_dir=src_dir,
        target_config_path=target_config_path,
        target_backup_path=target_backup_path,
        enable_settings=enable_settings,
        media_service=media_srv,
        media_coordinator=media_coord,
        network_service=net_srv,
        adapter_states=adapter_states,
        config_lock=config_lock,
    )
    register_media_routes(
        app=app,
        broadcaster=broadcaster,
        config=config,
        media_service=media_srv,
        media_coordinator=media_coord,
        network_service=net_srv,
        adapter_mgr=adapter_mgr,
        enable_settings=enable_settings,
    )
    register_auth_routes(app, config, enable_settings, config_path=target_config_path)
    register_tts_routes(app, broadcaster, project_root, enable_settings)

    app[MEDIA_SERVICE_KEY] = media_srv
    app[MEDIA_COORDINATOR_KEY] = media_coord
    app[NETWORK_SERVICE_KEY] = net_srv

    async def _cleanup_services(_app: web.Application) -> None:
        broadcaster.tts_service.unload_all()
        await media_srv.stop()
        await net_srv.stop()

    app.on_cleanup.append(_cleanup_services)

    return app
