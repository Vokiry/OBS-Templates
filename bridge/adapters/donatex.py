import asyncio
import json
import logging
import re
import time
from collections import OrderedDict, deque
from urllib.parse import parse_qs, urlparse

import aiohttp

from adapters.base import ExponentialBackoff

log = logging.getLogger("bridge.donatex")

PUBLIC_HUB_NEGOTIATE = "https://donatex.gg/api/public-donations-hub/negotiate?negotiateVersion=1"
PUBLIC_HUB_WS = "https://donatex.gg/api/public-donations-hub"

MUSIC_HUB_NEGOTIATE = "https://donatex.gg/api/music-widgets-hub/negotiate?negotiateVersion=1"
MUSIC_HUB_WS = "https://donatex.gg/api/music-widgets-hub"

MUSIC_CURRENT_API = "https://donatex.gg/api/v1/music/current"
MUSIC_SKIP_API = "https://donatex.gg/api/v1/music/skip-current"

RECORD_SEP = "\x1e"
MAX_SIGNALR_BUFFER_BYTES = 512 * 1024
MAX_CACHE_ENTRIES = 128

YOUTUBE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
YOUTUBE_PATH_REGEX = re.compile(
    r"(?:https?://)?(?:www\.|m\.|music\.)?(?:youtu\.be/|youtube\.com/(?:shorts/|live/|embed/))([A-Za-z0-9_-]{11})(?![A-Za-z0-9_-])",
    re.IGNORECASE,
)
YOUTUBE_URL_REGEX = re.compile(
    r"https?://(?:www\.|m\.|music\.)?youtube\.com/watch\?[^\s\"'<>]+",
    re.IGNORECASE,
)


def _norm_id(val) -> str | None:
    if val is None:
        return None
    s = str(val).strip()
    return s or None


def extract_youtube_id(text: str) -> str | None:
    """Extract a validated 11-char YouTube video ID from any watch/short/live/embed/youtu.be URL."""
    if not text:
        return None
    raw = str(text)
    for url_match in YOUTUBE_URL_REGEX.finditer(raw):
        parsed = urlparse(url_match.group(0))
        v_list = parse_qs(parsed.query).get("v")
        if v_list and YOUTUBE_ID_RE.match(v_list[0]):
            return v_list[0]
    match = YOUTUBE_PATH_REGEX.search(raw)
    if match:
        return match.group(1)
    # Also handle schemeless youtube.com/watch?v=...
    if "youtube.com/watch" in raw.lower():
        m = re.search(r"[?&]v=([A-Za-z0-9_-]{11})(?![A-Za-z0-9_-])", raw)
        if m:
            return m.group(1)
    return None


_PLACEHOLDER_DONORS = {
    "",
    "viewer",
    "anonymous",
    "заказ трека",
    "добавление трека в очередь",
}


def is_placeholder_donor(name: str | None) -> bool:
    return str(name or "").strip().lower() in _PLACEHOLDER_DONORS


def extract_real_donor(data: dict) -> str:
    """Extract a real donor nickname from DonateX payloads, ignoring service placeholders."""
    if not isinstance(data, dict):
        return ""
    candidates = [
        data.get("donor"),
        data.get("username"),
        data.get("userName"),
        data.get("senderName"),
        data.get("donorName"),
        data.get("author"),
        data.get("name"),
    ]
    nested = data.get("donation")
    if isinstance(nested, dict):
        candidates.extend(
            [
                nested.get("username"),
                nested.get("userName"),
                nested.get("donor"),
                nested.get("name"),
            ]
        )
    for raw in candidates:
        cleaned = str(raw or "").strip()
        if cleaned and not is_placeholder_donor(cleaned):
            return cleaned
    return ""


