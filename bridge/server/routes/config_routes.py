"""Configuration management and sound file upload endpoints."""

import asyncio
import copy
import logging
import os
import re
import tempfile
import time
from pathlib import Path

from aiohttp import web

from core.config_schema import CONFIG_SECTIONS
from core.security import mask_secret
from services import yandex_tts
from services.file_service import atomic_write_bytes, atomic_write_text
from services.runtime_service import apply_runtime_config
from services.sound_service import get_sounds_catalog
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
    adapter_states=None,
    config_lock: asyncio.Lock | None = None,
) -> None:
    """Register /api/config (GET/POST) and /api/sounds/upload endpoints."""

    if not enable_settings:
        return

    SECRET_KEYS = {
        "twitch": ("client_secret",),
        "donationalerts": ("client_secret", "access_token"),
        "donatex": ("token", "api_key"),
        "tts": ("auth_token", "custom_http_api_key"),
    }

    async def get_config_handler(request: web.Request) -> web.Response:
        sounds_info = get_sounds_catalog(src_dir)
        token_dir = target_config_path.parent
        has_twitch_token = (token_dir / ".twitch_token.json").exists()
        has_da_token = (token_dir / ".da_token.json").exists()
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
                "tts_providers": broadcaster.tts_service.get_providers_payload(),
                "auth": {
                    "twitch": has_twitch_token,
                    "donationalerts": has_da_token,
                },
            }
        )

    async def save_config_handler(request: web.Request) -> web.Response:
        if request.content_length is not None and request.content_length > 1024 * 1024:
            return web.json_response({"error": "payload too large"}, status=413)
        try:
            raw = await request.read()
            if len(raw) > 1024 * 1024:
                return web.json_response({"error": "payload too large"}, status=413)
            import json as _json

            payload = _json.loads(raw)
        except Exception:
            return web.json_response({"error": "invalid json"}, status=400)

        if not isinstance(payload, dict):
            return web.json_response({"error": "object expected"}, status=400)
        if any(name in payload and not isinstance(payload[name], dict) for name in CONFIG_SECTIONS):
            return web.json_response({"error": "configuration sections must be objects"}, status=400)

        if "sounds" in payload:
            if not isinstance(payload["sounds"], dict):
                return web.json_response({"error": "sounds must be an object"}, status=400)
            if "mapping" in payload["sounds"] and not isinstance(payload["sounds"]["mapping"], dict):
                return web.json_response({"error": "sounds.mapping must be an object"}, status=400)

        lock = config_lock or asyncio.Lock()
        async with lock:
            # 1. Build candidate config without mutating live state yet
            candidate = copy.deepcopy(config)
            for name in CONFIG_SECTIONS:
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
            def _write_config_files() -> None:
                if target_config_path.exists():
                    atomic_write_bytes(target_backup_path, target_config_path.read_bytes())
                atomic_write_text(target_config_path, toml_str)

            await asyncio.to_thread(_write_config_files)

            # 3. Commit validated config to live state via shared runtime hot-apply service
            changed = {name for name in CONFIG_SECTIONS if name in payload}
            await apply_runtime_config(
                config=config,
                new_config=candidate,
                broadcaster=broadcaster,
                src_dir=src_dir,
                target_config_path=target_config_path,
                adapter_mgr=adapter_mgr,
                adapter_states=adapter_states,
                media_service=media_service,
                media_coordinator=media_coordinator,
                network_service=network_service,
                changed_sections=changed,
                sounds_payload=payload.get("sounds"),
            )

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

    regen_lock = asyncio.Lock()

    async def regenerate_transitions_handler(request: web.Request) -> web.Response:
        import shutil
        import sys

        if not shutil.which("ffmpeg"):
            return web.json_response({"error": "ffmpeg is not installed or not in PATH"}, status=503)

        body: dict = {}
        try:
            raw = await request.read()
            if raw:
                import json as _json

                parsed = _json.loads(raw)
                if not isinstance(parsed, dict):
                    return web.json_response({"error": "object expected"}, status=400)
                body = parsed
        except Exception:
            return web.json_response({"error": "invalid json"}, status=400)

        if str(project_root) not in sys.path:
            sys.path.insert(0, str(project_root))
        from tools.generate_mattes import DEFAULT_DURATIONS_MS, EFFECTS, generate_video

        req_effect = str(body.get("effect") or "all").strip().lower()
        if req_effect != "all" and req_effect not in EFFECTS:
            return web.json_response({"error": f"unknown transition effect: {req_effect}"}, status=400)

        raw_duration = body.get("duration_ms")
        override_duration: int | None = None
        if raw_duration is not None:
            if isinstance(raw_duration, bool):
                return web.json_response({"error": "duration_ms must be an integer"}, status=400)
            try:
                override_duration = int(raw_duration)
            except (TypeError, ValueError):
                return web.json_response({"error": "duration_ms must be an integer"}, status=400)
            if not (100 <= override_duration <= 5000):
                return web.json_response({"error": "duration_ms must be between 100 and 5000"}, status=400)

        targets = list(EFFECTS) if req_effect == "all" else [req_effect]
        out_dir = src_dir / "transitions"
        out_dir.mkdir(parents=True, exist_ok=True)
        cfg_tr = config.get("transitions", {}) if isinstance(config.get("transitions"), dict) else {}
        default_seeds = {"doom-melt": 0xDEAD, "datamosh": 0xC0DE, "scanline": 0}

        if regen_lock.locked():
            return web.json_response({"error": "transition regeneration already in progress"}, status=409)

        async with regen_lock:
            generated: list[dict] = []
            try:
                for name in targets:
                    if override_duration is not None:
                        dur = override_duration
                    elif req_effect != "all" and cfg_tr.get("effect") == name and cfg_tr.get("duration_ms"):
                        dur = max(100, min(5000, int(cfg_tr["duration_ms"])))
                    else:
                        dur = DEFAULT_DURATIONS_MS[name]
                    out_path = out_dir / f"{name}.mp4"
                    await asyncio.to_thread(
                        generate_video, EFFECTS[name], out_path, dur, seed=default_seeds[name]
                    )
                    generated.append({"effect": name, "duration_ms": dur, "file": f"transitions/{name}.mp4"})
            except RuntimeError as exc:
                return web.json_response({"error": str(exc)}, status=500)

        log.info("regenerated %d transition mask(s)", len(generated))
        return web.json_response({"ok": True, "generated": generated})

    app.router.add_get("/api/config", get_config_handler)
    app.router.add_post("/api/config", save_config_handler)
    app.router.add_post("/api/sounds/upload", upload_sound_handler)
    app.router.add_post("/api/transitions/regenerate", regenerate_transitions_handler)
