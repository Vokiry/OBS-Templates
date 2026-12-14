"""System health, diagnostics, and backup export/import routes."""

import copy
import json
import logging
import sys
from pathlib import Path

from aiohttp import web

from services.backup_service import (
    commit_staged_restore,
    create_backup_zip,
    prepare_backup_restore,
    rollback_staged_restore,
)
from services.doctor_service import collect_doctor_diagnostics
from services.file_service import atomic_write_bytes
from services.sound_service import get_sounds_catalog

log = logging.getLogger("bridge.routes.system")


def register_system_routes(
    app: web.Application,
    broadcaster,
    config: dict,
    adapter_mgr,
    adapter_states: dict,
    project_root: Path,
    src_dir: Path,
    target_config_path: Path,
    target_backup_path: Path,
    enable_settings: bool,
    media_service=None,
    media_coordinator=None,
    network_service=None,
) -> None:
    """Register /health, /api/system/doctor, /api/backup/export, and /api/backup/import."""

    async def health_handler(request: web.Request) -> web.Response:
        statuses = (
            adapter_mgr.get_adapter_statuses()
            if adapter_mgr and hasattr(adapter_mgr, "get_adapter_statuses")
            else {
                name: {
                    "enabled": bool(adapter_states.get(name)),
                    "connected": bool(adapter_states.get(name)),
                    "status": "connected" if adapter_states.get(name) else "off",
                    "error": None,
                }
                for name in ("twitch", "twitch_chat", "donationalerts", "donatex")
            }
        )
        return web.json_response(
            {
                "status": "running",
                "overlays": len(broadcaster.clients),
                "adapters": {k: v["connected"] for k, v in statuses.items()},
                "adapter_details": statuses,
                "settings_enabled": enable_settings,
                "stream_stats": broadcaster.last_stream_stats,
                "state": broadcaster.last_status.get("state") if isinstance(broadcaster.last_status, dict) else None,
                "theme": broadcaster.current_theme,
                "dnd_active": broadcaster.dnd_active,
            }
        )

    async def doctor_handler(request: web.Request) -> web.Response:
        diag = collect_doctor_diagnostics(
            config=config,
            broadcaster=broadcaster,
            project_root=project_root,
            src_dir=src_dir,
            adapter_mgr=adapter_mgr,
            adapter_states=adapter_states,
            network_service=network_service,
        )
        return web.json_response(diag)

    async def export_backup_handler(request: web.Request) -> web.Response:
        zip_bytes, filename = create_backup_zip(project_root, target_config_path, src_dir)
        return web.Response(
            body=zip_bytes,
            content_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    async def import_backup_handler(request: web.Request) -> web.Response:
        if not request.content_type.startswith("multipart/"):
            return web.json_response({"error": "multipart content expected"}, status=400)
        try:
            reader = await request.multipart()
            field = await reader.next()
        except Exception:
            return web.json_response({"error": "failed to parse multipart data"}, status=400)
        if not field or not field.filename:
            return web.json_response({"error": "no backup file provided"}, status=400)

        data = await field.read()
        old_cfg = copy.deepcopy(config)
        previous = previous_modes = None
        obs_previous = obs_mode = None
        default_obs = None

        async def apply_runtime(cfg):
            config.clear()
            config.update(copy.deepcopy(cfg))
            broadcaster.init_goal(config.get("goal", {}), target_config_path)
            if broadcaster.last_goal:
                await broadcaster.broadcast(broadcaster.last_goal)
            broadcaster.init_tts(config.get("tts", {}))
            sounds_json_path = src_dir / "sounds" / "sounds.json"
            sounds_payload = None
            if sounds_json_path.exists():
                try:
                    raw_sounds = json.loads(sounds_json_path.read_text(encoding="utf-8"))
                    if isinstance(raw_sounds, dict) and isinstance(raw_sounds.get("sounds"), dict):
                        sounds_payload = {
                            "type": "sounds_update",
                            "sounds": raw_sounds.get("sounds", {}),
                            "masterVolume": float(raw_sounds.get("masterVolume", 0.7)),
                        }
                except Exception:
                    pass
            if sounds_payload is None:
                sounds_data = get_sounds_catalog(src_dir)
                sounds_payload = {
                    "type": "sounds_update",
                    "sounds": {
                        k: {"file": f"../sounds/{v}", "volume": 0.8}
                        for k, v in sounds_data.get("mapping", {}).items()
                    },
                    "masterVolume": sounds_data.get("masterVolume", 0.7),
                }
            await broadcaster.broadcast(sounds_payload)
            broadcaster.last_chat_config = {
                "type": "chat_config",
                "fadeSeconds": int(config.get("twitch_chat", {}).get("fade_seconds", 45)),
            }
            await broadcaster.broadcast(broadcaster.last_chat_config)
            broadcaster.init_appearance(config.get("appearance", {}))
            if broadcaster.last_theme:
                await broadcaster.broadcast(broadcaster.last_theme)
            broadcaster.init_ending(
                config.get("ending"), config.get("twitch_chat", {}).get("channel", "")
            )
            if broadcaster.last_ending_config:
                await broadcaster.broadcast(broadcaster.last_ending_config)
            if adapter_mgr:
                await adapter_mgr.reload_if_changed(config)
            if media_service:
                await media_service.reconfigure(config.get("media", {}))
                if media_coordinator:
                    media_coordinator.auto_pause_enabled = bool(config.get("media", {}).get("auto_pause", True))
            if network_service:
                await network_service.reconfigure(config.get("network", {}))
            net_status = network_service.get_public_status() if network_service else {}
            await broadcaster.broadcast({
                "type": "media_config",
                "youtubeDomain": config.get("media", {}).get("youtube_domain", "youtube-nocookie.com"),
                "playbackMode": net_status.get("playbackMode", config.get("network", {}).get("playback_mode", "auto")),
                "ytDlpAvailable": bool(net_status.get("ytDlpAvailable", False)),
                "transport": net_status.get("transport", config.get("network", {}).get("transport", "auto")),
            })

        try:
            new_cfg, staged = prepare_backup_restore(data, project_root, target_config_path, src_dir)
            previous, previous_modes = commit_staged_restore(staged, target_config_path, target_backup_path)
            if str(project_root) not in sys.path:
                sys.path.insert(0, str(project_root))
            from obs.sync_scenes import get_default_obs_path, sync_collection

            default_obs = get_default_obs_path()
            if default_obs.exists():
                obs_previous = default_obs.read_bytes()
                obs_mode = default_obs.stat().st_mode & 0o777
            try:
                await apply_runtime(new_cfg)
                if default_obs.exists():
                    sync_collection(default_obs, dry_run=False, backup=True)
            except Exception:
                rollback_staged_restore(staged, previous, previous_modes)
                if default_obs is not None:
                    if obs_previous is None:
                        default_obs.unlink(missing_ok=True)
                    else:
                        atomic_write_bytes(default_obs, obs_previous, mode=obs_mode or 0o600)
                try:
                    await apply_runtime(old_cfg)
                except Exception:
                    log.exception("failed to restore previous runtime after backup rollback")
                raise

            log.info("backup imported and applied successfully")
            return web.json_response({"ok": True})
        except ValueError as ve:
            return web.json_response({"error": str(ve)}, status=400)
        except Exception as e:
            log.exception("failed to import backup archive")
            return web.json_response({"error": f"import failed: {e}"}, status=500)

    app.router.add_get("/health", health_handler)
    if enable_settings:
        app.router.add_get("/api/doctor", doctor_handler)
        app.router.add_get("/api/system/doctor", doctor_handler)
        app.router.add_get("/api/backup/export", export_backup_handler)
        app.router.add_post("/api/backup/import", import_backup_handler)
