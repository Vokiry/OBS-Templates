"""Adapter process supervisor with per-instance runtime state and hot-reloading support."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger("bridge.adapter_manager")


@dataclass
class AdapterRuntimeState:
    """Isolated runtime status owned by a single adapter launch generation."""

    connected: bool = False
    error: str | None = None
    instance: Any = None
    capabilities: set[str] = field(default_factory=set)


async def watch(name: str, coro, runtime_state: AdapterRuntimeState | None = None) -> None:
    """Supervise an adapter coroutine, capturing fatal errors into runtime_state."""
    try:
        await coro
    except asyncio.CancelledError:
        pass
    except Exception as exc:
        log.exception("adapter %r failed", name)
        if runtime_state is not None:
            runtime_state.connected = False
            runtime_state.error = str(exc) or exc.__class__.__name__


class AdapterManager:
    """Manages adapter lifecycles with hot-reloading and isolated per-instance status."""

    ADAPTER_NAMES: tuple[str, ...] = ("twitch", "twitch_chat", "donationalerts", "donatex")

    def __init__(self, broadcast, network_service: Any = None, data_dir: Path | None = None):
        self.broadcast = broadcast
        self.network_service = network_service
        self.data_dir = data_dir
        self.tasks: dict[str, asyncio.Task] = {}
        self.configs: dict[str, dict] = {}
        self.states: dict[str, bool] = {name: False for name in self.ADAPTER_NAMES}
        self._runtime: dict[str, AdapterRuntimeState] = {}
        self._lock = asyncio.Lock()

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
        run_cfg["_is_adapter_connected"] = self.is_adapter_connected
        run_cfg["_has_capability"] = self.has_adapter_capability
        if self.network_service is not None:
            run_cfg["_network_service"] = self.network_service
        if self.data_dir is not None:
            run_cfg["_data_dir"] = self.data_dir
        module = __import__(module_path, fromlist=["run"])
        self.tasks[name] = asyncio.create_task(
            watch(name, module.run(run_cfg, self.broadcast), runtime_state)
        )

    async def start_all(self, full_config: dict) -> None:
        """Start all enabled adapters as supervised background tasks."""
        async with self._lock:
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
        async with self._lock:
            await self._restart_adapter_locked(name, module_path, section)

    async def _restart_adapter_locked(self, name: str, module_path: str, section: dict) -> None:
        old_task = self.tasks.pop(name, None)
        if old_task is not None:
            old_task.cancel()
            try:
                await asyncio.wait_for(asyncio.shield(old_task), timeout=4.0)
            except asyncio.CancelledError:
                if not old_task.done():
                    raise
            except asyncio.TimeoutError:
                log.warning("adapter %r did not stop within 4s; refusing duplicate launch", name)
                self.tasks[name] = old_task
                return
            except Exception:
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
        async with self._lock:
            sections = self._prepare_sections(full_config)
            for name, (module_path, section) in sections.items():
                if section != self.configs.get(name):
                    await self._restart_adapter_locked(name, module_path, section)

    async def stop_all(self) -> None:
        """Gracefully cancel and stop all running adapter tasks."""
        async with self._lock:
            tasks = list(self.tasks.values())
            for t in tasks:
                t.cancel()
            if tasks:
                try:
                    await asyncio.wait_for(
                        asyncio.gather(*tasks, return_exceptions=True),
                        timeout=4.0,
                    )
                except (asyncio.TimeoutError, Exception):
                    pass
            self.tasks.clear()
            self._runtime.clear()

    def is_adapter_connected(self, name: str) -> bool:
        """Return whether the active runtime generation of *name* is connected."""
        rt = self._runtime.get(name)
        return bool(rt and rt.connected)

    def has_adapter_capability(self, name: str, capability: str) -> bool:
        """Return whether the active connected adapter generation registered *capability*."""
        rt = self._runtime.get(name)
        return bool(rt and rt.connected and capability in rt.capabilities)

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
            task = self.tasks.get(name)
            if rt is not None:
                connected = bool(rt.connected)
                err = rt.error
                if connected:
                    status = "connected"
                elif err:
                    status = "error"
                elif task is not None and task.done():
                    status = "error"
                    err = err or "adapter stopped unexpectedly"
                else:
                    status = "connecting"
                res[name] = {"enabled": True, "connected": connected, "status": status, "error": err}
            else:
                res[name] = {"enabled": True, "connected": False, "status": "connecting", "error": None}
        return res
