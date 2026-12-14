"""Shared 7TV emote fetcher, Drisnya media resolver, and Twitch badge cache utilities.

Kept lightweight (no websockets/twitchAPI imports and lazy disk reads) so routes and
System Doctor never eagerly import chat adapters when twitch_chat is disabled.
"""

from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path
from typing import Any

import aiohttp

log = logging.getLogger("bridge.services.seven_tv")

DEFAULT_SEVEN_TV_MIRROR = "https://enhanced.jeetbot.cc"
DEFAULT_BADGES_CACHE_FILE = Path(__file__).parent.parent / ".twitch_badges_cache.json"

SEED_BADGES: dict[str, str] = {
    "broadcaster/1": "https://static-cdn.jtvnw.net/badges/v1/5527c58c-fb7d-422d-b71b-f309dcb85cc1/2",
    "moderator/1": "https://static-cdn.jtvnw.net/badges/v1/3267646d-33f0-4b17-b3df-f923a41db1d0/2",
    "vip/1": "https://static-cdn.jtvnw.net/badges/v1/b817aba4-fad8-49e2-b88a-7cc744dfa6ec/2",
    "subscriber/0": "https://static-cdn.jtvnw.net/badges/v1/5d9f2208-5dd8-11e7-8513-2ff4b9e6b4f5/2",
    "subscriber/1": "https://static-cdn.jtvnw.net/badges/v1/5d9f2208-5dd8-11e7-8513-2ff4b9e6b4f5/2",
    "partner/1": "https://static-cdn.jtvnw.net/badges/v1/d12a2e27-16f6-41d0-ab77-b780518f00a3/2",
    "turbo/1": "https://static-cdn.jtvnw.net/badges/v1/bd444ec6-8794-4c9f-8640-f759d9869422/2",
    "premium/1": "https://static-cdn.jtvnw.net/badges/v1/bbbe0db0-a598-423e-86d0-f9fb98ca1933/2",
    "sub-gifter/1": "https://static-cdn.jtvnw.net/badges/v1/f1d2543e-a1cf-41c1-be5a-2cb79f1c7d7e/2",
    "sub-gift-leader/1": "https://static-cdn.jtvnw.net/badges/v1/f1d2543e-a1cf-41c1-be5a-2cb79f1c7d7e/2",
    "bits/1": "https://static-cdn.jtvnw.net/badges/v1/73b5c3fb-245e-4f5c-add5-bdae25160bdf/2",
    "bits-leader/1": "https://static-cdn.jtvnw.net/badges/v1/73b5c3fb-245e-4f5c-add5-bdae25160bdf/2",
    "artist-badge/1": "https://static-cdn.jtvnw.net/badges/v1/4300a897-d3c8-43e6-ac07-55e2d1eb97d1/2",
}

_badges_cache: dict[str, str] | None = None


def get_cached_badges(cache_file: Path | None = None) -> dict[str, str]:
    """Lazily load and return the cached Twitch badge map."""
    global _badges_cache
    if _badges_cache is None:
        loaded = dict(SEED_BADGES)
        target = cache_file or DEFAULT_BADGES_CACHE_FILE
        if target.exists():
            try:
                raw = json.loads(target.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    loaded.update(raw)
            except Exception:
                pass
        _badges_cache = loaded
    return _badges_cache


def update_cached_badges(new_badges: dict[str, str], cache_file: Path | None = None) -> dict[str, str]:
    """Merge *new_badges* into in-memory cache and persist to disk with 0600 permissions."""
    cache = get_cached_badges(cache_file)
    cache.update(new_badges)
    target = cache_file or DEFAULT_BADGES_CACHE_FILE
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0)
        fd = os.open(str(target), flags, 0o600)
        try:
            os.write(fd, json.dumps(cache).encode("utf-8"))
        finally:
            os.close(fd)
    except Exception as exc:
        log.debug("could not persist Twitch badges cache: %s", exc)
    return cache


def get_7tv_cdn_base(source: str = "direct", mirror: str = DEFAULT_SEVEN_TV_MIRROR) -> str:
    clean_source = (source or "direct").strip().lower()
    clean_mirror = (mirror or DEFAULT_SEVEN_TV_MIRROR).strip().rstrip("/")
    if clean_source == "mirror":
        return f"{clean_mirror}/https://cdn.7tv.app/emote"
    return "https://cdn.7tv.app/emote"


