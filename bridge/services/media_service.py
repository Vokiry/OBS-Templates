"""Cross-platform media player tracking service (Linux MPRIS + Windows SMTC).

Tracks currently playing track, playback status, position timeline, album art,
and coordinates with LyricsService for real-time synchronized LRC lyrics.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import shutil
import sys
import tempfile
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse
from urllib.request import url2pathname

from core.net_guard import is_safe_http_url, resolve_public_addrs
from services.lyrics_service import LyricsService

log = logging.getLogger("bridge.services.media")

_SPOTIFY_IMG_RE = re.compile(r"^[0-9a-fA-F]{16,64}$")
ALLOWED_COVER_MIMES: frozenset[str] = frozenset({"image/jpeg", "image/png", "image/webp", "image/gif"})
_MAX_COVER_BYTES = 5 * 1024 * 1024


def _sniff_raster_image_mime(data: bytes) -> str | None:
    """Validate raster image magic bytes (explicitly rejects SVG/HTML/XML)."""
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"GIF87a") or data.startswith(b"GIF89a"):
        return "image/gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def parse_mpris_line(line: str) -> dict | None:
    """Parse a tab-separated line from playerctl metadata --format."""
    clean = line.strip("\r\n")
    if not clean:
        return {
            "available": False,
            "player": "",
            "status": "Stopped",
            "title": "",
            "artist": "",
            "album": "",
            "position_ms": 0,
            "duration_ms": None,
            "has_cover": False,
            "art_url": "",
            "local_file": None,
        }

    sep = "\x1f" if "\x1f" in clean else "\t"
    parts = clean.split(sep)
    # Expected fields:
    # 0: playerName
    # 1: status
    # 2: xesam:title
    # 3: xesam:artist
    # 4: xesam:album
    # 5: mpris:length
    # 6: position
    # 7: mpris:artUrl
    # 8: xesam:url
    player = parts[0] if len(parts) > 0 else ""
    status = parts[1] if len(parts) > 1 else "Stopped"
    title = parts[2] if len(parts) > 2 else ""
    artist = parts[3] if len(parts) > 3 else ""
    album = parts[4] if len(parts) > 4 else ""
    raw_len = parts[5] if len(parts) > 5 else ""
    raw_pos = parts[6] if len(parts) > 6 else ""
    art_url = parts[7] if len(parts) > 7 else ""
    xesam_url = parts[8] if len(parts) > 8 else ""

    # Parse duration in microseconds -> milliseconds
    duration_ms: int | None = None
    try:
        if raw_len:
            micro_len = int(raw_len)
            ms = micro_len // 1000
            # If greater than 24 hours, likely a live stream without length
            if 0 < ms < 86_400_000:
                duration_ms = ms
    except (ValueError, TypeError):
        pass

    # Parse position in microseconds -> milliseconds
    position_ms = 0
    try:
        if raw_pos:
            position_ms = max(0, int(raw_pos) // 1000)
    except (ValueError, TypeError):
        pass

    # Local file path resolution from xesam:url
    local_file: str | None = None
    if xesam_url.startswith("file://"):
        try:
            local_file = url2pathname(unquote(urlparse(xesam_url).path))
        except Exception:
            pass

    # Title fallback: if title is empty but we have local file, extract filename
    if not title and local_file:
        title = Path(local_file).stem
    elif not title:
        title = "Unknown Track" if status == "Playing" else ""

    has_cover = bool(art_url)

    return {
        "available": bool(player and status in ("Playing", "Paused")),
        "player": player,
        "status": status if status in ("Playing", "Paused") else "Stopped",
        "title": title,
        "artist": artist,
        "album": album,
        "position_ms": position_ms,
        "duration_ms": duration_ms,
        "has_cover": has_cover,
        "art_url": art_url,
        "local_file": local_file,
    }


class BaseMediaTracker(ABC):
    """Abstract interface for OS-specific media trackers."""

    def __init__(self, on_update_callback) -> None:
        self.on_update = on_update_callback
        self.is_running = False

    @abstractmethod
    async def start(self) -> None:
        pass

    @abstractmethod
    async def stop(self) -> None:
        pass

    @abstractmethod
    async def get_cover_bytes(self) -> tuple[bytes | None, str]:
        """Return (image_bytes, mime_type) for the current cover."""
        pass

    @abstractmethod
    async def play(self) -> bool:
        pass

    @abstractmethod
    async def pause(self) -> bool:
        pass

    @abstractmethod
    async def toggle(self) -> bool:
        pass

    @abstractmethod
    async def next_track(self) -> bool:
        pass

    @abstractmethod
    async def previous_track(self) -> bool:
        pass


class LinuxMprisTracker(BaseMediaTracker):
    """Linux MPRIS tracker using playerctl CLI in streaming follow mode."""

    def __init__(
        self,
        on_update_callback,
        player: str = "auto",
        ignore_players: list[str] | None = None,
        network_service: Any = None,
    ) -> None:
        super().__init__(on_update_callback)
        self.player_target = player or "auto"
        self.ignore_players = ["firefox"] if ignore_players is None else list(ignore_players)
        self.network_service = network_service
        self._proc: asyncio.subprocess.Process | None = None
        self._worker_task: asyncio.Task | None = None
        self._current_art_url: str = ""
        self._cached_cover_bytes: bytes | None = None
        self._cached_cover_mime: str = "image/jpeg"
        self._last_active_player: str = ""

    async def start(self) -> None:
        if not shutil.which("playerctl"):
            log.warning("playerctl binary not found on Linux — MPRIS player tracking unavailable")
            return
        self.is_running = True
        self._worker_task = asyncio.create_task(self._supervisor_loop())

    async def stop(self) -> None:
        self.is_running = False
        if self._proc:
            proc = self._proc
            self._proc = None
            try:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=2.0)
                except TimeoutError:
                    proc.kill()
                    await asyncio.wait_for(proc.wait(), timeout=1.0)
            except Exception:
                pass
        if self._worker_task:
            self._worker_task.cancel()
            try:
                await self._worker_task
            except asyncio.CancelledError:
                pass
            self._worker_task = None

    async def _supervisor_loop(self) -> None:
        while self.is_running:
            try:
                await self._run_playerctl_follow()
            except asyncio.CancelledError:
                break
            except Exception as e:
                log.warning("playerctl follow error: %s, restarting in 3s...", e)
            if self.is_running:
                await asyncio.sleep(3.0)

    @staticmethod
    def _load_local_cover_sync(
        new_art: str,
        local_file: str | None,
        allowed_image_exts: dict[str, str],
    ) -> tuple[str, bytes | None, str]:
        resolved_art = new_art
        if not resolved_art and local_file:
            try:
                audio_p = Path(local_file)
                for candidate_name in ("cover.jpg", "cover.png", "folder.jpg", "front.jpg", "album.jpg"):
                    c_path = audio_p.parent / candidate_name
                    if c_path.exists() and c_path.is_file():
                        resolved_art = c_path.as_uri()
                        break
            except Exception:
                pass

        if not resolved_art.startswith("file://"):
            return resolved_art, None, "image/jpeg"

        try:
            local_p = Path(url2pathname(unquote(urlparse(resolved_art).path))).resolve()
            ext = local_p.suffix.lower()
            if ext not in allowed_image_exts or not local_p.exists() or not local_p.is_file():
                return resolved_art, None, "image/jpeg"

            allowed_roots = [
                (Path.home() / ".cache").resolve(),
                Path(tempfile.gettempdir()).resolve(),
            ]
            if local_file:
                try:
                    allowed_roots.append(Path(local_file).resolve().parent)
                except Exception:
                    pass
            if not any(local_p.is_relative_to(root) for root in allowed_roots):
                log.debug("blocked local cover art outside allowed directories: %s", local_p)
                return resolved_art, None, "image/jpeg"

            if local_p.stat().st_size <= _MAX_COVER_BYTES:
                data = local_p.read_bytes()
                sniffed = _sniff_raster_image_mime(data)
                if sniffed is not None:
                    return resolved_art, data, sniffed
        except Exception as e:
            log.debug("error reading local cover art: %s", e)
        return resolved_art, None, "image/jpeg"

    async def _run_playerctl_follow(self) -> None:
        fmt = (
            "{{playerName}}\x1f{{status}}\x1f{{xesam:title}}\x1f{{xesam:artist}}\x1f"
            "{{xesam:album}}\x1f{{mpris:length}}\x1f{{position}}\x1f{{mpris:artUrl}}\x1f{{xesam:url}}"
        )

        cmd = ["playerctl"]
        if self.player_target and self.player_target != "auto":
            cmd.extend(["-p", self.player_target])
        else:
            cmd.extend(["-p", "%any"])

        clean_ignores = [str(ign).strip() for ign in self.ignore_players if str(ign).strip()]
        if clean_ignores:
            cmd.extend(["-i", ",".join(clean_ignores)])

        cmd.extend(["-F", "metadata", "--format", fmt])

        log.info("starting MPRIS tracker: %s", " ".join(cmd))
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            limit=1024 * 1024,  # prevent 64KB StreamReader crashes on data:image artUrl
        )
        self._proc = proc

        allowed_image_exts = {
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".png": "image/png",
            ".webp": "image/webp",
            ".gif": "image/gif",
        }
        last_cover_lookup_key: tuple[str, str | None] | None = None

        try:
            assert proc.stdout is not None
            while self.is_running:
                try:
                    line_bytes = await proc.stdout.readline()
                except ValueError:
                    log.debug("skipping oversized playerctl metadata line")
                    continue
                if not line_bytes:
                    break  # EOF / process terminated
                line = line_bytes.decode("utf-8", errors="replace")
                parsed = parse_mpris_line(line)
                if parsed:
                    if parsed.get("status") == "Stopped":
                        self._last_active_player = ""
                    else:
                        self._last_active_player = parsed.get("player") or self._last_active_player

                    raw_art = parsed.get("art_url") or ""
                    local_file = parsed.get("local_file")
                    if raw_art.startswith("spotify:image:"):
                        img_id = raw_art.split(":")[-1]
                        if _SPOTIFY_IMG_RE.match(img_id):
                            raw_art = f"https://i.scdn.co/image/{img_id}"
                        else:
                            raw_art = ""
                        parsed["art_url"] = raw_art

                    lookup_key = (raw_art, local_file)
                    if lookup_key != last_cover_lookup_key:
                        last_cover_lookup_key = lookup_key
                        resolved_art, local_bytes, local_mime = await asyncio.to_thread(
                            self._load_local_cover_sync, raw_art, local_file, allowed_image_exts
                        )
                        self._current_art_url = resolved_art
                        self._cached_cover_bytes = local_bytes
                        self._cached_cover_mime = local_mime
                        parsed["art_url"] = resolved_art
                    else:
                        parsed["art_url"] = self._current_art_url

                    parsed["has_cover"] = bool(
                        self._cached_cover_bytes
                        or (
                            self._current_art_url.startswith(("http://", "https://"))
                            and is_safe_http_url(self._current_art_url)
                        )
                    )
                    await self.on_update(parsed)
        finally:
            if proc.returncode is None:
                try:
                    proc.terminate()
                except ProcessLookupError:
                    pass
                try:
                    await asyncio.wait_for(proc.wait(), timeout=2.0)
                except (TimeoutError, Exception):
                    try:
                        proc.kill()
                        await proc.wait()
                    except Exception:
                        pass
            if self._proc is proc:
                self._proc = None

    async def get_cover_bytes(self) -> tuple[bytes | None, str]:
        if self._cached_cover_bytes:
            return self._cached_cover_bytes, self._cached_cover_mime
        target_url = self._current_art_url
        if not target_url or not is_safe_http_url(target_url):
            return None, "image/jpeg"
        try:
            from urllib.parse import urljoin

            import aiohttp

            timeout = aiohttp.ClientTimeout(total=4.0)
            session = (
                await self.network_service.get_http_session()
                if self.network_service is not None
                else None
            )
            owns_session = session is None
            if owns_session:
                session = aiohttp.ClientSession(timeout=timeout)
            try:
                cur_url = target_url
                for _hop in range(4):
                    parsed = urlparse(cur_url)
                    if not parsed.hostname or not is_safe_http_url(cur_url):
                        return None, "image/jpeg"
                    eff_port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
                    await resolve_public_addrs(parsed.hostname, eff_port)
                    async with session.get(cur_url, timeout=timeout, allow_redirects=False) as r:
                        if r.status in (301, 302, 303, 307, 308):
                            loc = r.headers.get("Location", "")
                            if not loc:
                                return None, "image/jpeg"
                            cur_url = urljoin(cur_url, loc)
                            continue
                        if r.status != 200:
                            return None, "image/jpeg"
                        ct = r.headers.get("Content-Type", "").split(";")[0].strip().lower()
                        if ct and ct not in ALLOWED_COVER_MIMES:
                            log.debug("blocked non-raster cover art Content-Type: %s", ct)
                            return None, "image/jpeg"
                        data = await r.content.read(_MAX_COVER_BYTES + 1)
                        if len(data) > _MAX_COVER_BYTES:
                            log.warning("remote cover art exceeds 5MB limit")
                            return None, "image/jpeg"
                        sniffed = _sniff_raster_image_mime(data)
                        if sniffed is None:
                            log.debug("blocked cover art with invalid image magic bytes")
                            return None, "image/jpeg"
                        # Avoid stale overwrite if track changed while awaiting HTTP fetch
                        if self._current_art_url == target_url:
                            self._cached_cover_bytes = data
                            self._cached_cover_mime = sniffed
                        return data, sniffed
            finally:
                if owns_session:
                    await session.close()
        except Exception as e:
            log.debug("error downloading remote cover art: %s", e)
        return None, "image/jpeg"

    async def _run_cmd(self, action: str) -> bool:
        cmd = ["playerctl"]
        if self.player_target and self.player_target != "auto":
            cmd.extend(["-p", self.player_target])
        else:
            if self._last_active_player and self._last_active_player not in self.ignore_players:
                cmd.extend(["-p", self._last_active_player])
            else:
                cmd.extend(["-p", "%any"])

        clean_ignores = [str(ign).strip() for ign in self.ignore_players if str(ign).strip()]
        if clean_ignores:
            cmd.extend(["-i", ",".join(clean_ignores)])

        cmd.append(action)
        try:
            p = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
            try:
                await asyncio.wait_for(p.wait(), timeout=2.5)
            except TimeoutError:
                p.kill()
                await p.wait()
                return False
            return p.returncode == 0
        except Exception:
            return False

    async def play(self) -> bool:
        return await self._run_cmd("play")

    async def pause(self) -> bool:
        return await self._run_cmd("pause")

    async def toggle(self) -> bool:
        return await self._run_cmd("play-pause")

    async def next_track(self) -> bool:
        return await self._run_cmd("next")

    async def previous_track(self) -> bool:
        return await self._run_cmd("previous")


class WindowsSmtcTracker(BaseMediaTracker):
    """Windows SMTC (System Media Transport Controls) tracker via WinRT."""

    def __init__(
        self,
        on_update_callback,
        player: str = "auto",
        ignore_players: list[str] | None = None,
    ) -> None:
        super().__init__(on_update_callback)
        self.player_target = (player or "auto").strip().lower()
        self.ignore_players = [
            str(x).strip().lower()
            for x in (["firefox"] if ignore_players is None else ignore_players)
            if str(x).strip()
        ]
        self._worker_task: asyncio.Task | None = None
        self._cached_cover_bytes: bytes | None = None
        self._cached_cover_mime: str = "image/jpeg"
        self._current_session = None

    async def start(self) -> None:
        try:
            import winrt.windows.media.control  # noqa: F401
            import winrt.windows.storage.streams  # noqa: F401
        except ImportError:
            log.warning("winrt modules not installed — Windows SMTC player tracking unavailable")
            return
        self.is_running = True
        self._worker_task = asyncio.create_task(self._poll_loop())

    async def stop(self) -> None:
        self.is_running = False
        if self._worker_task:
            self._worker_task.cancel()
            try:
                await self._worker_task
            except asyncio.CancelledError:
                pass
            self._worker_task = None
        self._current_session = None

    async def _poll_loop(self) -> None:
        from winrt.windows.media.control import (
            GlobalSystemMediaTransportControlsSessionManager as SessionManager,
        )
        from winrt.windows.media.control import (
            GlobalSystemMediaTransportControlsSessionPlaybackStatus as PlaybackStatus,
        )
        from winrt.windows.storage.streams import Buffer, InputStreamOptions

        try:
            manager = await SessionManager.request_async()
        except Exception as e:
            log.warning("could not initialize WinRT SessionManager: %s", e)
            return

        last_title: tuple[str, str] | str = ""
        last_status_name: object = ""

        def _matches_filters(sess) -> bool:
            raw_id = str(getattr(sess, "source_app_user_model_id", "") or "").lower()
            short = raw_id.split("!")[0].split(".")[-1]
            if self.player_target and self.player_target != "auto":
                if self.player_target not in raw_id and self.player_target != short:
                    return False
            for ign in self.ignore_players:
                if ign and (ign in raw_id or ign == short):
                    return False
            return True

        while self.is_running:
            try:
                session = manager.get_current_session()
                if session is not None and not _matches_filters(session):
                    session = None
                self._current_session = session

                if not session:
                    if last_status_name != "Stopped":
                        last_status_name = "Stopped"
                        last_title = ""
                        self._cached_cover_bytes = None
                        await self.on_update({
                            "available": False,
                            "player": "windows_media",
                            "status": "Stopped",
                            "title": "",
                            "artist": "",
                            "album": "",
                            "position_ms": 0,
                            "duration_ms": None,
                            "has_cover": False,
                            "art_url": "",
                            "local_file": None,
                        })
                    await asyncio.sleep(1.5)
                    continue

                playback_info = session.get_playback_info()
                status_enum = playback_info.playback_status if playback_info else None
                status = "Stopped"
                if status_enum == PlaybackStatus.PLAYING:
                    status = "Playing"
                elif status_enum == PlaybackStatus.PAUSED:
                    status = "Paused"

                props = await session.try_get_media_properties_async()
                title = props.title if (props and props.title) else ""
                artist = props.artist if (props and props.artist) else ""
                album = props.album_title if (props and props.album_title) else ""

                timeline = session.get_timeline_properties()
                pos_ms = 0
                dur_ms = None
                if timeline:
                    try:
                        pos_ms = int(timeline.position.total_seconds() * 1000)
                        end_sec = timeline.end_time.total_seconds()
                        if 0 < end_sec < 86400:
                            dur_ms = int(end_sec * 1000)
                        if status == "Playing" and timeline.last_updated_time:
                            delta = time.time() - timeline.last_updated_time.timestamp()
                            # Guard against unset WinRT FILETIME epoch-1601 timestamps
                            if 0 < delta < 86400:
                                pos_ms += int(delta * 1000)
                        if dur_ms is not None:
                            pos_ms = min(pos_ms, dur_ms)
                    except Exception:
                        pass

                # Handle cover art update on track (title or artist) change
                track_key = (title, artist)
                if track_key != last_title and props and props.thumbnail:
                    last_title = track_key
                    readable_stream = None
                    try:
                        readable_stream = await props.thumbnail.open_read_async()
                        if 0 < readable_stream.size <= _MAX_COVER_BYTES:
                            target_size = int(readable_stream.size)
                            chunks: list[bytes] = []
                            received = 0
                            while received < target_size:
                                remaining = target_size - received
                                buf = Buffer(min(remaining, 262144))
                                await readable_stream.read_async(
                                    buf, buf.capacity, InputStreamOptions.READ_AHEAD
                                )
                                part = bytes(buf)
                                if not part:
                                    break
                                chunks.append(part)
                                received += len(part)
                            raw_img = b"".join(chunks)
                            sniffed = _sniff_raster_image_mime(raw_img)
                            if sniffed is not None:
                                self._cached_cover_bytes = raw_img
                                self._cached_cover_mime = sniffed
                            else:
                                self._cached_cover_bytes = None
                        else:
                            self._cached_cover_bytes = None
                    except Exception as e:
                        log.debug("error reading Windows SMTC thumbnail: %s", e)
                        self._cached_cover_bytes = None
                    finally:
                        if readable_stream is not None and hasattr(readable_stream, "close"):
                            try:
                                readable_stream.close()
                            except Exception:
                                pass
                elif track_key != last_title:
                    last_title = track_key
                    self._cached_cover_bytes = None

                player_id = session.source_app_user_model_id or "windows_media"
                player_name = player_id.split("!")[0].split(".")[-1].lower() or "windows_media"
                state_sig = (player_name, status, title, artist, album, self._cached_cover_bytes is not None)
                now_mono = time.monotonic()
                if state_sig != last_status_name or (status == "Playing" and now_mono - getattr(self, "_last_emit_ts", 0.0) >= 10.0):
                    last_status_name = state_sig
                    self._last_emit_ts = now_mono
                    await self.on_update({
                        "available": status in ("Playing", "Paused"),
                        "player": player_name,
                        "status": status,
                        "title": title or "Unknown Track",
                        "artist": artist,
                        "album": album,
                        "position_ms": max(0, pos_ms),
                        "duration_ms": dur_ms,
                        "has_cover": self._cached_cover_bytes is not None,
                        "art_url": "/api/media/cover" if self._cached_cover_bytes else "",
                        "local_file": None,
                    })
            except Exception as e:
                log.debug("Windows SMTC loop error: %s", e)

            await asyncio.sleep(0.9)

    async def get_cover_bytes(self) -> tuple[bytes | None, str]:
        return self._cached_cover_bytes, self._cached_cover_mime

    async def play(self) -> bool:
        if self._current_session:
            try:
                return bool(await self._current_session.try_play_async())
            except Exception:
                pass
        return False

    async def pause(self) -> bool:
        if self._current_session:
            try:
                return bool(await self._current_session.try_pause_async())
            except Exception:
                pass
        return False

    async def toggle(self) -> bool:
        if self._current_session:
            try:
                return bool(await self._current_session.try_toggle_play_pause_async())
            except Exception:
                pass
        return False

    async def next_track(self) -> bool:
        if self._current_session:
            try:
                return bool(await self._current_session.try_skip_next_async())
            except Exception:
                pass
        return False

    async def previous_track(self) -> bool:
        if self._current_session:
            try:
                return bool(await self._current_session.try_skip_previous_async())
            except Exception:
                pass
        return False


class DummyMediaTracker(BaseMediaTracker):
    """In-memory dummy media tracker for unit tests and headless environments."""

    def __init__(self, on_update_callback) -> None:
        super().__init__(on_update_callback)
        self.state = {
            "available": True,
            "player": "mock_player",
            "status": "Playing",
            "title": "Mock Title",
            "artist": "Mock Artist",
            "album": "Mock Album",
            "position_ms": 15000,
            "duration_ms": 180000,
            "has_cover": False,
            "art_url": "",
            "local_file": None,
        }

    async def start(self) -> None:
        self.is_running = True
        await self.on_update(self.state)

    async def stop(self) -> None:
        self.is_running = False

    async def get_cover_bytes(self) -> tuple[bytes | None, str]:
        return None, "image/jpeg"

    async def play(self) -> bool:
        self.state["status"] = "Playing"
        await self.on_update(self.state)
        return True

    async def pause(self) -> bool:
        self.state["status"] = "Paused"
        await self.on_update(self.state)
        return True

    async def toggle(self) -> bool:
        self.state["status"] = "Paused" if self.state["status"] == "Playing" else "Playing"
        await self.on_update(self.state)
        return True

    async def next_track(self) -> bool:
        return True

    async def previous_track(self) -> bool:
        return True


class MediaService:
    """Unified media playback tracking and lyrics coordination service."""

    def __init__(
        self,
        broadcaster,
        config: dict,
        lyrics_service: LyricsService | None = None,
        tracker: BaseMediaTracker | None = None,
        network_service: Any = None,
    ) -> None:
        self.broadcaster = broadcaster
        self.config = config.get("media", {})
        self.enabled = bool(self.config.get("enabled", False))
        self._lyrics_service: LyricsService | None = lyrics_service
        self.network_service = network_service
        self._reconfig_lock = asyncio.Lock()

        # Last known states
        self.last_track_state: dict = {
            "type": "now_playing",
            "available": False,
            "player": "",
            "status": "Stopped",
            "title": "",
            "artist": "",
            "album": "",
            "position_ms": 0,
            "duration_ms": None,
            "has_cover": False,
            "cover_url": "",
            "track_id": "",
            "source": "local",
        }
        self.last_lyrics_state: dict = {
            "type": "lyrics_update",
            "track": "",
            "instrumental": False,
            "has_synced": False,
            "lines": [],
            "source": "none",
        }

        # Initialize OS-specific tracker lazily on start() when disabled
        self._custom_tracker = tracker
        self.tracker: BaseMediaTracker | None = tracker or (self._create_tracker() if self.enabled else None)

        self._active_track_hash = ""
        self._lyrics_fetch_task: asyncio.Task | None = None

    @property
    def lyrics_service(self) -> LyricsService:
        if self._lyrics_service is None:
            self._lyrics_service = LyricsService(network_service=self.network_service)
        return self._lyrics_service

    @lyrics_service.setter
    def lyrics_service(self, value: LyricsService | None) -> None:
        self._lyrics_service = value

    def _create_tracker(self) -> BaseMediaTracker:
        player_opt = str(self.config.get("player", "auto"))
        raw_ignore = self.config.get("ignore")
        ignore_opt = ["firefox"] if raw_ignore is None else list(raw_ignore)
        if sys.platform == "win32":
            return WindowsSmtcTracker(
                self._handle_tracker_update,
                player=player_opt,
                ignore_players=ignore_opt,
            )
        return LinuxMprisTracker(
            self._handle_tracker_update,
            player=player_opt,
            ignore_players=ignore_opt,
            network_service=self.network_service,
        )

    async def start(self) -> None:
        if not self.enabled:
            log.info("media player tracking is disabled in config")
            return
        if self.tracker is None:
            self.tracker = self._custom_tracker or self._create_tracker()
        if self.tracker.is_running:
            return
        log.info("starting media service on platform: %s", sys.platform)
        await self.tracker.start()

    async def stop(self) -> None:
        task = self._lyrics_fetch_task
        self._lyrics_fetch_task = None
        if task and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        if self.tracker is not None:
            await self.tracker.stop()

    async def reconfigure(self, media_config: dict) -> None:
        """Apply changed media settings and restart only the OS tracker."""
        async with self._reconfig_lock:
            await self.stop()
            self.config = dict(media_config)
            self.enabled = bool(self.config.get("enabled", False))
            if self._custom_tracker is None:
                self.tracker = self._create_tracker() if self.enabled else None
            self._active_track_hash = ""
            if not self.enabled:
                self.last_track_state = {
                    **self.last_track_state,
                    "available": False,
                    "status": "Stopped",
                    "position_ms": 0,
                    "has_cover": False,
                    "cover_url": "",
                }
                await self.broadcaster.broadcast(self.last_track_state)
            if not self.enabled or not self.config.get("show_lyrics", True):
                self.last_lyrics_state = {
                    "type": "lyrics_update",
                    "track": "",
                    "instrumental": False,
                    "has_synced": False,
                    "lines": [],
                    "source": "none",
                }
                await self.broadcaster.broadcast(self.last_lyrics_state)
            await self.start()

    def _calc_track_hash(self, artist: str, title: str) -> str:
        clean = f"{artist.strip().lower()}:::{title.strip().lower()}"
        return hashlib.md5(clean.encode("utf-8")).hexdigest()

    async def _handle_tracker_update(self, raw_state: dict) -> None:
        """Handle raw state update from active OS tracker."""
        if not self.enabled:
            return
        artist = raw_state.get("artist") or ""
        title = raw_state.get("title") or ""
        track_hash = self._calc_track_hash(artist, title) if (artist or title) else ""

        # Cover URL pointer
        cover_url = f"/api/media/cover?h={track_hash}" if raw_state.get("has_cover") else ""

        payload = {
            "type": "now_playing",
            "available": raw_state.get("available", False),
            "player": raw_state.get("player", ""),
            "status": raw_state.get("status", "Stopped"),
            "title": title,
            "artist": artist,
            "album": raw_state.get("album", ""),
            "position_ms": raw_state.get("position_ms", 0),
            "duration_ms": raw_state.get("duration_ms"),
            "has_cover": raw_state.get("has_cover", False),
            "cover_url": cover_url,
            "track_id": track_hash,
            "source": "local",
        }

        self.last_track_state = payload
        await self.broadcaster.broadcast(payload)

        # If track changed and status is Playing, clear stale lyrics and fetch new ones.
        if (
            self.config.get("show_lyrics", True)
            and track_hash
            and track_hash != self._active_track_hash
            and payload.get("status") == "Playing"
        ):
            self._active_track_hash = track_hash
            if self._lyrics_fetch_task and not self._lyrics_fetch_task.done():
                self._lyrics_fetch_task.cancel()
            self.last_lyrics_state = {
                "type": "lyrics_update",
                "track": f"{artist} — {title}" if artist and title else (title or artist),
                "instrumental": False,
                "has_synced": False,
                "lines": [],
                "source": "loading",
            }
            await self.broadcaster.broadcast(self.last_lyrics_state)
            task = asyncio.create_task(
                self._load_and_broadcast_lyrics(
                    artist=artist,
                    title=title,
                    album=raw_state.get("album", ""),
                    duration_sec=(payload.get("duration_ms") // 1000) if payload.get("duration_ms") else None,
                    local_file=raw_state.get("local_file"),
                    expected_hash=track_hash,
                )
            )
            task.add_done_callback(
                lambda t: log.debug("lyrics task error: %s", t.exception())
                if not t.cancelled() and t.exception()
                else None
            )
            self._lyrics_fetch_task = task

    async def _load_and_broadcast_lyrics(
        self,
        artist: str,
        title: str,
        album: str = "",
        duration_sec: int | None = None,
        local_file: str | Path | None = None,
        expected_hash: str = "",
    ) -> None:
        if not self.enabled or not self.config.get("show_lyrics", True):
            return
        lyrics = await self.lyrics_service.get_lyrics(
            artist=artist,
            title=title,
            album=album,
            duration_sec=duration_sec,
            local_file=local_file,
        )
        if not self.enabled or (expected_hash and expected_hash != self._active_track_hash):
            return
        lyrics_payload = {
            "type": "lyrics_update",
            "track": lyrics.get("track", f"{artist} — {title}"),
            "instrumental": lyrics.get("instrumental", False),
            "has_synced": lyrics.get("has_synced", False),
            "lines": lyrics.get("lines", []),
            "source": lyrics.get("source", "none"),
        }
        self.last_lyrics_state = lyrics_payload
        await self.broadcaster.broadcast(lyrics_payload)

    async def get_cover_bytes(self) -> tuple[bytes | None, str]:
        if not self.enabled or self.tracker is None:
            return None, "image/jpeg"
        return await self.tracker.get_cover_bytes()

    async def play(self) -> bool:
        if not self.enabled or self.tracker is None:
            return False
        return await self.tracker.play()

    async def pause(self) -> bool:
        if not self.enabled or self.tracker is None:
            return False
        return await self.tracker.pause()

    async def toggle(self) -> bool:
        if not self.enabled or self.tracker is None:
            return False
        return await self.tracker.toggle()

    async def next_track(self) -> bool:
        if not self.enabled or self.tracker is None:
            return False
        return await self.tracker.next_track()

    async def previous_track(self) -> bool:
        if not self.enabled or self.tracker is None:
            return False
        return await self.tracker.previous_track()
