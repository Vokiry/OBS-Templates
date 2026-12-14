"""Configuration management and sound file upload endpoints."""

import copy
import logging
import os
import re
import tempfile
import time
from pathlib import Path

from aiohttp import web

from core.security import mask_secret
from services import yandex_tts
from services.file_service import atomic_write_bytes, atomic_write_text
from services.sound_service import get_sounds_catalog, save_sounds_catalog
from services.toml_service import serialize_toml

log = logging.getLogger("bridge.routes.config")


def register_config_routes(
    app: web.Application,
    broadcaster,
    config: dict,
    adapter_mgr,
    project_root: Path,
    src_dir: Path,
    target_config_path: Path,
    target_backup_path: Path,
    enable_settings: bool,
    media_service=None,
    media_coordinator=None,
    network_service=None,
) -> None:
    """Register /api/config (GET/POST) and /api/sounds/upload endpoints."""

    if not enable_settings:
        return

    SECRET_KEYS = {
        "twitch": ("client_secret",),
        "donationalerts": ("client_secret", "access_token"),
        "donatex": ("token", "api_key"),
        "tts": ("auth_token",),
    }

    async def get_config_handler(request: web.Request) -> web.Response:
        sounds_info = get_sounds_catalog(src_dir)
        has_twitch_token = (project_root / "bridge" / ".twitch_token.json").exists()
        has_da_token = (project_root / "bridge" / ".da_token.json").exists()
        public_config = copy.deepcopy(config)
        for section, keys in SECRET_KEYS.items():
            for key in keys:
                if key in public_config.get(section, {}):
                    public_config[section][key] = mask_secret(public_config[section][key])

        return web.json_response(
            {
                "config": public_config,
                "sounds": sounds_info,
                "tts_voices": yandex_tts.VOICES,
                "auth": {
                    "twitch": has_twitch_token,
                    "donationalerts": has_da_token,
                },
            }
        )

    async def save_config_handler(request: web.Request) -> web.Response:
        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"error": "invalid json"}, status=400)

        if not isinstance(payload, dict):
            return web.json_response({"error": "object expected"}, status=400)
        section_names = (
            "server", "twitch", "twitch_chat", "donationalerts", "donatex", "goal",
            "tts", "appearance", "ending", "transitions", "media", "network",
        )
        if any(name in payload and not isinstance(payload[name], dict) for name in section_names):
            return web.json_response({"error": "configuration sections must be objects"}, status=400)

        if "sounds" in payload:
            if not isinstance(payload["sounds"], dict):
                return web.json_response({"error": "sounds must be an object"}, status=400)
            if "mapping" in payload["sounds"] and not isinstance(payload["sounds"]["mapping"], dict):
                return web.json_response({"error": "sounds.mapping must be an object"}, status=400)

        # 1. Build candidate config without mutating live state yet
        candidate = copy.deepcopy(config)
        for name in section_names:
            if name in payload:
                incoming = dict(payload[name])
                # Preserve existing secret values when caller submits the masked placeholder
                for secret_key in SECRET_KEYS.get(name, ()):
                    if incoming.get(secret_key) == "********":
                        incoming.pop(secret_key, None)
                candidate.setdefault(name, {}).update(incoming)

        # Validate & serialize BEFORE modifying backups, disk, or live state
        try:
            toml_str = serialize_toml(candidate)
        except (ValueError, TypeError) as exc:
            return web.json_response({"error": str(exc)}, status=400)

        # 2. Backup existing config and atomically write validated TOML
        if target_config_path.exists():
            atomic_write_bytes(target_backup_path, target_config_path.read_bytes())
        atomic_write_text(target_config_path, toml_str)

        # 3. Commit validated config to live state and broadcast updates
        config.clear()
        config.update(candidate)

        if "twitch_chat" in payload:
            fade_sec = int(config["twitch_chat"].get("fade_seconds", 45))
            broadcaster.last_chat_config = {"type": "chat_config", "fadeSeconds": fade_sec}
            await broadcaster.broadcast(broadcaster.last_chat_config)
        if "goal" in payload:
            broadcaster.init_goal(config["goal"], target_config_path)
            if broadcaster.last_goal:
                await broadcaster.broadcast(broadcaster.last_goal)
        if "tts" in payload:
            broadcaster.init_tts(config["tts"])
        if "appearance" in payload:
            broadcaster.init_appearance(config["appearance"])
            if broadcaster.last_theme:
                await broadcaster.broadcast(broadcaster.last_theme)
        if "ending" in payload or "twitch_chat" in payload:
            broadcaster.init_ending(
                config.get("ending"), config.get("twitch_chat", {}).get("channel", "")
            )
            if broadcaster.last_ending_config:
                await broadcaster.broadcast(broadcaster.last_ending_config)

        # 4. Save sound mappings if provided
        if "sounds" in payload and "mapping" in payload["sounds"]:
            master_vol = payload["sounds"].get("masterVolume", 0.7)
            sound_data = save_sounds_catalog(src_dir, payload["sounds"]["mapping"], master_volume=master_vol)
            await broadcaster.broadcast(
                {
                    "type": "sounds_update",
                    "sounds": sound_data.get("sounds", {}),
                    "masterVolume": sound_data.get("masterVolume", master_vol),
                }
            )

        # 5. Hot-reload adapters and media without restarting the server.
        if adapter_mgr:
            await adapter_mgr.reload_if_changed(config)
        if "network" in payload and network_service:
            await network_service.reconfigure(config.get("network", {}))
        if ("media" in payload or "network" in payload):
            if "media" in payload and media_service:
                await media_service.reconfigure(config["media"])
                if media_coordinator:
                    media_coordinator.auto_pause_enabled = bool(config["media"].get("auto_pause", True))
            net_status = network_service.get_public_status() if network_service else {}
            await broadcaster.broadcast({
                "type": "media_config",
                "youtubeDomain": config.get("media", {}).get("youtube_domain", "youtube-nocookie.com"),
                "playbackMode": net_status.get("playbackMode", config.get("network", {}).get("playback_mode", "auto")),
                "ytDlpAvailable": bool(net_status.get("ytDlpAvailable", False)),
                "transport": net_status.get("transport", config.get("network", {}).get("transport", "auto")),
            })

        log.info("configuration saved via web settings panel (applied live)")
        return web.json_response({"ok": True})

    async def upload_sound_handler(request: web.Request) -> web.Response:
        if not request.content_type.startswith("multipart/"):
            return web.json_response({"error": "multipart content expected"}, status=400)
        sounds_dir = src_dir / "sounds"
        sounds_dir.mkdir(parents=True, exist_ok=True)
        try:
            reader = await request.multipart()
            field = await reader.next()
        except Exception:
            return web.json_response({"error": "failed to parse multipart data"}, status=400)
        if not field or not field.filename:
            return web.json_response({"error": "no file uploaded"}, status=400)

        raw_filename = field.filename
        ext = Path(raw_filename).suffix.lower()
        if ext not in {".wav", ".mp3", ".ogg", ".flac"}:
            return web.json_response(
                {"error": "unsupported audio format (use .wav, .mp3, .ogg)"},
                status=400,
            )

        # Sanitize filename against path traversal
        clean_name = Path(raw_filename).name
        safe_name = re.sub(r"[^a-zA-Z0-9_.-]", "_", clean_name)
        if not safe_name.strip("._"):
            safe_name = f"sound_{int(time.time())}{ext}"
        dest = sounds_dir / safe_name
        size = 0
        exceeded = False
        fd, temporary_name = tempfile.mkstemp(prefix=".sound-upload-", dir=sounds_dir)
        temporary = Path(temporary_name)
        try:
            with os.fdopen(fd, "wb") as stream:
                while True:
                    chunk = await field.read_chunk()
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > 15 * 1024 * 1024:
                        exceeded = True
                        break
                    stream.write(chunk)
            if exceeded:
                return web.json_response({"error": "file exceeds 15MB limit"}, status=400)
            os.chmod(temporary, 0o644)
            os.replace(temporary, dest)
        finally:
            temporary.unlink(missing_ok=True)
        log.info("uploaded new sound file: %s (%d bytes)", safe_name, size)
        return web.json_response({"ok": True, "filename": safe_name})

    app.router.add_get("/api/config", get_config_handler)
    app.router.add_post("/api/config", save_config_handler)
    app.router.add_post("/api/sounds/upload", upload_sound_handler)
