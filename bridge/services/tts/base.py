"""Base protocol and normalized audio container for modular TTS providers."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class TTSAudio:
    """Normalized synthesized audio payload returned by any TTS provider."""

    data: bytes
    mime: str
    provider: str
    voice: str


class TTSProvider(ABC):
    """Abstract interface implemented by built-in and drop-in TTS engines."""

    provider_id: str = ""
    label: str = ""
    is_local: bool = False
    supports_emotions: bool = False

    @abstractmethod
    def is_available(self) -> bool:
        """Return True if the provider runtime/dependencies are available."""

    def get_status(self) -> dict[str, Any]:
        """Return diagnostic metadata about this provider for /api/tts/providers & Doctor."""
        voices = self.list_voices()
        available = self.is_available()
        return {
            "id": self.provider_id,
            "label": self.label,
            "is_local": self.is_local,
            "supports_emotions": self.supports_emotions,
            "available": available,
            "ready": available and bool(voices),
            "voices": voices,
        }

    @abstractmethod
    def list_voices(self) -> dict[str, str]:
        """Return mapping of voice_id -> human-readable display name."""

    @abstractmethod
    async def synthesize(
        self,
        text: str,
        voice: str,
        speed: str = "1.0",
        emotion: str = "neutral",
        cfg: dict[str, Any] | None = None,
    ) -> TTSAudio | None:
        """Synthesize text into a TTSAudio payload, or return None on failure."""

    def unload(self) -> None:  # noqa: B027
        """Release any cached in-memory models or sessions (0 MB idle guarantee)."""
