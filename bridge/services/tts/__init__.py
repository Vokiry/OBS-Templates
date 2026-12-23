"""Modular TTS subsystem (Yandex cloud, Sherpa-ONNX local, custom HTTP, and drop-in plugins)."""

from services.tts.base import TTSAudio, TTSProvider
from services.tts.custom_http_provider import CustomHttpTTSProvider, is_valid_tts_http_url, sniff_audio_mime
from services.tts.registry import TTSRegistry
from services.tts.service import BUILTIN_PROVIDER_MODES, TTSService, create_default_tts_service
from services.tts.sherpa_provider import (
    DEFAULT_SHERPA_VOICE,
    SHERPA_CATALOG,
    SherpaTTSProvider,
    detect_model_spec,
    has_sherpa_onnx,
    is_safe_voice_id,
    pcm_float_to_wav,
    safe_extract_tar,
)
from services.tts.yandex_provider import YandexTTSProvider

__all__ = [
    "BUILTIN_PROVIDER_MODES",
    "CustomHttpTTSProvider",
    "DEFAULT_SHERPA_VOICE",
    "SHERPA_CATALOG",
    "SherpaTTSProvider",
    "TTSAudio",
    "TTSProvider",
    "TTSRegistry",
    "TTSService",
    "YandexTTSProvider",
    "create_default_tts_service",
    "detect_model_spec",
    "has_sherpa_onnx",
    "is_safe_voice_id",
    "is_valid_tts_http_url",
    "pcm_float_to_wav",
    "safe_extract_tar",
    "sniff_audio_mime",
]
