"""High-level modular TTS orchestrator supporting cloud, local, auto-fallback, and plugins."""

from __future__ import annotations

import logging
import zlib
from pathlib import Path
from typing import Any

from services import yandex_tts
from services.tts.base import TTSAudio, TTSProvider
from services.tts.custom_http_provider import CustomHttpTTSProvider
from services.tts.registry import TTSRegistry
from services.tts.sherpa_provider import DEFAULT_SHERPA_VOICE, SherpaTTSProvider
from services.tts.yandex_provider import YandexTTSProvider

log = logging.getLogger("bridge.tts.service")

BUILTIN_PROVIDER_MODES: tuple[str, ...] = ("yandex", "local", "auto", "custom_http")


class TTSService:
    """Routes TTS synthesis requests across registered cloud, local, and custom providers."""

    def __init__(
        self,
        registry: TTSRegistry,
        models_dir: Path | None = None,
        plugins_dir: Path | None = None,
    ) -> None:
        self.registry = registry
        self.models_dir = models_dir
        self.plugins_dir = plugins_dir
        self.config: dict[str, Any] = {}

    def configure(self, tts_cfg: dict[str, Any] | None) -> None:
        """Apply updated [tts] configuration and immediately unload unused local models."""
        self.config = dict(tts_cfg or {})
        mode = str(self.config.get("mode", "off")).strip().lower()
        provider = str(self.config.get("provider", "yandex")).strip().lower()
        local_engine = str(self.config.get("local_engine", "sherpa")).strip().lower()

        if mode == "off" or provider == "yandex":
            self.unload_local()
        elif provider == "local":
            for prov in self.registry.all():
                if prov.is_local and prov.provider_id != local_engine:
                    prov.unload()
        elif provider != "auto":
            for prov in self.registry.all():
                if prov.is_local and prov.provider_id != provider:
                    prov.unload()

    def unload_local(self) -> None:
        """Unload all local providers from RAM (0 MB RAM when disabled or cloud-only)."""
        for prov in self.registry.all():
            if prov.is_local:
                try:
                    prov.unload()
                except Exception:
                    log.debug("tts: unload failed for %s", prov.provider_id, exc_info=True)

    def unload_all(self) -> None:
        """Unload every provider (used during graceful bridge shutdown)."""
        for prov in self.registry.all():
            try:
                prov.unload()
            except Exception:
                log.debug("tts: unload failed for %s", prov.provider_id, exc_info=True)

    def get_sherpa_provider(self) -> SherpaTTSProvider | None:
        prov = self.registry.get("sherpa")
        return prov if isinstance(prov, SherpaTTSProvider) else None

    def resolve_provider_chain(
        self,
        provider_override: str | None = None,
        local_engine_override: str | None = None,
    ) -> list[TTSProvider]:
        """Return ordered list of providers to attempt for a synthesis request."""
        provider_mode = str(provider_override or self.config.get("provider", "yandex")).strip().lower()
        local_engine = str(local_engine_override or self.config.get("local_engine", "sherpa")).strip().lower()

        chain_ids: list[str]
        if provider_mode == "auto":
            chain_ids = ["yandex", local_engine]
        elif provider_mode == "local":
            chain_ids = [local_engine]
        else:
            chain_ids = [provider_mode]

        providers: list[TTSProvider] = []
        seen: set[str] = set()
        for pid in chain_ids:
            if pid in seen:
                continue
            prov = self.registry.get(pid)
            if prov is not None:
                providers.append(prov)
                seen.add(pid)
        return providers

    def _pick_deterministic(self, username: str, pool: list[str]) -> str:
        idx = zlib.crc32(username.lower().encode("utf-8")) % len(pool)
        return pool[idx]

    def voice_for_user(
        self,
        username: str,
        provider_override: str | None = None,
        local_engine_override: str | None = None,
    ) -> str:
        """Resolve VIP or deterministic chatter voice appropriate for the active provider."""
        provider_mode = str(provider_override or self.config.get("provider", "yandex")).strip().lower()

        # Yandex & Auto primary path preserve exact legacy VIP + random_pool behavior
        if provider_mode in ("yandex", "auto"):
            vip = self.config.get("vip_voices", {})
            for k, v in vip.items():
                if k.lower() == username.lower():
                    return v
            pool = self.config.get("random_pool", yandex_tts.DEFAULT_RANDOM_POOL)
            if not pool:
                pool = yandex_tts.DEFAULT_RANDOM_POOL
            return yandex_tts.pick_voice(username, pool)

        if provider_mode == "custom_http":
            return str(self.config.get("custom_http_voice") or "default").strip() or "default"

        chain = self.resolve_provider_chain(provider_override, local_engine_override)
        if not chain:
            return str(self.config.get("local_voice") or DEFAULT_SHERPA_VOICE)

        target = chain[0]
        voices = list(target.list_voices().keys())
        vip = self.config.get("vip_voices", {})
        for k, v in vip.items():
            if k.lower() == username.lower() and v in voices:
                return v

        configured_local = str(self.config.get("local_voice") or "").strip()
        if configured_local and (not voices or configured_local in voices):
            return configured_local
        if len(voices) > 1:
            return self._pick_deterministic(username, voices)
        if voices:
            return voices[0]
        return configured_local or DEFAULT_SHERPA_VOICE

    async def synthesize(
        self,
        text: str,
        voice: str = "",
        speed: str = "1.0",
        emotion: str = "neutral",
        provider_override: str | None = None,
        local_engine_override: str | None = None,
        cfg_override: dict[str, Any] | None = None,
    ) -> TTSAudio | None:
        """Synthesize speech using the resolved provider chain (with auto fallback)."""
        effective_cfg = dict(self.config)
        if cfg_override:
            effective_cfg.update(cfg_override)

        chain = self.resolve_provider_chain(provider_override, local_engine_override)
        if not chain:
            log.warning(
                "tts: no registered provider matched provider=%s local_engine=%s",
                provider_override or effective_cfg.get("provider", "yandex"),
                local_engine_override or effective_cfg.get("local_engine", "sherpa"),
            )
            return None

        for idx, prov in enumerate(chain):
            if not prov.is_available():
                if idx + 1 < len(chain):
                    log.debug("tts: skipping unavailable provider %s", prov.provider_id)
                else:
                    log.warning("tts: provider %s is not available", prov.provider_id)
                continue

            # When falling back from Yandex to a local provider, pick a valid local voice
            req_voice = voice
            if idx > 0 and prov.is_local:
                prov_voices = prov.list_voices()
                if req_voice not in prov_voices:
                    req_voice = str(effective_cfg.get("local_voice") or "")

            result = await prov.synthesize(
                text=text,
                voice=req_voice,
                speed=speed,
                emotion=emotion,
                cfg=effective_cfg,
            )
            if result is not None and result.data:
                if idx > 0:
                    log.info("tts: auto-fallback succeeded via provider=%s voice=%s", prov.provider_id, result.voice)
                return result

            if idx + 1 < len(chain):
                log.warning(
                    "tts: provider %s failed; falling back to %s",
                    prov.provider_id,
                    chain[idx + 1].provider_id,
                )

        return None

    def get_providers_payload(self) -> dict[str, Any]:
        """Return complete provider catalog & status payload for /api/tts/providers."""
        providers = [p.get_status() for p in self.registry.all()]
        builtin_ids = {"yandex", "sherpa", "custom_http"}
        plugins = [p for p in providers if p["id"] not in builtin_ids]
        return {
            "active_provider": str(self.config.get("provider", "yandex")).strip().lower(),
            "active_local_engine": str(self.config.get("local_engine", "sherpa")).strip().lower(),
            "providers": providers,
            "plugins": plugins,
            "plugin_errors": self.registry.plugin_errors,
        }

    def get_doctor_status(self) -> dict[str, Any]:
        """Return compact TTS health summary for /api/doctor."""
        mode = str(self.config.get("mode", "off")).strip().lower()
        provider = str(self.config.get("provider", "yandex")).strip().lower()
        local_engine = str(self.config.get("local_engine", "sherpa")).strip().lower()
        local_prov = self.registry.get(local_engine)
        local_status = local_prov.get_status() if local_prov is not None else {"available": False, "ready": False}
        chain = self.resolve_provider_chain()
        any_ready = any(p.get_status().get("ready", False) for p in chain)

        active_voice = str(self.config.get("voice", yandex_tts.FALLBACK_VOICE))
        if provider == "local":
            active_voice = str(self.config.get("local_voice", DEFAULT_SHERPA_VOICE))
        elif provider == "custom_http":
            active_voice = str(self.config.get("custom_http_voice", "default"))

        return {
            "mode": mode,
            "provider": provider,
            "local_engine": local_engine,
            "voice": active_voice,
            "volume": float(self.config.get("volume", 0.8)),
            "ready": True if mode == "off" else any_ready,
            "local_installed": bool(local_status.get("available", False)),
            "local_ready": bool(local_status.get("ready", False)),
            "installed_models": len(local_status.get("voices", {})),
            "registered_providers": list(self.registry.ids()),
        }


def create_default_tts_service(bridge_dir: Path | None = None) -> TTSService:
    """Create the default TTSService with built-in providers and discovered user plugins."""
    base_dir = Path(bridge_dir) if bridge_dir is not None else Path(__file__).resolve().parent.parent.parent
    models_dir = base_dir / "models" / "tts"
    plugins_dir = base_dir / "tts_plugins"

    registry = TTSRegistry()
    service = TTSService(registry=registry, models_dir=models_dir, plugins_dir=plugins_dir)
    registry.register(YandexTTSProvider())
    registry.register(SherpaTTSProvider(models_dir=models_dir))
    registry.register(CustomHttpTTSProvider(get_config=lambda: service.config))
    registry.discover_plugins(plugins_dir)
    return service
