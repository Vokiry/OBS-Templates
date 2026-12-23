"""Universal external HTTP TTS provider (OpenAI-compatible /v1/audio/speech).

Allows plugging ANY external local or self-hosted TTS engine (Kokoro-FastAPI,
F5-TTS, Silero API, Coqui XTTS server, Fish Speech, Piper HTTP, OpenedAI-Speech)
into OBS-Templates without writing Python code.
"""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import urlparse

import aiohttp

from services.tts.base import TTSAudio, TTSProvider

log = logging.getLogger("bridge.tts.custom_http")


def is_valid_tts_http_url(url: str) -> bool:
    """Return True if *url* is empty or a valid http/https endpoint URL."""
    clean = str(url or "").strip()
    if not clean:
        return True
    if any(ch.isspace() or ord(ch) < 0x20 for ch in clean):
        return False
    parsed = urlparse(clean)
    return parsed.scheme in ("http", "https") and bool(parsed.hostname)


def sniff_audio_mime(content_type: str, payload: bytes) -> str:
    """Determine browser-compatible audio MIME type from header or magic bytes."""
    ct = str(content_type or "").split(";", 1)[0].strip().lower()
    if ct.startswith("audio/"):
        return ct
    if payload.startswith(b"RIFF") and payload[8:12] == b"WAVE":
        return "audio/wav"
    if payload.startswith(b"OggS"):
        return "audio/ogg"
    if payload.startswith(b"fLaC"):
        return "audio/flac"
    if payload.startswith(b"ID3") or (len(payload) >= 2 and payload[0] == 0xFF and (payload[1] & 0xE0) == 0xE0):
        return "audio/mpeg"
    return "audio/wav"


class CustomHttpTTSProvider(TTSProvider):
    """OpenAI-compatible HTTP TTS bridge for arbitrary external synthesizers."""

    provider_id = "custom_http"
    label = "Внешний HTTP TTS (OpenAI-compatible)"
    is_local = True
    supports_emotions = False

    def __init__(self, get_config=None) -> None:
        self._get_config = get_config

    def _cfg(self, override: dict[str, Any] | None = None) -> dict[str, Any]:
        base = dict(self._get_config()) if callable(self._get_config) else {}
        if override:
            base.update(override)
        return base

    def is_available(self) -> bool:
        cfg = self._cfg()
        url = str(cfg.get("custom_http_url") or "").strip()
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

    async def synthesize(
        self,
        text: str,
        voice: str,
        speed: str = "1.0",
        emotion: str = "neutral",
        cfg: dict[str, Any] | None = None,
    ) -> TTSAudio | None:
        tts_cfg = self._cfg(cfg)
        url = str(tts_cfg.get("custom_http_url") or "").strip()
        if not url or not is_valid_tts_http_url(url):
            log.warning("custom_http tts: missing or invalid custom_http_url")
            return None

        model = str(tts_cfg.get("custom_http_model") or "tts-1").strip() or "tts-1"
        resolved_voice = str(tts_cfg.get("custom_http_voice") or voice or "default").strip() or "default"
        api_key = str(tts_cfg.get("custom_http_api_key") or "").strip()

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

        timeout = aiohttp.ClientTimeout(total=25.0, connect=5.0, sock_read=20.0)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(url, json=body, headers=headers) as resp:
                    if resp.status != 200:
                        err_preview = (await resp.text())[:200]
                        log.warning("custom_http tts: HTTP %d from %s: %s", resp.status, url, err_preview)
                        return None
                    data = await resp.read()
                    if not data:
                        return None
                    mime = sniff_audio_mime(resp.headers.get("Content-Type", ""), data)
                    return TTSAudio(data=data, mime=mime, provider=self.provider_id, voice=resolved_voice)
        except Exception as exc:
            log.warning("custom_http tts: request failed (%s): %s", url, exc)
            return None
