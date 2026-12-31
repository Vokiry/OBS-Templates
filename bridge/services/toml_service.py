"""TOML serialization, validation, and escaping service."""

import math
import re

from tomllib import loads as toml_loads

from core.config_schema import (
    CONFIG_SECTIONS,
    DEFAULT_CONFIG,
    VALID_SEVEN_TV_SOURCES,
    VALID_THEMES,
    VALID_TRANSITION_EFFECTS,
    VALID_TTS_EMOTIONS,
    VALID_TTS_MODES,
    VALID_TTS_PROVIDERS,
    VALID_YOUTUBE_DOMAINS,
)
from core.net_guard import (
    is_safe_http_url,
    is_valid_public_https_url,
    is_valid_ws_url,
)
from services import yandex_tts
from services.network_service import (
    VALID_PLAYBACK_MODES,
    VALID_TRANSPORTS,
    is_valid_proxy_url,
)
from services.tts.custom_http_provider import is_valid_tts_http_url

_TTS_ENGINE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")


def toml_escape(val) -> str:
    """Escape string values for safe inclusion in TOML basic strings."""
    if val is None:
        return ""
    s = (
        str(val)
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\b", "\\b")
        .replace("\t", "\\t")
        .replace("\f", "\\f")
        .replace("\n", "\\n")
        .replace("\r", "\\r")
    )
    return "".join(ch if ord(ch) >= 0x20 and ord(ch) != 0x7F else f"\\u{ord(ch):04x}" for ch in s)


def _require_bool(cfg_section: dict, section_name: str, key: str) -> None:
    if key in cfg_section and not isinstance(cfg_section[key], bool):
        raise ValueError(f"{section_name}.{key} must be a boolean")


