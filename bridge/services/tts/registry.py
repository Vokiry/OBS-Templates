"""Provider registry and safe drop-in plugin loader for custom TTS engines."""

from __future__ import annotations

import importlib.util
import logging
from pathlib import Path

from services.tts.base import TTSProvider

log = logging.getLogger("bridge.tts.registry")


class TTSRegistry:
    """Maintains built-in and externally plugged TTS providers."""

    def __init__(self) -> None:
        self._providers: dict[str, TTSProvider] = {}
        self._plugin_errors: dict[str, str] = {}

    def register(self, provider: TTSProvider) -> None:
        """Register or replace a TTS provider by its provider_id."""
        pid = str(getattr(provider, "provider_id", "")).strip().lower()
        if not pid:
            raise ValueError("TTSProvider must define a non-empty provider_id")
        self._providers[pid] = provider

    def unregister(self, provider_id: str) -> None:
        """Unregister and unload a provider if present."""
        pid = str(provider_id or "").strip().lower()
        prov = self._providers.pop(pid, None)
        if prov is not None:
            try:
                prov.unload()
            except Exception:
                log.debug("tts registry: unload failed for %s", pid, exc_info=True)

    def get(self, provider_id: str) -> TTSProvider | None:
        return self._providers.get(str(provider_id or "").strip().lower())

    def all(self) -> list[TTSProvider]:
        return list(self._providers.values())

    def ids(self) -> tuple[str, ...]:
        return tuple(self._providers.keys())

    @property
    def plugin_errors(self) -> dict[str, str]:
        return dict(self._plugin_errors)

    def discover_plugins(self, plugins_dir: Path) -> list[str]:
        """Load optional user TTS engine plugins from *plugins_dir*.

        Each plugin file (`*.py`, excluding names starting with `_`) should expose
        a callable `register(registry: TTSRegistry) -> None`.
        Broken plugins are logged and isolated so the bridge never fails to start.
        """
        loaded: list[str] = []
        self._plugin_errors.clear()
        if not plugins_dir.exists() or not plugins_dir.is_dir():
            return loaded

        for py_file in sorted(plugins_dir.glob("*.py")):
            if py_file.name.startswith("_"):
                continue
            mod_name = f"tts_plugin_{py_file.stem}"
            try:
                spec = importlib.util.spec_from_file_location(mod_name, py_file)
                if spec is None or spec.loader is None:
                    raise ImportError(f"cannot create module spec for {py_file.name}")
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                register_fn = getattr(module, "register", None)
                if not callable(register_fn):
                    raise AttributeError("plugin module must define register(registry)")
                before = set(self._providers.keys())
                register_fn(self)
                added = sorted(set(self._providers.keys()) - before)
                loaded.extend(added or [py_file.stem])
                log.info("tts plugin loaded: %s (%s)", py_file.name, ", ".join(added) if added else "updated")
            except Exception as exc:
                self._plugin_errors[py_file.name] = str(exc)
                log.warning("tts plugin failed to load (%s): %s", py_file.name, exc)

        return loaded
