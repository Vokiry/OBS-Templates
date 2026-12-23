"""Modular TTS provider catalog, local model management, and runtime installation routes."""

from __future__ import annotations

import asyncio
import importlib
import logging
import sys
from pathlib import Path

from aiohttp import web

from services.tts.sherpa_provider import SHERPA_CATALOG, is_safe_voice_id

log = logging.getLogger("bridge.routes.tts")


def register_tts_routes(
    app: web.Application,
    broadcaster,
    project_root: Path,
    enable_settings: bool,
) -> None:
    """Register Config Mode routes for managing modular & local TTS engines."""
    if not enable_settings:
        return

    runtime_install_lock = asyncio.Lock()

    async def providers_handler(request: web.Request) -> web.Response:
        return web.json_response(broadcaster.tts_service.get_providers_payload())

    async def install_model_handler(request: web.Request) -> web.Response:
        sherpa = broadcaster.tts_service.get_sherpa_provider()
        if sherpa is None:
            return web.json_response({"error": "sherpa provider is not registered"}, status=404)
        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"error": "invalid json"}, status=400)
        voice_id = str((payload or {}).get("voice_id") or "").strip()
        if voice_id not in SHERPA_CATALOG:
            return web.json_response(
                {"error": f"unknown catalog voice_id (valid: {', '.join(SHERPA_CATALOG)})"},
                status=400,
            )
        try:
            result = await sherpa.install_model(voice_id)
            return web.json_response(
                {
                    **result,
                    "providers": broadcaster.tts_service.get_providers_payload(),
                }
            )
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        except Exception as exc:
            log.warning("tts model install failed (%s): %s", voice_id, exc)
            return web.json_response({"error": f"download failed: {exc}"}, status=502)

    async def remove_model_handler(request: web.Request) -> web.Response:
        sherpa = broadcaster.tts_service.get_sherpa_provider()
        if sherpa is None:
            return web.json_response({"error": "sherpa provider is not registered"}, status=404)
        voice_id = request.match_info.get("voice_id", "").strip()
        if not is_safe_voice_id(voice_id):
            return web.json_response({"error": "invalid voice_id"}, status=400)
        try:
            removed = sherpa.remove_model(voice_id)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        if not removed:
            return web.json_response({"error": "model not found"}, status=404)
        return web.json_response(
            {
                "ok": True,
                "voice_id": voice_id,
                "providers": broadcaster.tts_service.get_providers_payload(),
            }
        )

    async def install_runtime_handler(request: web.Request) -> web.Response:
        req_file = project_root / "bridge" / "requirements-local-tts.txt"
        if not req_file.is_file():
            return web.json_response({"error": "requirements-local-tts.txt not found"}, status=404)
        if runtime_install_lock.locked():
            return web.json_response({"error": "runtime installation already in progress"}, status=409)

        async with runtime_install_lock:
            cmd = [
                sys.executable,
                "-m",
                "pip",
                "install",
                "--only-binary=:all:",
                "-r",
                str(req_file),
            ]
            log.info("installing optional local TTS runtime via pip...")
            try:
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,
                )
                stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=300)
                output = (stdout or b"").decode("utf-8", errors="replace")
                if proc.returncode != 0:
                    tail = "\n".join(output.splitlines()[-8:])
                    log.warning("local TTS runtime pip install failed (rc=%s): %s", proc.returncode, tail)
                    return web.json_response({"error": f"pip install failed: {tail}"}, status=500)
            except asyncio.TimeoutError:
                return web.json_response({"error": "pip install timed out"}, status=504)
            except Exception as exc:
                log.warning("local TTS runtime install error: %s", exc)
                return web.json_response({"error": str(exc)}, status=500)

            importlib.invalidate_caches()
            sherpa = broadcaster.tts_service.get_sherpa_provider()
            if sherpa is not None:
                sherpa.unload()

            return web.json_response(
                {
                    "ok": True,
                    "providers": broadcaster.tts_service.get_providers_payload(),
                }
            )

    app.router.add_get("/api/tts/providers", providers_handler)
    app.router.add_post("/api/tts/models/install", install_model_handler)
    app.router.add_delete("/api/tts/models/{voice_id}", remove_model_handler)
    app.router.add_post("/api/tts/runtime/install", install_runtime_handler)
