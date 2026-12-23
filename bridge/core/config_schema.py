"""Canonical configuration defaults, section list, and enum definitions."""

from __future__ import annotations

import copy

from services import yandex_tts

CONFIG_SECTIONS: tuple[str, ...] = (
    "server",
    "twitch",
    "twitch_chat",
    "donationalerts",
    "donatex",
    "goal",
    "tts",
    "appearance",
    "ending",
    "transitions",
    "media",
    "network",
)

VALID_SEVEN_TV_SOURCES: tuple[str, ...] = ("direct", "mirror", "auto")
VALID_TTS_MODES: tuple[str, ...] = ("off", "all", "rewards")
VALID_TTS_PROVIDERS: tuple[str, ...] = ("yandex", "local", "auto", "custom_http")
VALID_TTS_EMOTIONS: tuple[str, ...] = ("neutral", "good", "evil")
VALID_THEMES: tuple[str, ...] = (
    "glacial-harmony",
    "mocha-teal",
    "mocha-harmony",
    "mocha-mauve",
    "mocha-sky",
    "classic",
)
VALID_TRANSITION_EFFECTS: tuple[str, ...] = ("doom-melt", "datamosh", "scanline")
VALID_YOUTUBE_DOMAINS: tuple[str, ...] = ("youtube.com", "youtube-nocookie.com")

DEFAULT_CONFIG: dict[str, dict] = {
    "server": {
        "host": "127.0.0.1",
        "port": 8787,
    },
    "twitch": {
        "enabled": False,
        "client_id": "",
        "client_secret": "",
        "include_follows": False,
        "redirect_url": "http://localhost:3000",
    },
    "twitch_chat": {
        "enabled": False,
        "channel": "",
        "seven_tv_source": "direct",
        "seven_tv_mirror": "https://enhanced.jeetbot.cc",
        "fade_seconds": 45,
    },
    "donationalerts": {
        "enabled": False,
        "client_id": "",
        "client_secret": "",
        "access_token": "",
    },
    "donatex": {
        "enabled": False,
        "token": "",
    },
    "goal": {
        "enabled": False,
        "title": "Сбор на цель",
        "current": 0.0,
        "target": 10000.0,
        "currency": "RUB",
    },
    "tts": {
        "mode": "off",
        "provider": "yandex",
        "local_engine": "sherpa",
        "local_voice": "ru_dmitri",
        "local_threads": 2,
        "custom_http_url": "",
        "custom_http_model": "tts-1",
        "custom_http_voice": "default",
        "custom_http_api_key": "",
        "voice": "shitova.us",
        "speed": "1.0",
        "emotion": "neutral",
        "volume": 0.80,
        "max_length": 200,
        "reward_name": "TTS",
        "auth_token": yandex_tts.DEFAULT_AUTH_TOKEN,
        "random_pool": list(yandex_tts.DEFAULT_RANDOM_POOL),
        "blacklist": [],
        "vip_voices": {},
    },
    "appearance": {
        "theme": "glacial-harmony",
    },
    "ending": {
        "message": "thanks for watching",
        "next_stream": "",
        "twitch": "",
        "discord": "",
    },
    "transitions": {
        "enabled": True,
        "effect": "doom-melt",
        "duration_ms": 600,
    },
    "media": {
        "enabled": False,
        "player": "auto",
        "auto_pause": True,
        "show_lyrics": True,
        "ignore": ["firefox"],
        "youtube_domain": "youtube-nocookie.com",
    },
    "network": {
        "transport": "auto",
        "proxy_url": "",
        "force_ipv4": True,
        "playback_mode": "auto",
    },
}


def get_section_defaults(section: str) -> dict:
    """Return a deep copy of canonical defaults for a single config section."""
    return copy.deepcopy(DEFAULT_CONFIG.get(section, {}))


def get_with_defaults(config: dict, section: str) -> dict:
    """Return *section* merged on top of its canonical defaults."""
    merged = get_section_defaults(section)
    raw = config.get(section)
    if isinstance(raw, dict):
        merged.update(raw)
    return merged
