"""Adapter process supervisor with per-instance runtime state and hot-reloading support."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

log = logging.getLogger("bridge.adapter_manager")


@dataclass
class AdapterRuntimeState:
    """Isolated runtime status owned by a single adapter launch generation."""

    connected: bool = False
    error: str | None = None
    instance: Any = None


async def watch(name: str, coro) -> None:
    """Supervise an adapter coroutine, catching errors and preventing crashes."""
    try:
        await coro
    except asyncio.CancelledError:
        pass
    except Exception:
        log.exception("adapter %r failed", name)


class AdapterManager:
    """Manages adapter lifecycles with hot-reloading and isolated per-instance status."""

    ADAPTER_NAMES: tuple[str, ...] = ("twitch", "twitch_chat", "donationalerts", "donatex")

    def __init__(self, broadcast, network_service: Any = None):
        self.broadcast = broadcast
        self.network_service = network_service
        self.tasks: dict[str, asyncio.Task] = {}
        self.configs: dict[str, dict] = {}
        self.states: dict[str, bool] = {name: False for name in self.ADAPTER_NAMES}
        self._runtime: dict[str, AdapterRuntimeState] = {}

    def _prepare_sections(self, full_config: dict) -> dict[str, tuple[str, dict]]:
        tc_cfg = dict(full_config.get("twitch_chat", {}))
        tw_cfg = full_config.get("twitch", {})
        if tw_cfg.get("client_id") and not tc_cfg.get("client_id"):
            tc_cfg["client_id"] = tw_cfg["client_id"]
            tc_cfg["client_secret"] = tw_cfg.get("client_secret", "")

        server_cfg = full_config.get("server", {})
        da_cfg = dict(full_config.get("donationalerts", {}))
        da_cfg["_server_host"] = str(server_cfg.get("host", "127.0.0.1"))
        da_cfg["_server_port"] = int(server_cfg.get("port", 8787))

        return {
            "twitch": ("adapters.twitch", dict(tw_cfg)),
            "twitch_chat": ("adapters.twitch_chat", tc_cfg),
            "donationalerts": ("adapters.donationalerts", da_cfg),
            "donatex": ("adapters.donatex", dict(full_config.get("donatex", {}))),
        }

    def _launch_adapter(self, name: str, module_path: str, section: dict) -> None:
        runtime_state = AdapterRuntimeState()
        self._runtime[name] = runtime_state
        run_cfg = dict(section)
        run_cfg["_runtime_state"] = runtime_state
        if self.network_service is not None:
            run_cfg["_network_service"] = self.network_service
        module = __import__(module_path, fromlist=["run"])
        self.tasks[name] = asyncio.create_task(watch(name, module.run(run_cfg, self.broadcast)))

    async def start_all(self, full_config: dict) -> None:
        """Start all enabled adapters as supervised background tasks."""
        sections = self._prepare_sections(full_config)
        for name, (module_path, section) in sections.items():
            self.configs[name] = dict(section)
            enabled = bool(section.get("enabled"))
            self.states[name] = enabled
            if not enabled:
                self._runtime.pop(name, None)
                continue
            log.info("starting adapter: %s", name)
            self._launch_adapter(name, module_path, section)

    async def restart_adapter(self, name: str, module_path: str, section: dict) -> None:
        """Cancel an existing adapter task and start a fresh instance with isolated state."""
        if name in self.tasks:
            t = self.tasks.pop(name)
            t.cancel()
            try:
                await asyncio.wait_for(t, timeout=2.0)
            except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
                pass

        self.configs[name] = dict(section)
        enabled = bool(section.get("enabled"))
        self.states[name] = enabled
        if enabled:
            log.info("hot-reloading adapter: %s", name)
            self._launch_adapter(name, module_path, section)
        else:
            self._runtime.pop(name, None)
            log.info("adapter %s disabled", name)

    async def reload_if_changed(self, full_config: dict) -> None:
        """Compare config with active adapters and hot-reload any sections that changed."""
        sections = self._prepare_sections(full_config)
        for name, (module_path, section) in sections.items():
            if section != self.configs.get(name):
                await self.restart_adapter(name, module_path, section)

    async def stop_all(self) -> None:
        """Gracefully cancel and stop all running adapter tasks."""
        for t in self.tasks.values():
            t.cancel()
        if self.tasks:
            try:
                await asyncio.wait_for(
                    asyncio.gather(*self.tasks.values(), return_exceptions=True),
                    timeout=2.0,
                )
            except (asyncio.TimeoutError, Exception):
                pass
        self.tasks.clear()
        self._runtime.clear()

    def is_adapter_connected(self, name: str) -> bool:
        """Return whether the active runtime generation of *name* is connected."""
        rt = self._runtime.get(name)
        return bool(rt and rt.connected)

    async def skip_media_track(self, donation_id: str | None = None) -> bool:
        """Skip currently playing DonateX track if DonateX adapter is actively running."""
        rt = self._runtime.get("donatex")
        inst = rt.instance if rt else None
        if inst is not None and hasattr(inst, "skip_current_track"):
            return bool(await inst.skip_current_track(donation_id=donation_id))
        return False

    async def skip_donations(self) -> bool:
        """Skip active donations on any running donation adapter (no eager imports)."""
        skipped = False
        dx_rt = self._runtime.get("donatex")
        if dx_rt and dx_rt.instance is not None and hasattr(dx_rt.instance, "skip_current_donation"):
            if await dx_rt.instance.skip_current_donation():
                skipped = True
        da_rt = self._runtime.get("donationalerts")
        if da_rt and da_rt.instance is not None:
            log.info("donationalerts: alert skip processed")
            skipped = True
        return skipped

    def get_adapter_statuses(self) -> dict[str, dict]:
        """Collect isolated live connection status from all adapters."""
        res = {}
        for name in self.ADAPTER_NAMES:
            enabled = bool(self.configs.get(name, {}).get("enabled"))
            if not enabled:
                res[name] = {"enabled": False, "connected": False, "status": "off", "error": None}
                continue

            rt = self._runtime.get(name)
            if rt is not None:
                connected = bool(rt.connected)
                err = rt.error
                status = "connected" if connected else ("error" if err else "connecting")
                res[name] = {"enabled": True, "connected": connected, "status": status, "error": err}
            else:
                res[name] = {"enabled": True, "connected": False, "status": "connecting", "error": None}
        return res
