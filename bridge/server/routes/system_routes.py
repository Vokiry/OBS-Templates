"""System health, diagnostics, and backup export/import routes."""

import asyncio
import copy
import json
import logging
import sys
from pathlib import Path

from aiohttp import web

from core.security import api_key_required, is_request_authenticated
from services.backup_service import (
    commit_staged_restore,
    create_backup_zip,
    prepare_backup_restore,
    rollback_staged_restore,
)
from services.doctor_service import collect_doctor_diagnostics
from services.file_service import atomic_write_bytes
from services.runtime_service import apply_runtime_config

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
    config_lock: asyncio.Lock | None = None,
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
                "auth_required": api_key_required(),
                "authenticated": is_request_authenticated(request, allow_query=False),
            }
        )

    async def doctor_handler(request: web.Request) -> web.Response:
        diag = await asyncio.to_thread(
            collect_doctor_diagnostics,
            config=config,
            broadcaster=broadcaster,
            project_root=project_root,
            src_dir=src_dir,
            adapter_mgr=adapter_mgr,
            adapter_states=adapter_states,
            network_service=network_service,
            config_path=target_config_path,
        )
        return web.json_response(diag)

    async def export_backup_handler(request: web.Request) -> web.Response:
        zip_bytes, filename = await asyncio.to_thread(
            create_backup_zip, project_root, target_config_path, src_dir
        )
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
        lock = config_lock or asyncio.Lock()
        async with lock:
            old_cfg = copy.deepcopy(config)
            previous = previous_modes = None
            obs_previous = obs_mode = None
            default_obs = None

            async def apply_runtime(cfg):
                await apply_runtime_config(
                    config=config,
                    new_config=cfg,
                    broadcaster=broadcaster,
                    src_dir=src_dir,
                    target_config_path=target_config_path,
                    adapter_mgr=adapter_mgr,
                    adapter_states=adapter_states,
                    media_service=media_service,
                    media_coordinator=media_coordinator,
                    network_service=network_service,
                    changed_sections=None,
                    reload_sounds_from_disk=True,
                    config_lock=lock,
                )

            try:
                new_cfg, staged = await asyncio.to_thread(
                    prepare_backup_restore, data, project_root, target_config_path, src_dir
                )
                previous, previous_modes = await asyncio.to_thread(
                    commit_staged_restore, staged, target_config_path, target_backup_path
                )
                if str(project_root) not in sys.path:
                    sys.path.insert(0, str(project_root))
                from obs.sync_scenes import get_default_obs_path, sync_collection

                obs_touched = False
                try:
                    await apply_runtime(new_cfg)
                    default_obs = get_default_obs_path()
                    if default_obs.exists():
                        obs_previous = await asyncio.to_thread(default_obs.read_bytes)
                        obs_mode = (await asyncio.to_thread(default_obs.stat)).st_mode & 0o777
                        obs_touched = True
                        tmpl_path = project_root / "obs" / "SYSTEM_Scene_Collection.json"
                        tmpl_bytes = staged.get(tmpl_path)
                        tmpl_data = json.loads(tmpl_bytes.decode("utf-8")) if tmpl_bytes else None
                        try:
                            await asyncio.to_thread(
                                sync_collection, default_obs, False, True, template_data=tmpl_data
                            )
                        except TypeError:
                            await asyncio.to_thread(sync_collection, default_obs, False, True)
                except Exception:
                    await asyncio.to_thread(rollback_staged_restore, staged, previous, previous_modes)
                    if obs_touched and default_obs is not None:
                        if obs_previous is None:
                            await asyncio.to_thread(default_obs.unlink, True)
                        else:
                            await asyncio.to_thread(
                                atomic_write_bytes, default_obs, obs_previous, obs_mode or 0o600
                            )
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
