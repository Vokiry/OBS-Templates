"""Universal external HTTP TTS provider (OpenAI-compatible /v1/audio/speech).

Allows plugging ANY external local or self-hosted TTS engine (Kokoro-FastAPI,
F5-TTS, Silero API, Coqui XTTS server, Fish Speech, Piper HTTP, OpenedAI-Speech)
into OBS-Templates without writing Python code.
"""

from __future__ import annotations

import logging
from typing import Any

import aiohttp

from core.net_guard import is_safe_tts_http_url, url_origin_key
from services.tts.base import TTSAudio, TTSProvider

log = logging.getLogger("bridge.tts.custom_http")

MAX_TTS_AUDIO_BYTES = 10 * 1024 * 1024
MAX_TTS_ERROR_BYTES = 4096


def is_valid_tts_http_url(url: str) -> bool:
    """Return True if *url* is empty or a safe http/https TTS endpoint URL."""
    return is_safe_tts_http_url(url)


def sniff_audio_mime(content_type: str, payload: bytes) -> str | None:
    """Determine browser-compatible audio MIME type from header or magic bytes.

    Returns ``None`` when the response is clearly non-audio (e.g. HTML/JSON error page with HTTP 200).
    """
    ct = str(content_type or "").split(";", 1)[0].strip().lower()
    if payload.startswith(b"RIFF") and payload[8:12] == b"WAVE":
        return "audio/wav"
    if payload.startswith(b"OggS"):
        return "audio/ogg"
    if payload.startswith(b"fLaC"):
        return "audio/flac"
    if payload.startswith(b"ID3") or (len(payload) >= 2 and payload[0] == 0xFF and (payload[1] & 0xE0) == 0xE0):
        return "audio/mpeg"
    if ct.startswith("audio/"):
        return ct
    if ct.startswith("text/") or ct in ("application/json", "application/xhtml+xml", "application/xml"):
        return None
    return "audio/wav"


class CustomHttpTTSProvider(TTSProvider):
    """OpenAI-compatible HTTP TTS bridge for arbitrary external synthesizers."""

    provider_id = "custom_http"
    label = "Внешний HTTP TTS (OpenAI-compatible)"
    is_local = True
    supports_emotions = False

    def __init__(self, get_config=None) -> None:
        self._get_config = get_config
        self._session: aiohttp.ClientSession | None = None

    def _cfg(self, override: dict[str, Any] | None = None) -> dict[str, Any]:
        base = dict(self._get_config()) if callable(self._get_config) else {}
        if override:
            base.update(override)
        return base

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=25.0, connect=5.0, sock_read=20.0)
            self._session = aiohttp.ClientSession(timeout=timeout)
        return self._session

    def is_available(self, cfg: dict[str, Any] | None = None) -> bool:
        effective = self._cfg(cfg)
        url = str(effective.get("custom_http_url") or "").strip()
        return bool(url) and is_valid_tts_http_url(url)

    def list_voices(self) -> dict[str, str]:
        cfg = self._cfg()
        voice = str(cfg.get("custom_http_voice") or "default").strip() or "default"
        return {voice: f"{voice} (HTTP)"}

    def get_status(self) -> dict[str, Any]:
        cfg = self._cfg()
        url = str(cfg.get("custom_http_url") or "").strip()
        available = bool(url) and is_valid_tts_http_url(url)
        return {
            "id": self.provider_id,
            "label": self.label,
            "is_local": self.is_local,
            "supports_emotions": self.supports_emotions,
            "available": available,
            "ready": available,
            "url": url,
            "voices": self.list_voices(),
        }

    def unload(self) -> None:
        # Session is closed asynchronously via aclose() when shutting down
        return None

    async def aclose(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    async def synthesize(
        self,
        text: str,
        voice: str,
        speed: str = "1.0",
        emotion: str = "neutral",
        cfg: dict[str, Any] | None = None,
    ) -> TTSAudio | None:
        base_cfg = dict(self._get_config()) if callable(self._get_config) else {}
        tts_cfg = self._cfg(cfg)
        url = str(tts_cfg.get("custom_http_url") or "").strip()
        if not url or not is_valid_tts_http_url(url):
            log.warning("custom_http tts: missing or invalid custom_http_url")
            return None

        model = str(tts_cfg.get("custom_http_model") or "tts-1").strip() or "tts-1"
        resolved_voice = str(tts_cfg.get("custom_http_voice") or voice or "default").strip() or "default"

        # Security: NEVER leak stored custom_http_api_key to an overridden URL on a different origin
        api_key = str(tts_cfg.get("custom_http_api_key") or "").strip()
        if cfg and "custom_http_url" in cfg and "custom_http_api_key" not in cfg:
            base_origin = url_origin_key(str(base_cfg.get("custom_http_url") or ""))
            target_origin = url_origin_key(url)
            if base_origin is None or target_origin != base_origin:
                api_key = ""

        try:
            speed_val = max(0.25, min(4.0, float(speed)))
        except (ValueError, TypeError):
            speed_val = 1.0

        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        body = {
            "model": model,
            "input": text,
            "voice": resolved_voice,
            "speed": speed_val,
            "response_format": "wav",
        }

        try:
            session = await self._get_session()
            async with session.post(url, json=body, headers=headers, allow_redirects=False) as resp:
                if resp.status != 200:
                    err_bytes = await resp.content.read(MAX_TTS_ERROR_BYTES)
                    err_preview = err_bytes.decode("utf-8", errors="replace")[:200]
                    log.warning("custom_http tts: HTTP %d from %s: %s", resp.status, url, err_preview)
                    return None

                chunks: list[bytes] = []
                total = 0
                async for chunk in resp.content.iter_chunked(65536):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > MAX_TTS_AUDIO_BYTES:
                        log.warning("custom_http tts: audio response exceeded %d bytes cap", MAX_TTS_AUDIO_BYTES)
                        return None
                    chunks.append(chunk)
                data = b"".join(chunks)
                if not data:
                    return None
                mime = sniff_audio_mime(resp.headers.get("Content-Type", ""), data)
                if mime is None:
                    log.warning(
                        "custom_http tts: non-audio HTTP 200 response (%s) from %s",
                        resp.headers.get("Content-Type", ""),
                        url,
                    )
                    return None
                return TTSAudio(data=data, mime=mime, provider=self.provider_id, voice=resolved_voice)
        except Exception as exc:
            log.warning("custom_http tts: request failed (%s): %s", url, exc)
            return None
