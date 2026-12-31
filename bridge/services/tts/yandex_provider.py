"""Cloud Yandex Alice TTS provider wrapping legacy services.yandex_tts."""

from __future__ import annotations

from typing import Any

from services import yandex_tts
from services.tts.base import TTSAudio, TTSProvider


class YandexTTSProvider(TTSProvider):
    """Zero-dependency cloud TTS backed by Yandex Browser Uniproxy WebSocket."""

    provider_id = "yandex"
    label = "Yandex Alice (Cloud)"
    is_local = False
    supports_emotions = True

    def is_available(self, cfg: dict[str, Any] | None = None) -> bool:
        return True

    def list_voices(self) -> dict[str, str]:
        return dict(yandex_tts.VOICES)

    async def synthesize(
        self,
        text: str,
        voice: str,
        speed: str = "1.0",
        emotion: str = "neutral",
        cfg: dict[str, Any] | None = None,
    ) -> TTSAudio | None:
        tts_cfg = cfg or {}
        configured_fallback = str(tts_cfg.get("voice") or yandex_tts.FALLBACK_VOICE)
        if configured_fallback not in yandex_tts.VOICES:
            configured_fallback = yandex_tts.FALLBACK_VOICE
        resolved_voice = voice if voice in yandex_tts.VOICES else configured_fallback
        endpoint = str(tts_cfg.get("endpoint") or yandex_tts.DEFAULT_WS_ENDPOINT)
        auth_token = str(tts_cfg.get("auth_token") or yandex_tts.DEFAULT_AUTH_TOKEN)

        # Call through services.yandex_tts module attribute to preserve monkeypatch compatibility.
        audio = await yandex_tts.generate(
            text=text,
            voice=resolved_voice,
            speed=str(speed or "1.0"),
            emotion=str(emotion or "neutral"),
            endpoint=endpoint,
            auth_token=auth_token,
        )
        if not audio:
            return None
        return TTSAudio(data=audio, mime="audio/ogg", provider=self.provider_id, voice=resolved_voice)
