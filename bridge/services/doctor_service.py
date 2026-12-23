"""System Doctor diagnostic service."""

import sys
from pathlib import Path

from core.config_schema import get_with_defaults
from services.seven_tv_service import get_cached_badges


def collect_doctor_diagnostics(
    config: dict,
    broadcaster,
    project_root: Path,
    src_dir: Path,
    adapter_mgr=None,
    adapter_states=None,
    network_service=None,
    config_path: Path | None = None,
) -> dict:
    """Collect runtime diagnostic health report for all system modules."""
    server_cfg = get_with_defaults(config, "server")
    tc_cfg = get_with_defaults(config, "twitch_chat")
    tw_cfg = get_with_defaults(config, "twitch")
    da_cfg = get_with_defaults(config, "donationalerts")
    dx_cfg = get_with_defaults(config, "donatex")
    tts_cfg = get_with_defaults(config, "tts")
    goal_cfg = get_with_defaults(config, "goal")

    cached_badges = get_cached_badges()
    token_dir = config_path.parent if config_path is not None else (project_root / "bridge")
    has_twitch_token = (token_dir / ".twitch_token.json").exists()
    has_da_token = (token_dir / ".da_token.json").exists()

    da_secret = str(da_cfg.get("client_secret", "")).strip()
    da_raw_tok = str(da_cfg.get("access_token", "")).strip()
    da_has_oauth_pair = bool(
        str(da_cfg.get("client_id", "")).strip()
        and (da_secret or (len(da_raw_tok) == 40 and not da_raw_tok.startswith("eyJ")))
    )
    da_has_manual_token = bool(da_raw_tok and (len(da_raw_tok) != 40 or da_raw_tok.startswith("eyJ")))

    sounds_dir = src_dir / "sounds"
    audio_exts = {".wav", ".mp3", ".ogg", ".flac"}
    sounds_count = (
        sum(1 for f in sounds_dir.iterdir() if f.is_file() and f.suffix.lower() in audio_exts)
        if sounds_dir.exists()
        else 0
    )
    statuses = (
        adapter_mgr.get_adapter_statuses()
        if adapter_mgr and hasattr(adapter_mgr, "get_adapter_statuses")
        else {}
    )

    return {
        "status": "ok",
        "server": {
            "host": server_cfg.get("host", "127.0.0.1"),
            "port": int(server_cfg.get("port", 8787)),
        },
        "overlays": {"count": len(broadcaster.clients)},
        "twitch_chat": {
            "enabled": bool(tc_cfg.get("enabled")),
            "channel": tc_cfg.get("channel", "").strip(),
            "connected": statuses.get("twitch_chat", {}).get("connected", False),
            "status": statuses.get("twitch_chat", {}).get("status", "off"),
            "error": statuses.get("twitch_chat", {}).get("error"),
            "badges_count": len(cached_badges) if cached_badges else 0,
            "emotes_count": len(broadcaster.last_7tv_emotes.get("emotes", []))
            if broadcaster.last_7tv_emotes
            else 0,
            "fade_seconds": int(tc_cfg.get("fade_seconds", 45)),
        },
        "twitch": {
            "enabled": bool(tw_cfg.get("enabled")),
            "configured": bool(tw_cfg.get("client_id") and tw_cfg.get("client_secret")),
            "authenticated": has_twitch_token,
            "connected": statuses.get("twitch", {}).get("connected", False),
            "status": statuses.get("twitch", {}).get("status", "off"),
            "error": statuses.get("twitch", {}).get("error"),
        },
        "donationalerts": {
            "enabled": bool(da_cfg.get("enabled")),
            "configured": da_has_oauth_pair or da_has_manual_token,
            "authenticated": has_da_token or da_has_manual_token,
            "connected": statuses.get("donationalerts", {}).get("connected", False),
            "status": statuses.get("donationalerts", {}).get("status", "off"),
            "error": statuses.get("donationalerts", {}).get("error"),
        },
        "donatex": {
            "enabled": bool(dx_cfg.get("enabled")),
            "configured": bool(dx_cfg.get("token") or dx_cfg.get("api_key")),
            "connected": statuses.get("donatex", {}).get("connected", False),
            "status": statuses.get("donatex", {}).get("status", "off"),
            "error": statuses.get("donatex", {}).get("error"),
        },
        "sounds": {
            "count": sounds_count,
            "master_volume": broadcaster.last_sounds_config.get("masterVolume", 0.7)
            if broadcaster.last_sounds_config
            else 0.7,
        },
        "tts": (
            broadcaster.tts_service.get_doctor_status()
            if getattr(broadcaster, "tts_service", None) is not None
            else {
                "mode": tts_cfg.get("mode", "off"),
                "provider": tts_cfg.get("provider", "yandex"),
                "local_engine": tts_cfg.get("local_engine", "sherpa"),
                "voice": tts_cfg.get("voice", "shitova.us"),
                "volume": float(tts_cfg.get("volume", 0.8)),
                "ready": True,
                "local_installed": False,
                "local_ready": False,
                "installed_models": 0,
                "registered_providers": ["yandex"],
            }
        ),
        "goal": {
            "enabled": bool(goal_cfg.get("enabled")),
            "title": goal_cfg.get("title", ""),
            "current": float(goal_cfg.get("current", 0)),
            "target": float(goal_cfg.get("target", 10000)),
        },
        "media": {
            "enabled": bool(config.get("media", {}).get("enabled", False)),
            "platform": sys.platform,
            "player": (broadcaster.last_now_playing or {}).get("player", ""),
            "status": (broadcaster.last_now_playing or {}).get("status", "Stopped"),
            "track": (
                f"{(broadcaster.last_now_playing or {}).get('artist', '')} — {(broadcaster.last_now_playing or {}).get('title', '')}"
                if (broadcaster.last_now_playing or {}).get("artist") and (broadcaster.last_now_playing or {}).get("title")
                else (broadcaster.last_now_playing or {}).get("title", "")
            ),
            "has_lyrics": bool((broadcaster.last_lyrics or {}).get("has_synced", False)),
        },
        "network": (
            network_service.get_public_status()
            if network_service is not None
            else {
                "transport": config.get("network", {}).get("transport", "auto"),
                "playbackMode": config.get("network", {}).get("playback_mode", "auto"),
                "ytDlpAvailable": False,
                "tlsSplitRunning": False,
            }
        ),
        "stream_stats": broadcaster.last_stream_stats,
    }