async def fetch_7tv_raw(
    api_path: str,
    *,
    source: str = "direct",
    mirror: str = DEFAULT_SEVEN_TV_MIRROR,
    network_service: Any = None,
    timeout_sec: float = 3.5,
) -> tuple[bytes | None, str, str]:
    """Fetch a 7TV v3 JSON endpoint using configured source/mirror and NetworkService transport."""
    clean_source = (source or "direct").strip().lower()
    clean_mirror = (mirror or DEFAULT_SEVEN_TV_MIRROR).strip().rstrip("/")
    path = api_path.lstrip("/")
    direct_url = f"https://7tv.io/{path}"
    mirror_url = f"{clean_mirror}/{direct_url}"
    direct_cdn = "https://cdn.7tv.app/emote"
    mirror_cdn = f"{clean_mirror}/{direct_cdn}"

    if clean_source == "mirror":
        targets = [(mirror_url, mirror_cdn, "mirror")]
    elif clean_source == "direct":
        targets = [(direct_url, direct_cdn, "direct")]
    else:  # auto
        targets = [
            (direct_url, direct_cdn, "direct"),
            (mirror_url, mirror_cdn, "mirror"),
        ]

    proxy_for_direct = None
    if network_service is not None and any(m == "direct" for _, _, m in targets):
        try:
            proxy_for_direct = await network_service.get_aiohttp_proxy_url()
        except Exception:
            proxy_for_direct = None

    timeout = aiohttp.ClientTimeout(total=timeout_sec)
    session = await network_service.get_http_session() if network_service is not None else None
    owns_session = session is None
    if owns_session:
        session = aiohttp.ClientSession(timeout=timeout)
    try:
        for url, cdn, mode in targets:
            try:
                use_proxy = proxy_for_direct if mode == "direct" else None
                async with session.get(url, proxy=use_proxy, timeout=timeout) as resp:
                    if resp.status == 200:
                        return await resp.read(), cdn, mode
            except Exception as exc:
                log.debug("7TV fetch failed from %s: %s", url, exc)
    finally:
        if owns_session:
            await session.close()
    return None, direct_cdn, clean_source


async def fetch_7tv_channel_emotes(
    room_id: str,
    *,
    source: str = "direct",
    mirror: str = DEFAULT_SEVEN_TV_MIRROR,
    network_service: Any = None,
) -> tuple[dict[str, str], str]:
    """Fetch and parse channel 7TV emotes into {name: url} mapping."""
    raw, cdn, mode = await fetch_7tv_raw(
        f"v3/users/twitch/{room_id}",
        source=source,
        mirror=mirror,
        network_service=network_service,
        timeout_sec=4.0,
    )
    if not raw:
        return {}, cdn
    try:
        data = json.loads(raw)
    except Exception:
        return {}, cdn
    emotes: dict[str, str] = {}
    for emote in data.get("emote_set", {}).get("emotes", []):
        name = emote.get("name")
        eid = emote.get("id")
        if name and eid:
            emotes[name] = f"{cdn}/{eid}/2x.webp"
    log.info("loaded %d 7TV channel emotes for room %s (source: %s)", len(emotes), room_id, mode)
    return emotes, cdn


async def resolve_drisnya_media(url: str, *, network_service: Any = None) -> str:
    """Resolve drisnya.online post links to their direct CDN media URL."""
    match = re.search(r"drisnya\.online/post/([A-Za-z0-9_-]+)", url)
    if not match:
        return url
    slug = match.group(1)
    api_url = f"https://img.drisnya.online/api/posts/{slug}"
    timeout = aiohttp.ClientTimeout(total=4.0)
    session = await network_service.get_http_session() if network_service is not None else None
    owns_session = session is None
    if owns_session:
        session = aiohttp.ClientSession(timeout=timeout)
    try:
        async with session.get(api_url, headers={"Accept": "application/json"}, timeout=timeout) as resp:
            if resp.status == 200:
                payload = await resp.json()
                cdn_base = (payload.get("cdnBase") or "").rstrip("/")
                media_list = payload.get("media") or []
                if media_list and isinstance(media_list, list):
                    media = media_list[0]
                    file_path = (media.get("filePath") or media.get("thumbnailPath") or "").lstrip("/")
                    if cdn_base and file_path:
                        return f"{cdn_base}/{file_path}"
        async with session.get(
            f"https://img.drisnya.online/post/{slug}",
            headers={"Accept": "text/html"},
            timeout=timeout,
        ) as resp:
            if resp.status == 200:
                html = await resp.text()
                og_match = re.search(
                    r'<meta\s+property=["\x27]og:image["\x27]\s+content=["\x27]([^"\x27]+)["\x27]',
                    html,
                )
                if og_match:
                    return og_match.group(1)
    except Exception as exc:
        log.debug("could not resolve drisnya post %s: %s", slug, exc)
    finally:
        if owns_session:
            await session.close()
    return url