class DonateXAdapter:
    def __init__(self, token: str, broadcast, runtime_state=None):
        self.token = token.strip()
        self.broadcast = broadcast
        self.runtime_state = runtime_state
        self.widget_id = None
        self.music_ws = None
        self._pending_donatex_ids: deque[str] = deque()
        self._current_donation_id: str | None = None
        self._recently_skipped: OrderedDict[str, float] = OrderedDict()
        self._last_local_skip_ts: float = 0.0
        self._recent_music_donations: OrderedDict[str, dict] = OrderedDict()
        self._active_music_by_yt: OrderedDict[str, tuple[str, float]] = OrderedDict()
        self._http_session: aiohttp.ClientSession | None = None
        self._auth_failed = asyncio.Event()
        self.headers = {
            "Authorization": f"Bearer {self.token}",
            "X-External-Token": self.token,
        }

    @property
    def current_donation_id(self) -> str | None:
        return self._current_donation_id

    @current_donation_id.setter
    def current_donation_id(self, value: str | None) -> None:
        norm = _norm_id(value)
        self._current_donation_id = norm
        if norm and norm not in self._pending_donatex_ids:
            self._pending_donatex_ids.append(norm)
        elif norm is None:
            self._pending_donatex_ids.clear()

    def _get_session(self, timeout_sec: float = 15.0) -> tuple[aiohttp.ClientSession, bool]:
        if self._http_session is not None and not self._http_session.closed:
            return self._http_session, False
        return aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout_sec)), True

    def _set_state(self, connected: bool, error: str | None = None) -> None:
        global is_connected, last_error
        if self.runtime_state is not None:
            self.runtime_state.connected = connected
            self.runtime_state.error = error
        else:
            is_connected = connected
            last_error = error

    def _prune_recent_donations(self) -> None:
        now = time.monotonic()
        cutoff = now - 900.0
        for k, entry in list(self._recent_music_donations.items()):
            if entry.get("ts", 0.0) < cutoff:
                self._recent_music_donations.pop(k, None)
        while len(self._recent_music_donations) > MAX_CACHE_ENTRIES:
            self._recent_music_donations.popitem(last=False)

        for yt_key, (_did, ts) in list(self._active_music_by_yt.items()):
            if ts < cutoff:
                self._active_music_by_yt.pop(yt_key, None)
        while len(self._active_music_by_yt) > MAX_CACHE_ENTRIES:
            self._active_music_by_yt.popitem(last=False)

        skip_cutoff = now - 15.0
        for did, ts in list(self._recently_skipped.items()):
            if ts < skip_cutoff:
                self._recently_skipped.pop(did, None)
        while len(self._recently_skipped) > 64:
            self._recently_skipped.popitem(last=False)

    def _mark_skipped(self, did: str | None) -> None:
        now = time.monotonic()
        self._last_local_skip_ts = now
        if did:
            self._recently_skipped[did] = now
            try:
                self._pending_donatex_ids.remove(did)
            except ValueError:
                pass
            for yt_k, (stored_did, _ts) in list(self._active_music_by_yt.items()):
                if stored_did == did:
                    self._active_music_by_yt.pop(yt_k, None)
        self._current_donation_id = self._pending_donatex_ids[0] if self._pending_donatex_ids else None
        self._prune_recent_donations()

    def _remember_music_donation(
        self, youtube_id: str, user: str, amount: str, message: str, donation_id: str | None = None
    ) -> None:
        self._prune_recent_donations()
        if is_placeholder_donor(user):
            return
        norm_did = _norm_id(donation_id)
        entry = {
            "user": user,
            "amount": amount,
            "message": message,
            "donationId": norm_did or "",
            "ts": time.monotonic(),
        }
        self._recent_music_donations[f"yt:{youtube_id}"] = entry
        if norm_did:
            self._recent_music_donations[f"id:{norm_did}"] = entry

    def _lookup_music_donation(self, youtube_id: str, donation_id: str | None = None) -> dict | None:
        self._prune_recent_donations()
        norm_did = _norm_id(donation_id)
        if norm_did and f"id:{norm_did}" in self._recent_music_donations:
            return self._recent_music_donations[f"id:{norm_did}"]
        return self._recent_music_donations.get(f"yt:{youtube_id}")

    async def fetch_music_widget_id(self) -> str | None:
        session, owns = self._get_session(timeout_sec=8.0)
        try:
            async with session.get(MUSIC_CURRENT_API, headers=self.headers) as resp:
                if resp.status == 401:
                    self._auth_failed.set()
                    return None
                if resp.status == 200:
                    data = await resp.json()
                    if not isinstance(data, dict):
                        return None
                    self.widget_id = data.get("widgetId")
                    did = _norm_id(data.get("donationId"))
                    if did:
                        if did not in self._pending_donatex_ids:
                            self._pending_donatex_ids.append(did)
                        if self._current_donation_id is None:
                            self._current_donation_id = did
                    if data.get("hasTrack") and data.get("musicLink"):
                        yt_id = extract_youtube_id(data["musicLink"])
                        if yt_id:
                            donor = extract_real_donor(data)
                            cached = self._lookup_music_donation(yt_id, did)
                            if not donor and cached:
                                donor = cached.get("user", "")
                            log.info("donatex: queue has active track on startup: %s", data["musicLink"])
                            req_payload: dict = {
                                "type": "media_request",
                                "user": donor or "viewer",
                                "amount": (cached or {}).get("amount", ""),
                                "message": (cached or {}).get("message", ""),
                                "youtubeId": yt_id,
                                "title": data.get("title") or "YouTube Track",
                                "source": "donatex",
                            }
                            if did:
                                req_payload["donationId"] = did
                                req_payload["requestId"] = did
                            await self.broadcast(req_payload)
                    return self.widget_id
        except Exception as e:
            log.warning("could not fetch music widget ID from DonateX API: %s", e)
        finally:
            if owns:
                await session.close()
        return None

    async def skip_current_track(self, donation_id: str | None = None) -> bool:
        did = _norm_id(donation_id) or self._current_donation_id
        success = False
        session = None
        owns = False
        try:
            session, owns = self._get_session(timeout_sec=8.0)
            if not did:
                try:
                    async with session.get(MUSIC_CURRENT_API, headers=self.headers) as resp:
                        if resp.status == 200:
                            cur_data = await resp.json()
                            if isinstance(cur_data, dict):
                                did = _norm_id(cur_data.get("donationId"))
                                if not self.widget_id:
                                    self.widget_id = cur_data.get("widgetId")
                except Exception:
                    pass

            # Use exactly one queue-advancing mechanism; the others are fallbacks only.
            try:
                async with session.post(MUSIC_SKIP_API, headers=self.headers) as resp:
                    if resp.status == 200:
                        log.info("donatex: track marked as played/skipped via API")
                        success = True
                    else:
                        log.warning("donatex: skip-current returned status %d: %s", resp.status, await resp.text())
            except Exception as e:
                log.warning("could not skip track via DonateX API: %s", e)

            if not success and self.music_ws and not self.music_ws.closed and self.widget_id:
                try:
                    play_next_msg = (
                        json.dumps(
                            {
                                "type": 1,
                                "invocationId": f"next_{int(time.time() * 1000)}",
                                "target": "PlayNextSong",
                                "arguments": [self.widget_id],
                            }
                        )
                        + RECORD_SEP
                    )
                    await self.music_ws.send_str(play_next_msg)
                    log.info("donatex: sent PlayNextSong fallback for widget %s", self.widget_id)
                    success = True
                except Exception as e:
                    log.debug("donatex: error sending SignalR PlayNextSong: %s", e)

            if not success and did and self.widget_id:
                try:
                    async with session.post(
                        "https://donatex.gg/api/music-widgets/complete-playback",
                        params={"widgetId": str(self.widget_id), "donationId": did},
                        headers=self.headers,
                    ) as resp:
                        success = resp.status == 200
                    if not success:
                        async with session.post(
                            "https://donatex.gg/api/music-widgets/set-music-as-played",
                            params={"donationId": did},
                            headers=self.headers,
                        ) as resp:
                            success = resp.status == 200
                except Exception as e:
                    log.debug("donatex: complete-playback error: %s", e)
        finally:
            if owns and session is not None and hasattr(session, "close"):
                await session.close()

        if success:
            self._mark_skipped(did)
        return success

    async def skip_current_donation(self) -> bool:
        session, owns = self._get_session(timeout_sec=8.0)
        try:
            async with session.post(
                "https://donatex.gg/api/v1/donations/skip-current", headers=self.headers
            ) as resp:
                if resp.status == 200:
                    log.info("donatex: current donation skipped via API")
                    return True
        except Exception as e:
            log.warning("could not skip donation via DonateX API: %s", e)
        finally:
            if owns:
                await session.close()
        return False

    async def _signalr_handshake(self, ws) -> str:
        """Send SignalR JSON protocol handshake and return any pipelined trailing buffer."""
        await ws.send_str(json.dumps({"protocol": "json", "version": 1}) + RECORD_SEP)
        buffer = ""
        while RECORD_SEP not in buffer:
            msg = await asyncio.wait_for(ws.receive(), timeout=15.0)
            if msg.type != aiohttp.WSMsgType.TEXT:
                raise ConnectionError(f"SignalR handshake interrupted ({msg.type})")
            buffer += msg.data
            if len(buffer) > MAX_SIGNALR_BUFFER_BYTES:
                raise ValueError("SignalR handshake exceeded max buffer size")
        raw_hs, rest = buffer.split(RECORD_SEP, 1)
        if raw_hs.strip():
            hs_data = json.loads(raw_hs)
            if isinstance(hs_data, dict) and hs_data.get("error"):
                raise ConnectionError(f"SignalR handshake error: {hs_data['error']}")
        return rest

    async def _drain_signalr_buffer(self, buffer: str, on_message, ws) -> tuple[str, bool]:
        """Parse all complete SignalR frames from *buffer*; return ``(remainder, should_close)``."""
        while RECORD_SEP in buffer:
            raw, buffer = buffer.split(RECORD_SEP, 1)
            if not raw.strip():
                continue
            try:
                parsed = json.loads(raw)
            except Exception as exc:
                log.warning("donatex SignalR parse error: %s", exc)
                continue
            if not isinstance(parsed, dict):
                continue
            msg_type = parsed.get("type")
            if msg_type == 6:  # SignalR ping
                continue
            if msg_type == 7:  # SignalR close frame
                log.warning("donatex SignalR close frame: %s", parsed.get("error") or "closed")
                return buffer, True
            try:
                await on_message(parsed, ws)
            except Exception as exc:
                log.warning("donatex SignalR message handler error: %s", exc)
        return buffer, False

    async def run_donations_hub(self) -> None:
        """Connects to public-donations-hub for real-time donations & alerts."""
        backoff = ExponentialBackoff(initial=3.0, maximum=60.0)
        try:
            while True:
                connected_at = 0.0
                try:
                    log.info("donatex: negotiating public donations hub...")
                    session, owns = self._get_session(timeout_sec=15.0)
                    try:
                        async with session.post(PUBLIC_HUB_NEGOTIATE, headers=self.headers) as resp:
                            if resp.status == 401:
                                self._auth_failed.set()
                                self._set_state(False, "401 Unauthorized")
                                log.error(
                                    "donatex: 401 Unauthorized. Check External token in donatex.gg -> Settings -> Api"
                                )
                                await asyncio.sleep(60)
                                continue
                            resp.raise_for_status()
                            data = await resp.json()

                        connection_token = _norm_id(data.get("connectionToken") or data.get("connectionId"))
                        if not connection_token:
                            raise ValueError("DonateX donations hub negotiate returned empty connectionToken")

                        async with session.ws_connect(
                            PUBLIC_HUB_WS,
                            params={"id": connection_token},
                            headers=self.headers,
                            heartbeat=15,
                        ) as ws:
                            buffer = await self._signalr_handshake(ws)
                            self._auth_failed.clear()
                            self._set_state(True, None)
                            connected_at = time.monotonic()
                            log.info("donatex: donations hub connected & listening for donations!")

                            async def _on_don(parsed: dict, _ws) -> None:
                                await self.handle_donation_message(parsed)

                            buffer, should_close = await self._drain_signalr_buffer(buffer, _on_don, ws)
                            if not should_close:
                                async for msg in ws:
                                    if msg.type == aiohttp.WSMsgType.TEXT:
                                        buffer += msg.data
                                        if len(buffer) > MAX_SIGNALR_BUFFER_BYTES:
                                            raise ValueError("SignalR donations buffer overflow")
                                        buffer, should_close = await self._drain_signalr_buffer(
                                            buffer, _on_don, ws
                                        )
                                        if should_close:
                                            break
                                    elif msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                                        break
                    finally:
                        if owns:
                            await session.close()

                    if connected_at and (time.monotonic() - connected_at) > 30.0:
                        backoff.reset()
                    delay = backoff.next_delay()
                    self._set_state(False, None)
                    log.warning("donatex donations hub closed, reconnecting in %.1fs...", delay)
                    await asyncio.sleep(delay)

                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    if connected_at and (time.monotonic() - connected_at) > 30.0:
                        backoff.reset()
                    delay = backoff.next_delay()
                    self._set_state(False, str(e))
                    log.warning("donatex donations hub error (%s), reconnecting in %.1fs...", e, delay)
                    await asyncio.sleep(delay)
        finally:
            self._set_state(False, self.runtime_state.error if self.runtime_state else last_error)

    async def run_music_hub(self) -> None:
        """Connects to music-widgets-hub to register widget presence and receive song orders."""
        backoff = ExponentialBackoff(initial=3.0, maximum=60.0)
        while True:
            connected_at = 0.0
            try:
                if self._auth_failed.is_set():
                    await asyncio.sleep(30)
                    continue

                if not self.widget_id:
                    await self.fetch_music_widget_id()

                if not self.widget_id:
                    await asyncio.sleep(15)
                    continue

                log.info("donatex: negotiating music widget hub for %s...", self.widget_id)
                session, owns = self._get_session(timeout_sec=15.0)
                try:
                    async with session.post(MUSIC_HUB_NEGOTIATE) as resp:
                        resp.raise_for_status()
                        data = await resp.json()

                    connection_token = _norm_id(data.get("connectionToken") or data.get("connectionId"))
                    if not connection_token:
                        raise ValueError("DonateX music hub negotiate returned empty connectionToken")

                    async with session.ws_connect(
                        MUSIC_HUB_WS,
                        params={"id": connection_token},
                        heartbeat=15,
                    ) as ws:
                        self.music_ws = ws
                        buffer = await self._signalr_handshake(ws)

                        await ws.send_str(
                            json.dumps(
                                {
                                    "type": 1,
                                    "invocationId": "join_1",
                                    "target": "JoinWidget",
                                    "arguments": [self.widget_id],
                                }
                            )
                            + RECORD_SEP
                        )
                        connected_at = time.monotonic()
                        log.info("donatex: music widget connected & joined group! (OBS widget online)")

                        async def heartbeat_loop():
                            hb_id = 1
                            try:
                                while True:
                                    await asyncio.sleep(10)
                                    hb_id += 1
                                    await ws.send_str(
                                        json.dumps(
                                            {
                                                "type": 1,
                                                "invocationId": f"hb_{hb_id}",
                                                "target": "Heartbeat",
                                                "arguments": [],
                                            }
                                        )
                                        + RECORD_SEP
                                    )
                                    await ws.send_str(json.dumps({"type": 6}) + RECORD_SEP)
                            except asyncio.CancelledError:
                                raise
                            except Exception as hb_exc:
                                log.warning("donatex music heartbeat failed (%s); closing ws", hb_exc)
                                try:
                                    await ws.close()
                                except Exception:
                                    pass

                        hb_task = asyncio.create_task(heartbeat_loop())
                        try:
                            buffer, should_close = await self._drain_signalr_buffer(
                                buffer, self.handle_music_message, ws
                            )
                            if not should_close:
                                async for msg in ws:
                                    if msg.type == aiohttp.WSMsgType.TEXT:
                                        buffer += msg.data
                                        if len(buffer) > MAX_SIGNALR_BUFFER_BYTES:
                                            raise ValueError("SignalR music buffer overflow")
                                        buffer, should_close = await self._drain_signalr_buffer(
                                            buffer, self.handle_music_message, ws
                                        )
                                        if should_close:
                                            break
                                    elif msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                                        break
                        finally:
                            hb_task.cancel()
                            try:
                                await hb_task
                            except (asyncio.CancelledError, Exception):
                                pass
                            self.music_ws = None
                finally:
                    if owns:
                        await session.close()

                if connected_at and (time.monotonic() - connected_at) > 30.0:
                    backoff.reset()
                delay = backoff.next_delay()
                log.warning("donatex music hub closed, reconnecting in %.1fs...", delay)
                await asyncio.sleep(delay)

            except asyncio.CancelledError:
                raise
            except Exception as e:
                if connected_at and (time.monotonic() - connected_at) > 30.0:
                    backoff.reset()
                delay = backoff.next_delay()
                log.warning("donatex music hub error (%s), reconnecting in %.1fs...", e, delay)
                await asyncio.sleep(delay)

    async def handle_donation_message(self, msg: dict) -> None:
        if msg.get("type") != 1:
            return

        target = msg.get("target")
        args = msg.get("arguments") or []
        if not args or not isinstance(args[0], dict):
            return

        data = args[0]
        if target in ("DonationCreated", "DonationRerun"):
            is_rerun = target == "DonationRerun"
            user = data.get("username") or data.get("name") or "anonymous"
            raw_amount = data.get("amount")
            if raw_amount is None or raw_amount == "":
                raw_amount = data.get("amountInRub")
            amount = "" if raw_amount is None else raw_amount
            currency = data.get("currency") or "RUB"
            raw_msg = data.get("message")
            message = str(raw_msg).strip() if isinstance(raw_msg, str) else ""
            music_link = str(data.get("musicLink") or "").strip()
            amount_str = f"{amount} {currency}".strip()
            body = f"{user} · {amount_str}".strip(" ·")

            youtube_id = extract_youtube_id(music_link) or extract_youtube_id(message)

            voice_file = data.get("voiceFilePath") or data.get("voice_file_path")
            ai_voice_file = data.get("aiResponseVoiceFilePath") or data.get("ai_response_voice_file_path")
            ai_response = data.get("aiResponse") or data.get("ai_response")

            payload: dict = {
                "type": "alert",
                "kind": "donate",
                "user": str(user),
                "amount": amount_str,
                "message": message,
                "body": body,
                "isTest": bool(data.get("isTest", False)),
                "isRerun": is_rerun,
            }
            if youtube_id:
                payload["youtubeId"] = youtube_id
            if voice_file:
                payload["voiceUrl"] = voice_file
                log.info("donatex: donation includes voice audio: %s", voice_file)
            if ai_voice_file:
                payload["aiVoiceUrl"] = ai_voice_file
            if ai_response:
                payload["aiResponse"] = str(ai_response)

            log.info("donatex: %s from %s (%s)", target, user, amount_str)
            await self.broadcast(payload)

            # Reruns must NEVER re-queue music requests or enrichments!
            if is_rerun:
                return

            donation_id = _norm_id(data.get("donationId") or data.get("id"))
            if youtube_id:
                self._remember_music_donation(youtube_id, str(user), amount_str, message, donation_id=donation_id)
                existing_entry = self._active_music_by_yt.get(youtube_id)
                existing_did = existing_entry[0] if existing_entry else None
                if music_link and existing_did and not is_placeholder_donor(user):
                    await self.broadcast(
                        {
                            "type": "media_request",
                            "user": str(user),
                            "amount": amount_str,
                            "message": message,
                            "youtubeId": youtube_id,
                            "source": "donatex",
                            "donationId": existing_did,
                            "requestId": existing_did,
                            "isEnrichment": True,
                        }
                    )

            if not music_link and youtube_id:
                log.info("donatex: ad-hoc YouTube link in donation message: %s", youtube_id)
                await self.broadcast(
                    {
                        "type": "media_request",
                        "user": str(user),
                        "amount": amount_str,
                        "message": message,
                        "youtubeId": youtube_id,
                        "title": "YouTube Track",
                        "source": "donation_message",
                    }
                )

    async def handle_music_message(self, msg: dict, ws) -> None:
        if msg.get("type") != 1:
            return

        target = msg.get("target")
        args = msg.get("arguments") or []
        data = args[0] if (args and isinstance(args[0], dict)) else {}

        if target == "ReceiveNewSong":
            link = str(data.get("link") or data.get("musicLink") or "")
            title = data.get("title") or "YouTube Track"
            raw_vid = str(data.get("videoId") or "").strip()
            yt_id = raw_vid if YOUTUBE_ID_RE.match(raw_vid) else extract_youtube_id(link)
            did = _norm_id(data.get("donationId") or data.get("id"))
            if did:
                if did not in self._pending_donatex_ids:
                    self._pending_donatex_ids.append(did)
                if self._current_donation_id is None:
                    self._current_donation_id = did

            donor = extract_real_donor(data)
            amount_str = str(data.get("amount") or "").strip()
            message_str = str(data.get("message") or "").strip()

            if yt_id:
                cached = self._lookup_music_donation(yt_id, did)
                if cached:
                    if not donor:
                        donor = cached.get("user", "")
                    if not amount_str:
                        amount_str = cached.get("amount", "")
                    if not message_str:
                        message_str = cached.get("message", "")

                if not donor:
                    session = None
                    owns = False
                    try:
                        session, owns = self._get_session(timeout_sec=2.0)
                        async with session.get(MUSIC_CURRENT_API, headers=self.headers) as resp:
                            if resp.status == 200:
                                cur = await resp.json()
                                if isinstance(cur, dict):
                                    cur_did = _norm_id(cur.get("donationId"))
                                    cur_yt = extract_youtube_id(str(cur.get("musicLink") or ""))
                                    # Only adopt donor if MUSIC_CURRENT_API matches THIS track
                                    if (did and cur_did == did) or (not did and cur_yt == yt_id):
                                        donor = extract_real_donor(cur)
                    except Exception:
                        pass
                    finally:
                        if owns and session is not None and hasattr(session, "close"):
                            await session.close()

                if did:
                    self._prune_recent_donations()
                    self._active_music_by_yt[yt_id] = (did, time.monotonic())

                log.info(
                    "donatex: ReceiveNewSong: %s (%s) by %s [donationId: %s]",
                    title,
                    yt_id,
                    donor or "viewer",
                    did,
                )
                req_payload: dict = {
                    "type": "media_request",
                    "user": donor or "viewer",
                    "title": title,
                    "youtubeId": yt_id,
                    "link": link,
                    "source": "donatex",
                }
                if did:
                    req_payload["donationId"] = did
                    req_payload["requestId"] = did
                if amount_str:
                    req_payload["amount"] = amount_str
                if message_str:
                    req_payload["message"] = message_str
                await self.broadcast(req_payload)

        elif target in ("SongSkipped", "SkipSong", "PlayNextSong"):
            log.info("donatex: music skipped by server dashboard (%s)", target)
            self._prune_recent_donations()
            event_did = _norm_id(data.get("donationId") or data.get("id"))
            now = time.monotonic()

            # Suppress echoes of skips we just initiated ourselves (prevents double-skip race!)
            if event_did and event_did in self._recently_skipped:
                log.debug("donatex: ignoring echoed skip for %s", event_did)
                return
            if not event_did and (now - self._last_local_skip_ts) < 3.0:
                log.debug("donatex: ignoring echoed un-ID'd skip shortly after local skip")
                return

            did = event_did
            if not did and self._pending_donatex_ids:
                did = self._pending_donatex_ids.popleft()
            elif did:
                try:
                    self._pending_donatex_ids.remove(did)
                except ValueError:
                    pass
            self._current_donation_id = self._pending_donatex_ids[0] if self._pending_donatex_ids else None

            if not did:
                log.debug("donatex: ignoring server skip with no matching donationId")
                return

            for yt_k, (stored_did, _ts) in list(self._active_music_by_yt.items()):
                if stored_did == did:
                    self._active_music_by_yt.pop(yt_k, None)

            await self.broadcast(
                {
                    "type": "media_control",
                    "action": "skip",
                    "origin": "donatex_server",
                    "requestId": did,
                    "donationId": did,
                }
            )

    async def run(self) -> None:
        self._http_session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15))
        try:
            await asyncio.gather(
                self.run_donations_hub(),
                self.run_music_hub(),
            )
        finally:
            if self._http_session is not None and not self._http_session.closed:
                await self._http_session.close()
            self._http_session = None


active_adapter: DonateXAdapter | None = None
is_connected: bool = False
last_error: str | None = None


def get_status() -> dict:
    return {
        "connected": is_connected,
        "error": last_error,
    }


async def skip_track(donation_id: str | None = None) -> bool:
    if active_adapter:
        return await active_adapter.skip_current_track(donation_id=donation_id)
    return False


async def skip_donation() -> bool:
    if active_adapter:
        return await active_adapter.skip_current_donation()
    return False


async def run(config: dict, broadcast) -> None:
    global active_adapter, is_connected, last_error
    rt = config.get("_runtime_state")
    token = str(config.get("token") or config.get("api_key") or "").strip()
    if not token:
        msg = "DonateX token is not specified"
        if rt is not None:
            rt.connected = False
            rt.error = msg
        else:
            is_connected = False
            last_error = msg
        log.warning("donatex adapter disabled: %s", msg)
        return

    adapter = DonateXAdapter(token, broadcast, runtime_state=rt)
    if rt is not None:
        rt.instance = adapter
    else:
        active_adapter = adapter
    try:
        await adapter.run()
    finally:
        if rt is not None:
            rt.instance = None
            rt.connected = False
        elif active_adapter is adapter:
            active_adapter = None
            is_connected = False
