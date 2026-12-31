"""Shared 7TV emote fetcher, Drisnya media resolver, and Twitch badge cache utilities.

Kept lightweight (no websockets/twitchAPI imports and lazy disk reads) so routes and
System Doctor never eagerly import chat adapters when twitch_chat is disabled.
"""

from __future__ import annotations

import html as html_mod
import json
import logging
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import aiohttp

from core.net_guard import is_safe_http_url, is_valid_public_https_url, resolve_public_addrs
from services.file_service import atomic_write_text

log = logging.getLogger("bridge.services.seven_tv")

DEFAULT_SEVEN_TV_MIRROR = "https://enhanced.jeetbot.cc"
DEFAULT_BADGES_CACHE_FILE = Path(__file__).parent.parent / ".twitch_badges_cache.json"
MAX_7TV_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_DRISNYA_RESPONSE_BYTES = 512 * 1024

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

_badges_cache: dict[Path, dict[str, str]] = {}


def get_cached_badges(cache_file: Path | None = None) -> dict[str, str]:
    """Lazily load and return a shallow copy of the cached Twitch badge map."""
    target = (cache_file or DEFAULT_BADGES_CACHE_FILE).resolve()
    cached = _badges_cache.get(target)
    if cached is None:
        loaded = dict(SEED_BADGES)
        if target.exists():
            try:
                raw = json.loads(target.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    loaded.update(
                        {str(k): str(v) for k, v in raw.items() if isinstance(v, str) and is_safe_http_url(v)}
                    )
            except Exception:
                pass
        _badges_cache[target] = loaded
        cached = loaded
    return dict(cached)


def update_cached_badges(new_badges: dict[str, str], cache_file: Path | None = None) -> dict[str, str]:
    """Merge *new_badges* into in-memory cache and persist atomically with 0600 permissions."""
    target = (cache_file or DEFAULT_BADGES_CACHE_FILE).resolve()
    cache = get_cached_badges(target)
    cache.update({str(k): str(v) for k, v in new_badges.items() if isinstance(v, str) and is_safe_http_url(v)})
    _badges_cache[target] = dict(cache)
    try:
        atomic_write_text(target, json.dumps(cache), mode=0o600)
    except Exception as exc:
        log.debug("could not persist Twitch badges cache: %s", exc)
    return dict(cache)


def get_7tv_cdn_base(source: str = "direct", mirror: str = DEFAULT_SEVEN_TV_MIRROR) -> str:
    clean_source = (source or "direct").strip().lower()
    raw_mirror = (mirror or DEFAULT_SEVEN_TV_MIRROR).strip().rstrip("/")
    clean_mirror = raw_mirror if is_valid_public_https_url(raw_mirror, allow_empty=False) else DEFAULT_SEVEN_TV_MIRROR
    if clean_source == "mirror":
        return f"{clean_mirror}/https://cdn.7tv.app/emote"
    return "https://cdn.7tv.app/emote"


async def _read_bounded(resp: aiohttp.ClientResponse, limit: int) -> bytes | None:
    chunks: list[bytes] = []
    total = 0
    async for chunk in resp.content.iter_chunked(65536):
        if not chunk:
            continue
        total += len(chunk)
        if total > limit:
            log.warning("response exceeded %d byte safety cap", limit)
            return None
        chunks.append(chunk)
    return b"".join(chunks)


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
    raw_mirror = (mirror or DEFAULT_SEVEN_TV_MIRROR).strip().rstrip("/")
    clean_mirror = raw_mirror if is_valid_public_https_url(raw_mirror, allow_empty=False) else ""
    if raw_mirror and not clean_mirror:
        log.warning("7TV mirror URL rejected by SSRF guard: %s", raw_mirror)

    path = api_path.lstrip("/")
    direct_url = f"https://7tv.io/{path}"
    direct_cdn = "https://cdn.7tv.app/emote"
    mirror_url = f"{clean_mirror}/{direct_url}" if clean_mirror else ""
    mirror_cdn = f"{clean_mirror}/{direct_cdn}" if clean_mirror else direct_cdn

    if clean_source == "mirror":
        targets = [(mirror_url, mirror_cdn, "mirror")] if mirror_url else []
    elif clean_source == "direct":
        targets = [(direct_url, direct_cdn, "direct")]
    else:  # auto
        targets = [(direct_url, direct_cdn, "direct")]
        if mirror_url:
            targets.append((mirror_url, mirror_cdn, "mirror"))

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
                if mode == "mirror":
                    parsed = urlparse(url)
                    if not parsed.hostname:
                        continue
                    await resolve_public_addrs(parsed.hostname, parsed.port or 443)
                use_proxy = proxy_for_direct if mode == "direct" else None
                async with session.get(
                    url, proxy=use_proxy, timeout=timeout, allow_redirects=False
                ) as resp:
                    if resp.status == 200:
                        body = await _read_bounded(resp, MAX_7TV_RESPONSE_BYTES)
                        if body is not None:
                            return body, cdn, mode
                    elif resp.status == 404 and mode == "direct":
                        # Channel simply has no 7TV account; don't waste a fallback call to mirror
                        return None, direct_cdn, mode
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
    if not str(room_id).isdigit():
        return {}, get_7tv_cdn_base(source, mirror)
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
    if not isinstance(data, dict):
        return {}, cdn
    emote_set = data.get("emote_set") or {}
    emote_list = emote_set.get("emotes") if isinstance(emote_set, dict) else []
    emotes: dict[str, str] = {}
    for emote in emote_list or []:
        if not isinstance(emote, dict):
            continue
        name = emote.get("name")
        eid = emote.get("id")
        if name and eid:
            emotes[str(name)] = f"{cdn}/{eid}/2x.webp"
    log.info("loaded %d 7TV channel emotes for room %s (source: %s)", len(emotes), room_id, mode)
    return emotes, cdn


async def resolve_drisnya_media(url: str, *, network_service: Any = None) -> str:
    """Resolve drisnya.online post links to their direct HTTPS CDN media URL."""
    raw = str(url or "").strip()
    if not is_safe_http_url(raw):
        return ""
    parsed = urlparse(raw)
    hostname = (parsed.hostname or "").lower()
    if hostname != "drisnya.online" and not hostname.endswith(".drisnya.online"):
        return raw
    match = re.match(r"^/post/([A-Za-z0-9_-]+)(?:/|$)", parsed.path or "")
    if not match:
        return raw
    slug = match.group(1)
    api_url = f"https://img.drisnya.online/api/posts/{slug}"
    timeout = aiohttp.ClientTimeout(total=4.0)
    session = await network_service.get_http_session() if network_service is not None else None
    owns_session = session is None
    if owns_session:
        session = aiohttp.ClientSession(timeout=timeout)
    try:
        async with session.get(
            api_url,
            headers={"Accept": "application/json"},
            timeout=timeout,
            allow_redirects=False,
        ) as resp:
            if resp.status == 200:
                body = await _read_bounded(resp, MAX_DRISNYA_RESPONSE_BYTES)
                if body:
                    payload = json.loads(body)
                    if isinstance(payload, dict):
                        cdn_base = str(payload.get("cdnBase") or "").rstrip("/")
                        media_list = payload.get("media") or []
                        if isinstance(media_list, list) and media_list and isinstance(media_list[0], dict):
                            media = media_list[0]
                            file_path = str(
                                media.get("filePath") or media.get("thumbnailPath") or ""
                            ).lstrip("/")
                            if cdn_base and file_path:
                                candidate = f"{cdn_base}/{file_path}"
                                if is_valid_public_https_url(candidate, allow_empty=False):
                                    return candidate
        async with session.get(
            f"https://img.drisnya.online/post/{slug}",
            headers={"Accept": "text/html"},
            timeout=timeout,
            allow_redirects=False,
        ) as resp:
            if resp.status == 200:
                body = await _read_bounded(resp, MAX_DRISNYA_RESPONSE_BYTES)
                if body:
                    page_html = body.decode("utf-8", errors="replace")
                    og_match = re.search(
                        r'<meta\s+property=["\x27]og:image["\x27]\s+content=["\x27]([^"\x27]+)["\x27]',
                        page_html,
                        re.IGNORECASE,
                    )
                    if og_match:
                        candidate = html_mod.unescape(og_match.group(1).strip())
                        if is_valid_public_https_url(candidate, allow_empty=False):
                            return candidate
    except Exception as exc:
        log.debug("could not resolve drisnya post %s: %s", slug, exc)
    finally:
        if owns_session:
            await session.close()
    return raw
