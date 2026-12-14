"""Shared runtime configuration hot-apply service used by /api/config and /api/backup/import."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from core.config_schema import get_with_defaults
from services.sound_service import get_sounds_catalog, save_sounds_catalog


async def apply_runtime_config(
    *,
    config: dict,
    new_config: dict,
    broadcaster: Any,
    src_dir: Path,
    target_config_path: Path,
    adapter_mgr: Any = None,
    adapter_states: dict[str, bool] | None = None,
    media_service: Any = None,
    media_coordinator: Any = None,
    network_service: Any = None,
    changed_sections: set[str] | None = None,
    sounds_payload: dict | None = None,
    reload_sounds_from_disk: bool = False,
) -> None:
    """Commit validated configuration to live runtime services and broadcast overlay updates."""
    config.clear()
    config.update(copy.deepcopy(new_config))

    apply_all = changed_sections is None

    def _changed(*names: str) -> bool:
        return apply_all or any(n in changed_sections for n in names)

    if adapter_states is not None:
        for name in ("twitch", "twitch_chat", "donationalerts", "donatex"):
            adapter_states[name] = bool(config.get(name, {}).get("enabled", False))

    if _changed("twitch_chat"):
        tc = get_with_defaults(config, "twitch_chat")
        broadcaster.last_chat_config = {
            "type": "chat_config",
            "fadeSeconds": int(tc.get("fade_seconds", 45)),
        }
        await broadcaster.broadcast(broadcaster.last_chat_config)

    if _changed("goal"):
        broadcaster.init_goal(get_with_defaults(config, "goal"), target_config_path)
        if broadcaster.last_goal:
            await broadcaster.broadcast(broadcaster.last_goal)

    if _changed("tts"):
        broadcaster.init_tts(get_with_defaults(config, "tts"))

    if _changed("appearance"):
        broadcaster.init_appearance(get_with_defaults(config, "appearance"))
        if broadcaster.last_theme:
            await broadcaster.broadcast(broadcaster.last_theme)

    if _changed("ending", "twitch_chat"):
        broadcaster.init_ending(
            config.get("ending"),
            config.get("twitch_chat", {}).get("channel", ""),
        )
        if broadcaster.last_ending_config:
            await broadcaster.broadcast(broadcaster.last_ending_config)

    # Sounds update (from POST /api/config or backup restore)
    if sounds_payload is not None and "mapping" in sounds_payload:
        master_vol = sounds_payload.get("masterVolume", 0.7)
        sound_data = save_sounds_catalog(src_dir, sounds_payload["mapping"], master_volume=master_vol)
        await broadcaster.broadcast(
            {
                "type": "sounds_update",
                "sounds": sound_data.get("sounds", {}),
                "masterVolume": sound_data.get("masterVolume", master_vol),
            }
        )
    elif reload_sounds_from_disk:
        sounds_json_path = src_dir / "sounds" / "sounds.json"
        broadcast_sounds = None
        if sounds_json_path.exists():
            try:
                raw_sounds = json.loads(sounds_json_path.read_text(encoding="utf-8"))
                if isinstance(raw_sounds, dict) and isinstance(raw_sounds.get("sounds"), dict):
                    broadcast_sounds = {
                        "type": "sounds_update",
                        "sounds": raw_sounds.get("sounds", {}),
                        "masterVolume": float(raw_sounds.get("masterVolume", 0.7)),
                    }
            except Exception:
                pass
        if broadcast_sounds is None:
            sounds_data = get_sounds_catalog(src_dir)
            broadcast_sounds = {
                "type": "sounds_update",
                "sounds": {
                    k: {"file": f"../sounds/{v}", "volume": 0.8}
                    for k, v in sounds_data.get("mapping", {}).items()
                },
                "masterVolume": sounds_data.get("masterVolume", 0.7),
            }
        await broadcaster.broadcast(broadcast_sounds)

    # Reconfigure network first so reloaded adapters (e.g. twitch_chat 7TV) use updated transport
    if _changed("network") and network_service is not None:
        await network_service.reconfigure(get_with_defaults(config, "network"))

    if adapter_mgr is not None:
        await adapter_mgr.reload_if_changed(config)

    if _changed("media"):
        med_cfg = get_with_defaults(config, "media")
        if media_service is not None:
            await media_service.reconfigure(med_cfg)
        if media_coordinator is not None:
            media_coordinator.auto_pause_enabled = bool(med_cfg.get("auto_pause", True))

    if _changed("media", "network"):
        net_status = network_service.get_public_status() if network_service is not None else {}
        med_cfg = get_with_defaults(config, "media")
        net_cfg = get_with_defaults(config, "network")
        await broadcaster.broadcast(
            {
                "type": "media_config",
                "youtubeDomain": med_cfg.get("youtube_domain", "youtube-nocookie.com"),
                "playbackMode": net_status.get("playbackMode", net_cfg.get("playback_mode", "auto")),
                "ytDlpAvailable": bool(net_status.get("ytDlpAvailable", False)),
                "transport": net_status.get("transport", net_cfg.get("transport", "auto")),
            }
        )