def validate_config(cfg: dict) -> None:
    """Reject syntactically valid but semantically unusable configuration values."""
    if not isinstance(cfg, dict):
        raise ValueError("configuration must be an object")
    for name in CONFIG_SECTIONS:
        if name in cfg and not isinstance(cfg[name], dict):
            raise ValueError(f"[{name}] must be a table")

    server = cfg.get("server", {})
    port = server.get("port", 8787)
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError("server.port must be an integer between 1 and 65535")
    host = server.get("host", "127.0.0.1")
    if not isinstance(host, str) or not host.strip() or any(ch.isspace() for ch in host.strip()):
        raise ValueError("server.host must be a non-empty host string")

    tw = cfg.get("twitch", {})
    _require_bool(tw, "twitch", "enabled")
    _require_bool(tw, "twitch", "include_follows")
    tw_redirect = tw.get("redirect_url", "http://localhost:3000")
    if not isinstance(tw_redirect, str) or (tw_redirect.strip() and not is_safe_http_url(tw_redirect)):
        raise ValueError("twitch.redirect_url must be empty or a valid http/https URL")

    tc = cfg.get("twitch_chat", {})
    _require_bool(tc, "twitch_chat", "enabled")
    fade = tc.get("fade_seconds", 45)
    if isinstance(fade, bool) or not isinstance(fade, int) or fade < 0:
        raise ValueError("twitch_chat.fade_seconds must be a non-negative integer")
    seven_tv_src = str(tc.get("seven_tv_source", "direct")).strip().lower()
    if seven_tv_src not in VALID_SEVEN_TV_SOURCES:
        raise ValueError(f"twitch_chat.seven_tv_source must be one of: {', '.join(VALID_SEVEN_TV_SOURCES)}")
    seven_tv_mirror = tc.get("seven_tv_mirror", "https://enhanced.jeetbot.cc")
    if not isinstance(seven_tv_mirror, str) or not is_valid_public_https_url(seven_tv_mirror, allow_empty=True):
        raise ValueError("twitch_chat.seven_tv_mirror must be empty or a public https URL")

    da = cfg.get("donationalerts", {})
    _require_bool(da, "donationalerts", "enabled")

    dx = cfg.get("donatex", {})
    _require_bool(dx, "donatex", "enabled")

    goal = cfg.get("goal", {})
    _require_bool(goal, "goal", "enabled")
    for key, default in (("current", 0.0), ("target", 10000.0)):
        try:
            value = float(goal.get(key, default))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"goal.{key} must be numeric") from exc
        if not math.isfinite(value):
            raise ValueError(f"goal.{key} must be finite")
    if float(goal.get("current", 0.0)) < 0:
        raise ValueError("goal.current must be non-negative")
    if float(goal.get("target", 10000.0)) <= 0:
        raise ValueError("goal.target must be positive")

    tts = cfg.get("tts", {})
    tts_mode = str(tts.get("mode", "off")).strip().lower()
    if tts_mode not in VALID_TTS_MODES:
        raise ValueError(f"tts.mode must be one of: {', '.join(VALID_TTS_MODES)}")
    tts_provider = str(tts.get("provider", "yandex")).strip().lower()
    if tts_provider not in VALID_TTS_PROVIDERS and not _TTS_ENGINE_ID_RE.match(tts_provider):
        raise ValueError(
            f"tts.provider must be one of {', '.join(VALID_TTS_PROVIDERS)} or a valid plugin id"
        )
    local_engine = str(tts.get("local_engine", "sherpa")).strip().lower()
    if not _TTS_ENGINE_ID_RE.match(local_engine):
        raise ValueError("tts.local_engine must be a valid engine identifier")
    local_threads = tts.get("local_threads", 2)
    if isinstance(local_threads, bool) or not isinstance(local_threads, int) or not 1 <= local_threads <= 8:
        raise ValueError("tts.local_threads must be an integer between 1 and 8")
    custom_http_url = tts.get("custom_http_url", "")
    if not isinstance(custom_http_url, str) or not is_valid_tts_http_url(custom_http_url):
        raise ValueError("tts.custom_http_url must be empty or a valid http/https URL")
    tts_endpoint = tts.get("endpoint", "")
    if tts_endpoint and (not isinstance(tts_endpoint, str) or not is_valid_ws_url(tts_endpoint)):
        raise ValueError("tts.endpoint must be empty or a valid ws/wss URL")
    tts_emotion = str(tts.get("emotion", "neutral")).strip().lower()
    if tts_emotion not in VALID_TTS_EMOTIONS:
        raise ValueError(f"tts.emotion must be one of: {', '.join(VALID_TTS_EMOTIONS)}")
    try:
        speed_val = float(tts.get("speed", "1.0"))
    except (TypeError, ValueError) as exc:
        raise ValueError("tts.speed must be numeric") from exc
    if not math.isfinite(speed_val) or not 0.1 <= speed_val <= 3.0:
        raise ValueError("tts.speed must be between 0.1 and 3.0")
    try:
        volume = float(tts.get("volume", 0.8))
    except (TypeError, ValueError) as exc:
        raise ValueError("tts.volume must be numeric") from exc
    if not math.isfinite(volume) or not 0 <= volume <= 1:
        raise ValueError("tts.volume must be between 0 and 1")
    max_length = tts.get("max_length", 200)
    if isinstance(max_length, bool) or not isinstance(max_length, int) or max_length < 1:
        raise ValueError("tts.max_length must be a positive integer")
    for key in ("random_pool", "blacklist"):
        value = tts.get(key, [])
        if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
            raise ValueError(f"tts.{key} must be an array of strings")
    vip = tts.get("vip_voices", {})
    if not isinstance(vip, dict) or any(
        not isinstance(k, str) or not isinstance(v, str) for k, v in vip.items()
    ):
        raise ValueError("tts.vip_voices must be a table mapping string nicknames to string voices")
    seen_vip_keys: set[str] = set()
    for k in vip:
        esc_k = toml_escape(k)
        if esc_k in seen_vip_keys:
            raise ValueError(f"tts.vip_voices contains duplicate key: {k!r}")
        seen_vip_keys.add(esc_k)

    appearance = cfg.get("appearance", {})
    theme = str(appearance.get("theme", DEFAULT_CONFIG["appearance"]["theme"])).strip()
    if theme not in VALID_THEMES:
        raise ValueError(f"appearance.theme must be one of: {', '.join(VALID_THEMES)}")

    media = cfg.get("media", {})
    _require_bool(media, "media", "enabled")
    _require_bool(media, "media", "auto_pause")
    _require_bool(media, "media", "show_lyrics")
    ignore = media.get("ignore", ["firefox"])
    if not isinstance(ignore, list) or any(not isinstance(item, str) for item in ignore):
        raise ValueError("media.ignore must be an array of strings")
    if media.get("youtube_domain", "youtube-nocookie.com") not in VALID_YOUTUBE_DOMAINS:
        raise ValueError("media.youtube_domain is invalid")

    transitions = cfg.get("transitions", {})
    _require_bool(transitions, "transitions", "enabled")
    effect = str(transitions.get("effect", "doom-melt")).strip()
    if effect not in VALID_TRANSITION_EFFECTS:
        raise ValueError(f"transitions.effect must be one of: {', '.join(VALID_TRANSITION_EFFECTS)}")
    duration = transitions.get("duration_ms", 600)
    if isinstance(duration, bool) or not isinstance(duration, int) or duration < 1:
        raise ValueError("transitions.duration_ms must be a positive integer")

    network = cfg.get("network", {})
    _require_bool(network, "network", "force_ipv4")
    transport = str(network.get("transport", "auto")).strip().lower()
    if transport not in VALID_TRANSPORTS:
        raise ValueError("network.transport must be one of: auto, direct, tls_split, local_proxy")
    playback_mode = str(network.get("playback_mode", "auto")).strip().lower()
    if playback_mode not in VALID_PLAYBACK_MODES:
        raise ValueError("network.playback_mode must be one of: auto, relay, iframe")
    proxy_url = network.get("proxy_url", "")
    if not isinstance(proxy_url, str) or not is_valid_proxy_url(proxy_url):
        raise ValueError("network.proxy_url must be empty or a valid http/https/socks5/socks5h URL")


