"""Synchronized lyrics (LRC) service for SYSTEM broadcast overlays.

Fetches synchronized lyrics from LRCLIB (open-source database) and falls back
to local .lrc files alongside media files. Results are cached in memory and on disk.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import socket
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any

import aiohttp

from services.file_service import atomic_write_text

log = logging.getLogger("bridge.services.lyrics")

LRCLIB_API_URL = "https://lrclib.net/api/get"
USER_AGENT = "SYSTEM-OBS-Templates/1.2.0 (https://github.com/vokiry/OBS-Templates)"

_LRC_TS_RE = re.compile(r"\[(\d{1,3}):(\d{2})(?:([.:])(\d+))?\]")
_LRC_OFFSET_RE = re.compile(r"^\[offset:\s*([+-]?\d+)\s*\]$", re.IGNORECASE)
_LRC_META_RE = re.compile(r"^\[[a-zA-Z]+:")
_LRC_INLINE_TS_RE = re.compile(r"<\d{1,3}:\d{2}(?:[.:]\d+)?>")
_MULTI_SPACE_RE = re.compile(r"\s+")
_MAX_LRCLIB_BYTES = 2 * 1024 * 1024
_NEGATIVE_CACHE_TTL_SEC = 3600.0


def parse_lrc(lrc_text: str) -> list[dict[str, int | str]]:
    """Parse standard or enhanced LRC text into sorted timeline cues.

    Supports [mm:ss.xx], [mm:ss:xx] (centiseconds), and [offset:±N] headers.
    """
    if not lrc_text:
        return []

    cues: list[dict[str, int | str]] = []
    offset_ms = 0

    for raw in lrc_text.splitlines():
        line = raw.strip()
        if not line:
            continue

        offset_match = _LRC_OFFSET_RE.match(line)
        if offset_match:
            try:
                offset_ms = int(offset_match.group(1))
            except ValueError:
                pass
            continue

        if _LRC_META_RE.match(line):
            continue

        timestamps = list(_LRC_TS_RE.finditer(line))
        if not timestamps:
            continue

        text = _LRC_TS_RE.sub("", line).strip()
        text = _LRC_INLINE_TS_RE.sub("", text)
        text = _MULTI_SPACE_RE.sub(" ", text).strip()

        for match in timestamps:
            mins = int(match.group(1))
            secs = int(match.group(2))
            sep = match.group(3)
            frac_str = match.group(4)
            frac_sec = 0.0
            if frac_str:
                if sep == ":":
                    # [mm:ss:xx] uses centiseconds (or milliseconds if 3 digits)
                    frac_sec = int(frac_str) / (1000.0 if len(frac_str) == 3 else 100.0)
                else:
                    frac_sec = float(f"0.{frac_str}")
            ms = max(0, int(round((mins * 60 + secs + frac_sec) * 1000)) + offset_ms)
            cues.append({"t": ms, "text": text})

    cues.sort(key=lambda x: int(x["t"]))
    return cues


class LyricsService:
    """Manages fetching, parsing, and caching synchronized lyrics."""

    MAX_MEMORY_CACHE = 256
    MAX_DISK_CACHE = 500

    def __init__(self, cache_dir: Path | None = None, network_service: Any = None) -> None:
        self.cache_dir = cache_dir or (Path(__file__).parent.parent / ".lyrics_cache")
        self.network_service = network_service
        self._memory_cache: OrderedDict[str, tuple[float, dict]] = OrderedDict()
        self._inflight: dict[str, asyncio.Task] = {}

    def _get_memory_cache(self, key: str) -> dict | None:
        entry = self._memory_cache.get(key)
        if entry is None:
            return None
        cached_at, data = entry
        if data.get("source") == "none" and (time.monotonic() - cached_at) > _NEGATIVE_CACHE_TTL_SEC:
            self._memory_cache.pop(key, None)
            return None
        self._memory_cache.move_to_end(key)
        return data

    def _put_memory_cache(self, key: str, data: dict) -> None:
        if key in self._memory_cache:
            self._memory_cache.move_to_end(key)
        elif len(self._memory_cache) >= self.MAX_MEMORY_CACHE:
            self._memory_cache.popitem(last=False)
        self._memory_cache[key] = (time.monotonic(), data)

    def _make_key(self, artist: str, title: str) -> str:
        clean = f"{artist.strip().lower()}:::{title.strip().lower()}"
        return hashlib.md5(clean.encode("utf-8")).hexdigest()

    def _read_disk_cache(self, key: str) -> dict | None:
        if not self.cache_dir.exists():
            return None
        target = self.cache_dir / f"{key}.json"
        if target.exists():
            try:
                data = json.loads(target.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    return None
                if data.get("source") == "none":
                    try:
                        age = time.time() - target.stat().st_mtime
                        if age > _NEGATIVE_CACHE_TTL_SEC:
                            return None
                    except OSError:
                        return None
                return data
            except Exception:
                pass
        return None

    def _write_disk_cache(self, key: str, data: dict) -> None:
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            target = self.cache_dir / f"{key}.json"
            atomic_write_text(target, json.dumps(data, ensure_ascii=False))
            cached_files = list(self.cache_dir.glob("*.json"))
            if len(cached_files) > self.MAX_DISK_CACHE:
                entries: list[tuple[float, Path]] = []
                for p in cached_files:
                    try:
                        entries.append((p.stat().st_mtime, p))
                    except OSError:
                        continue
                entries.sort(key=lambda item: item[0])
                for _, stale in entries[: max(0, len(entries) - self.MAX_DISK_CACHE)]:
                    stale.unlink(missing_ok=True)
        except Exception as e:
            log.debug("failed to write lyrics disk cache: %s", e)

    def get_local_lrc(self, file_path: str | Path | None) -> list[dict[str, int | str]] | None:
        """Attempt to read local .lrc file alongside an audio file."""
        if not file_path:
            return None
        try:
            p = Path(file_path)
            lrc_path = p.with_suffix(".lrc")
            if lrc_path.exists() and lrc_path.is_file():
                content = lrc_path.read_text(encoding="utf-8", errors="replace")
                parsed = parse_lrc(content)
                if parsed:
                    log.info("loaded local lyrics from %s (%d lines)", lrc_path.name, len(parsed))
                    return parsed
        except Exception as e:
            log.debug("error reading local lrc: %s", e)
        return None

    async def _fetch_lrclib(
        self,
        key: str,
        artist: str,
        title: str,
        album: str,
        duration_sec: int | None,
        track_display: str,
    ) -> dict:
        params: dict[str, str | int] = {"track_name": title, "artist_name": artist}
        if album:
            params["album_name"] = album
        if duration_sec and 1 <= duration_sec <= 3600:
            params["duration"] = int(duration_sec)

        result = {
            "track": track_display,
            "instrumental": False,
            "has_synced": False,
            "lines": [],
            "source": "none",
        }

        cacheable = False
        try:
            headers = {"User-Agent": USER_AGENT}
            timeout = aiohttp.ClientTimeout(total=4.5)
            session = None
            owns_session = False
            if self.network_service is not None and hasattr(self.network_service, "get_http_session"):
                try:
                    session = await self.network_service.get_http_session(force_ipv4=True)
                except Exception:
                    session = None
            if session is None:
                connector = aiohttp.TCPConnector(family=socket.AF_INET)
                session = aiohttp.ClientSession(connector=connector, timeout=timeout)
                owns_session = True
            try:
                async with session.get(LRCLIB_API_URL, params=params, headers=headers, timeout=timeout) as resp:
                    if resp.status == 200:
                        raw = await resp.content.read(_MAX_LRCLIB_BYTES + 1)
                        if len(raw) > _MAX_LRCLIB_BYTES:
                            log.debug("lrclib: response too large for %s", track_display)
                        else:
                            data = json.loads(raw)
                            if isinstance(data, dict):
                                instrumental = bool(data.get("instrumental", False))
                                synced = data.get("syncedLyrics") or ""
                                lines = parse_lrc(synced) if synced else []
                                result = {
                                    "track": track_display,
                                    "instrumental": instrumental,
                                    "has_synced": any(bool(c.get("text")) for c in lines),
                                    "lines": lines,
                                    "source": "lrclib",
                                }
                                cacheable = True
                    elif resp.status == 404:
                        log.debug("lrclib: no lyrics found for %s", track_display)
                        cacheable = True
                    else:
                        log.debug("lrclib: status %d for %s", resp.status, track_display)
            finally:
                if owns_session:
                    await session.close()
        except Exception as e:
            log.debug("lrclib fetch failed for %s: %s", track_display, e)

        if cacheable:
            self._put_memory_cache(key, result)
            await asyncio.to_thread(self._write_disk_cache, key, result)
        return result

    async def get_lyrics(
        self,
        artist: str,
        title: str,
        album: str = "",
        duration_sec: int | None = None,
        local_file: str | Path | None = None,
    ) -> dict:
        """Retrieve synchronized lyrics for a track."""
        track_display = f"{artist} — {title}" if artist and title else (title or "Unknown Track")

        # 1. Check local .lrc file first
        local_cues = await asyncio.to_thread(self.get_local_lrc, local_file)
        if local_cues:
            return {
                "track": track_display,
                "instrumental": False,
                "has_synced": any(bool(c.get("text")) for c in local_cues),
                "lines": local_cues,
                "source": "local",
            }

        # 2. Check memory and disk caches
        key = self._make_key(artist, title)
        cached = self._get_memory_cache(key)
        if cached is not None:
            return cached

        disk = await asyncio.to_thread(self._read_disk_cache, key)
        if disk is not None:
            self._put_memory_cache(key, disk)
            return disk

        # 3. Require non-empty artist and title for LRCLIB /api/get
        if not artist.strip() or not title.strip() or title.lower() in ("unknown", "unknown track", "stopped"):
            return {
                "track": track_display,
                "instrumental": False,
                "has_synced": False,
                "lines": [],
                "source": "none",
            }

        # 4. Single-flight LRCLIB fetch
        task = self._inflight.get(key)
        if task is None or task.done():
            task = asyncio.create_task(
                self._fetch_lrclib(key, artist, title, album, duration_sec, track_display)
            )
            self._inflight[key] = task
        try:
            return await asyncio.shield(task)
        finally:
            if self._inflight.get(key) is task and task.done():
                self._inflight.pop(key, None)
