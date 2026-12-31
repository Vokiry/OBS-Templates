"""Modular TTS provider catalog, local model management, test, stop, and runtime installation routes."""

from __future__ import annotations

import asyncio
import base64
import importlib
import logging
import sys
from pathlib import Path

from aiohttp import web

from services import yandex_tts
from services.tts.sherpa_provider import SHERPA_CATALOG, is_safe_voice_id

log = logging.getLogger("bridge.routes.tts")


def register_tts_routes(
    app: web.Application,
    broadcaster,
    project_root: Path,
    enable_settings: bool,
) -> None:
    """Register Stream Mode (/api/tts/stop) and Config Mode TTS management routes."""

    async def tts_stop_handler(request: web.Request) -> web.Response:
        await broadcaster.stop_tts()
        return web.json_response({"ok": True})

    # Always registered in both Stream Mode and Config Mode (auth enforced by default-deny middleware)
    app.router.add_post("/api/tts/stop", tts_stop_handler)

    if not enable_settings:
        return

    runtime_install_lock = asyncio.Lock()

    async def providers_handler(request: web.Request) -> web.Response:
        return web.json_response(broadcaster.tts_service.get_providers_payload())

    async def test_tts_handler(request: web.Request) -> web.Response:
        try:
            data = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "invalid json"}, status=400)
        if not isinstance(data, dict):
            return web.json_response({"ok": False, "error": "object expected"}, status=400)

        raw_text = str(data.get("text") or "Проверка синтеза речи.")
        blacklist = broadcaster.tts_config.get("blacklist", [])
        cleaned = yandex_tts.preprocess_text(
            raw_text,
            max_length=int(broadcaster.tts_config.get("max_length", 200)),
            blacklist=blacklist,
            allow_commands=True,
        )
        speech_text = yandex_tts.strip_masked_for_speech(cleaned)
        if not speech_text:
            return web.json_response({"ok": False, "error": "Текст пуст после фильтрации"}, status=400)

        cfg_override: dict = {}
        for key in (
            "local_voice",
            "local_threads",
            "custom_http_url",
            "custom_http_model",
            "custom_http_voice",
        ):
            if data.get(key) is not None:
                cfg_override[key] = data[key]
        # Allow explicitly testing an unsaved custom_http_api_key in Config Mode
        if data.get("custom_http_api_key"):
            cfg_override["custom_http_api_key"] = str(data["custom_http_api_key"])

        username = str(data.get("user") or "Tester")
        force_provider = str(data["provider"]).strip().lower() if data.get("provider") else None
        force_local_engine = str(data["local_engine"]).strip().lower() if data.get("local_engine") else None
        voice = str(data.get("voice") or "") or broadcaster.tts_service.voice_for_user(
            username,
            provider_override=force_provider,
            local_engine_override=force_local_engine,
        )
        speed = str(data.get("speed") or broadcaster.tts_config.get("speed", "1.0"))
        emotion = str(data.get("emotion") or broadcaster.tts_config.get("emotion", "neutral"))

        try:
            result = await broadcaster.tts_service.synthesize(
                text=speech_text,
                voice=voice,
                speed=speed,
                emotion=emotion,
                provider_override=force_provider,
                local_engine_override=force_local_engine,
                cfg_override=cfg_override or None,
            )
        finally:
            broadcaster.tts_service.enforce_idle_policy()

        if result is None or not result.data:
            return web.json_response(
                {"ok": False, "error": "Синтез не удался — проверьте выбранный движок и модель"},
                status=502,
            )

        await broadcaster.broadcast(
            {
                "type": "tts_speak",
                "audio_b64": base64.b64encode(result.data).decode("ascii"),
                "audio_mime": result.mime,
                "provider": result.provider,
                "voice": result.voice,
                "nickname": username,
                "text": cleaned,
                "show_card": False,
                "volume": float(broadcaster.tts_config.get("volume", 0.8)),
            }
        )
        return web.json_response(
            {
                "ok": True,
                "provider": result.provider,
                "voice": result.voice,
                "bytes": len(result.data),
            }
        )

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
            removed = await asyncio.to_thread(sherpa.remove_model, voice_id)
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

        was_loaded = "sherpa_onnx" in sys.modules
        async with runtime_install_lock:
            cmd = [
                sys.executable,
                "-m",
                "pip",
                "install",
                "--no-input",
                "--disable-pip-version-check",
                "--only-binary=:all:",
                "-r",
                str(req_file),
            ]
            log.info("installing optional local TTS runtime via pip...")
            proc = None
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
                if proc is not None and proc.returncode is None:
                    proc.kill()
                    await proc.wait()
                return web.json_response({"error": "pip install timed out"}, status=504)
            except asyncio.CancelledError:
                if proc is not None and proc.returncode is None:
                    proc.kill()
                    await proc.wait()
                raise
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
                    "restart_required": was_loaded,
                    "providers": broadcaster.tts_service.get_providers_payload(),
                }
            )

    app.router.add_get("/api/tts/providers", providers_handler)
    app.router.add_post("/api/tts/test", test_tts_handler)
    app.router.add_post("/api/tts/models/install", install_model_handler)
    app.router.add_delete("/api/tts/models/{voice_id}", remove_model_handler)
    app.router.add_post("/api/tts/runtime/install", install_runtime_handler)