def serialize_toml(cfg: dict) -> str:
    """Validate and serialize configuration dictionary to strict TOML format."""
    validate_config(cfg)
    lines = [
        "[server]",
        f'host = "{toml_escape(cfg.get("server", {}).get("host", "127.0.0.1"))}"',
        f"port = {int(cfg.get('server', {}).get('port', 8787))}",
        "",
        "[twitch]",
        f"enabled = {str(cfg.get('twitch', {}).get('enabled', False)).lower()}",
        f'client_id = "{toml_escape(cfg.get("twitch", {}).get("client_id", ""))}"',
        f'client_secret = "{toml_escape(cfg.get("twitch", {}).get("client_secret", ""))}"',
        f"include_follows = {str(cfg.get('twitch', {}).get('include_follows', False)).lower()}",
        f'redirect_url = "{toml_escape(cfg.get("twitch", {}).get("redirect_url", "http://localhost:3000"))}"',
        "",
        "[twitch_chat]",
        f"enabled = {str(cfg.get('twitch_chat', {}).get('enabled', False)).lower()}",
        f'channel = "{toml_escape(cfg.get("twitch_chat", {}).get("channel", ""))}"',
        f'seven_tv_source = "{toml_escape(cfg.get("twitch_chat", {}).get("seven_tv_source", "direct"))}"',
        f'seven_tv_mirror = "{toml_escape(cfg.get("twitch_chat", {}).get("seven_tv_mirror", "https://enhanced.jeetbot.cc"))}"',
        f"fade_seconds = {int(cfg.get('twitch_chat', {}).get('fade_seconds', 45))}",
        "",
        "[donationalerts]",
        f"enabled = {str(cfg.get('donationalerts', {}).get('enabled', False)).lower()}",
        f'client_id = "{toml_escape(cfg.get("donationalerts", {}).get("client_id", ""))}"',
        f'client_secret = "{toml_escape(cfg.get("donationalerts", {}).get("client_secret", ""))}"',
        f'access_token = "{toml_escape(cfg.get("donationalerts", {}).get("access_token", ""))}"',
        "",
        "[donatex]",
        f"enabled = {str(cfg.get('donatex', {}).get('enabled', False)).lower()}",
        f'token = "{toml_escape(cfg.get("donatex", {}).get("token", ""))}"',
        *(
            [f'api_key = "{toml_escape(cfg["donatex"]["api_key"])}"']
            if cfg.get("donatex", {}).get("api_key")
            else []
        ),
        "",
        "[goal]",
        f"enabled = {str(cfg.get('goal', {}).get('enabled', False)).lower()}",
        f'title = "{toml_escape(cfg.get("goal", {}).get("title", "Сбор на цель"))}"',
        f"current = {float(cfg.get('goal', {}).get('current', 0.0)):.2f}",
        f"target = {float(cfg.get('goal', {}).get('target', 10000.0)):.2f}",
        f'currency = "{toml_escape(cfg.get("goal", {}).get("currency", "RUB"))}"',
        "",
        "# 6. TEXT-TO-SPEECH (MODULAR: YANDEX CLOUD / SHERPA-ONNX LOCAL / CUSTOM HTTP)",
        "[tts]",
        f'mode = "{toml_escape(cfg.get("tts", {}).get("mode", "off"))}"',
        f'provider = "{toml_escape(str(cfg.get("tts", {}).get("provider", "yandex")).strip().lower())}"',
        f'local_engine = "{toml_escape(str(cfg.get("tts", {}).get("local_engine", "sherpa")).strip().lower())}"',
        f'local_voice = "{toml_escape(cfg.get("tts", {}).get("local_voice", "ru_dmitri"))}"',
        f"local_threads = {int(cfg.get('tts', {}).get('local_threads', 2))}",
        f'custom_http_url = "{toml_escape(str(cfg.get("tts", {}).get("custom_http_url", "")).strip())}"',
        f'custom_http_model = "{toml_escape(cfg.get("tts", {}).get("custom_http_model", "tts-1"))}"',
        f'custom_http_voice = "{toml_escape(cfg.get("tts", {}).get("custom_http_voice", "default"))}"',
        *(
            [f'custom_http_api_key = "{toml_escape(cfg["tts"]["custom_http_api_key"])}"']
            if cfg.get("tts", {}).get("custom_http_api_key")
            else []
        ),
        f'voice = "{toml_escape(cfg.get("tts", {}).get("voice", "shitova.us"))}"',
        f'speed = "{toml_escape(cfg.get("tts", {}).get("speed", "1.0"))}"',
        f'emotion = "{toml_escape(cfg.get("tts", {}).get("emotion", "neutral"))}"',
        f"volume = {float(cfg.get('tts', {}).get('volume', 0.8)):.2f}",
        f"max_length = {int(cfg.get('tts', {}).get('max_length', 200))}",
        f'reward_name = "{toml_escape(cfg.get("tts", {}).get("reward_name", "TTS"))}"',
        f'auth_token = "{toml_escape(cfg.get("tts", {}).get("auth_token", yandex_tts.DEFAULT_AUTH_TOKEN))}"',
        *(
            [f'endpoint = "{toml_escape(cfg["tts"]["endpoint"])}"']
            if cfg.get("tts", {}).get("endpoint")
            else []
        ),
        "",
    ]

    # Serialize random_pool as TOML array
    pool = cfg.get("tts", {}).get("random_pool", yandex_tts.DEFAULT_RANDOM_POOL)
    pool_str = ", ".join(f'"{toml_escape(v)}"' for v in pool)
    lines.insert(-1, f"random_pool = [{pool_str}]")

    # Serialize blacklist as TOML array (always emit so empty list clears previous values cleanly)
    blacklist = cfg.get("tts", {}).get("blacklist", [])
    bl_str = ", ".join(f'"{toml_escape(w)}"' for w in blacklist)
    lines.insert(-1, f"blacklist = [{bl_str}]")

    # Serialize vip_voices as [tts.vip_voices] sub-table
    vip = cfg.get("tts", {}).get("vip_voices", {})
    if vip:
        lines.append("[tts.vip_voices]")
        for nick, voice in vip.items():
            lines.append(f'"{toml_escape(nick)}" = "{toml_escape(voice)}"')
        lines.append("")

    # 7. APPEARANCE & THEME PRESET
    lines.append("[appearance]")
    default_theme = DEFAULT_CONFIG["appearance"]["theme"]
    lines.append(f'theme = "{toml_escape(cfg.get("appearance", {}).get("theme", default_theme))}"')
    lines.append("")

    # 7b. ENDING CARD
    if "ending" in cfg:
        end = cfg["ending"]
        lines.append("[ending]")
        lines.append(f'message = "{toml_escape(end.get("message", "thanks for watching"))}"')
        lines.append(f'next_stream = "{toml_escape(end.get("next_stream", ""))}"')
        lines.append(f'twitch = "{toml_escape(end.get("twitch", ""))}"')
        lines.append(f'discord = "{toml_escape(end.get("discord", ""))}"')
        lines.append("")

    # 8. SCENE TRANSITIONS
    if "transitions" in cfg:
        tr = cfg["transitions"]
        lines.append("[transitions]")
        lines.append(f'enabled = {str(tr.get("enabled", True)).lower()}')
        lines.append(f'effect = "{toml_escape(tr.get("effect", "doom-melt"))}"')
        lines.append(f'duration_ms = {int(tr.get("duration_ms", 600))}')
        lines.append("")

    # 9. CROSS-PLATFORM MEDIA PLAYER & LYRICS
    if "media" in cfg:
        med = cfg["media"]
        lines.append("[media]")
        lines.append(f'enabled = {str(med.get("enabled", False)).lower()}')
        lines.append(f'player = "{toml_escape(med.get("player", "auto"))}"')
        lines.append(f'auto_pause = {str(med.get("auto_pause", True)).lower()}')
        lines.append(f'show_lyrics = {str(med.get("show_lyrics", True)).lower()}')
        ign = med.get("ignore", ["firefox"])
        ign_str = ", ".join(f'"{toml_escape(x)}"' for x in ign)
        lines.append(f'ignore = [{ign_str}]')
        lines.append(f'youtube_domain = "{toml_escape(med.get("youtube_domain", "youtube-nocookie.com"))}"')
        lines.append("")

    # 10. NETWORK / YOUTUBE DPI BYPASS & RELAY
    if "network" in cfg:
        net = cfg["network"]
        lines.append("[network]")
        lines.append(f'transport = "{toml_escape(str(net.get("transport", "auto")).strip().lower())}"')
        lines.append(f'proxy_url = "{toml_escape(str(net.get("proxy_url", "")).strip())}"')
        lines.append(f'force_ipv4 = {str(bool(net.get("force_ipv4", True))).lower()}')
        lines.append(f'playback_mode = "{toml_escape(str(net.get("playback_mode", "auto")).strip().lower())}"')
        lines.append("")

    output = "\n".join(lines)
    # Self-check: never emit syntactically invalid TOML
    toml_loads(output)
    return output
