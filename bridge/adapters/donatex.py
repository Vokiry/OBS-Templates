import asyncio
import json
import logging
import re
import time

import aiohttp

log = logging.getLogger("bridge.donatex")

PUBLIC_HUB_NEGOTIATE = "https://donatex.gg/api/public-donations-hub/negotiate?negotiateVersion=1"
PUBLIC_HUB_WS = "https://donatex.gg/api/public-donations-hub"

MUSIC_HUB_NEGOTIATE = "https://donatex.gg/api/music-widgets-hub/negotiate?negotiateVersion=1"
MUSIC_HUB_WS = "https://donatex.gg/api/music-widgets-hub"

MUSIC_CURRENT_API = "https://donatex.gg/api/v1/music/current"
MUSIC_SKIP_API = "https://donatex.gg/api/v1/music/skip-current"

RECORD_SEP = "\x1e"

YOUTUBE_REGEX = re.compile(
    r"(?:https?://)?(?:www\.|m\.|music\.)?(?:youtu\.be/|youtube\.com/(?:watch\?v=|shorts/|live/|embed/))([A-Za-z0-9_-]{11})",
    re.IGNORECASE,
)


def extract_youtube_id(text: str) -> str | None:
    if not text:
        return None
    match = YOUTUBE_REGEX.search(text)
    return match.group(1) if match else None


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
        self.current_donation_id = None
        self._recent_music_donations: dict[str, dict] = {}
        self._active_music_by_yt: dict[str, tuple[str, float]] = {}
        self.headers = {
            "Authorization": f"Bearer {self.token}",
            "X-External-Token": self.token,
        }

    def _set_state(self, connected: bool, error: str | None = None) -> None:
        global is_connected, last_error
        if self.runtime_state is not None:
            self.runtime_state.connected = connected
            self.runtime_state.error = error
        else:
            is_connected = connected
            last_error = error

    def _prune_recent_donations(self) -> None:
        cutoff = time.monotonic() - 900.0
        for k, entry in list(self._recent_music_donations.items()):
            if entry.get("ts", 0.0) < cutoff:
                self._recent_music_donations.pop(k, None)
        for yt_key, (_did, ts) in list(self._active_music_by_yt.items()):
            if ts < cutoff:
                self._active_music_by_yt.pop(yt_key, None)

    def _remember_music_donation(
        self, youtube_id: str, user: str, amount: str, message: str, donation_id: str | None = None
    ) -> None:
        self._prune_recent_donations()
        if is_placeholder_donor(user):
            return
        entry = {
            "user": user,
            "amount": amount,
            "message": message,
            "donationId": donation_id or "",
            "ts": time.monotonic(),
        }
        self._recent_music_donations[f"yt:{youtube_id}"] = entry
        if donation_id:
            self._recent_music_donations[f"id:{donation_id}"] = entry

    def _lookup_music_donation(self, youtube_id: str, donation_id: str | None = None) -> dict | None:
        self._prune_recent_donations()
        if donation_id and f"id:{donation_id}" in self._recent_music_donations:
            return self._recent_music_donations[f"id:{donation_id}"]
        return self._recent_music_donations.get(f"yt:{youtube_id}")

    async def fetch_music_widget_id(self) -> str | None:
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as session:
                async with session.get(MUSIC_CURRENT_API, headers=self.headers) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        self.widget_id = data.get("widgetId")
                        self.current_donation_id = data.get("donationId")
                        if data.get("hasTrack") and data.get("musicLink"):
                            yt_id = extract_youtube_id(data["musicLink"])
                            if yt_id:
                                donor = extract_real_donor(data)
                                cached = self._lookup_music_donation(yt_id, self.current_donation_id)
                                if not donor and cached:
                                    donor = cached.get("user", "")
                                log.info("donatex: queue has active track on startup: %s", data["musicLink"])
                                await self.broadcast(
                                    {
                                        "type": "media_request",
                                        "user": donor or "viewer",
                                        "amount": (cached or {}).get("amount", ""),
                                        "message": (cached or {}).get("message", ""),
                                        "youtubeId": yt_id,
                                        "title": data.get("title") or "YouTube Track",
                                        "source": "donatex",
                                        "donationId": self.current_donation_id,
                                    }
                                )
                        return self.widget_id
        except Exception as e:
            log.warning("could not fetch music widget ID from DonateX API: %s", e)
        return None

    async def skip_current_track(self, donation_id: str | None = None) -> bool:
        did = donation_id or self.current_donation_id
        success = False

        # If donationId not known, try fetching it from current music endpoint
        if not did:
            try:
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4)) as session:
                    async with session.get(MUSIC_CURRENT_API, headers=self.headers) as resp:
                        if resp.status == 200:
                            cur_data = await resp.json()
                            did = cur_data.get("donationId")
                            if not self.widget_id:
                                self.widget_id = cur_data.get("widgetId")
            except Exception:
                pass

        # Use exactly one queue-advancing mechanism; the others are fallbacks only.
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as session:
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
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=6)) as session:
                    async with session.post(
                        "https://donatex.gg/api/music-widgets/complete-playback",
                        params={"widgetId": str(self.widget_id), "donationId": str(did)},
                        headers=self.headers,
                    ) as resp:
                        success = resp.status == 200
                    if not success:
                        async with session.post(
                            "https://donatex.gg/api/music-widgets/set-music-as-played",
                            params={"donationId": str(did)},
                            headers=self.headers,
                        ) as resp:
                            success = resp.status == 200
            except Exception as e:
                log.debug("donatex: complete-playback error: %s", e)

        if did:
            for yt_k, (stored_did, _ts) in list(self._active_music_by_yt.items()):
                if stored_did == str(did):
                    self._active_music_by_yt.pop(yt_k, None)
        self.current_donation_id = None
        return success

    async def skip_current_donation(self) -> bool:
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as session:
                async with session.post(
                    "https://donatex.gg/api/v1/donations/skip-current", headers=self.headers
                ) as resp:
                    if resp.status == 200:
                        log.info("donatex: current donation skipped via API")
                        return True
        except Exception as e:
            log.warning("could not skip donation via DonateX API: %s", e)
        return False

    async def run_donations_hub(self) -> None:
        """Connects to public-donations-hub for real-time donations & alerts."""
        try:
            while True:
                try:
                    log.info("donatex: negotiating public donations hub...")
                    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
                        async with session.post(PUBLIC_HUB_NEGOTIATE, headers=self.headers) as resp:
                            if resp.status == 401:
                                self._set_state(False, "401 Unauthorized")
                                log.error(
                                    "donatex: 401 Unauthorized. Check External token in donatex.gg -> Settings -> Api"
                                )
                                await asyncio.sleep(25)
                                continue
                            resp.raise_for_status()
                            data = await resp.json()

                        connection_token = data.get("connectionToken") or data.get("connectionId")
                        ws_url = f"{PUBLIC_HUB_WS}?id={connection_token}"

                        async with session.ws_connect(ws_url, headers=self.headers, heartbeat=15) as ws:
                            await ws.send_str(json.dumps({"protocol": "json", "version": 1}) + RECORD_SEP)
                            await ws.receive_str()
                            self._set_state(True, None)
                            log.info("donatex: donations hub connected & listening for donations!")

                            buffer = ""
                            async for msg in ws:
                                if msg.type == aiohttp.WSMsgType.TEXT:
                                    buffer += msg.data
                                    while RECORD_SEP in buffer:
                                        raw, buffer = buffer.split(RECORD_SEP, 1)
                                        if not raw.strip():
                                            continue
                                        try:
                                            await self.handle_donation_message(json.loads(raw))
                                        except Exception as e:
                                            log.warning("donatex donations hub parse error: %s", e)
                                elif msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                                    break

                    self._set_state(False, None)
                    log.warning("donatex donations hub closed cleanly, reconnecting in 10s...")
                    await asyncio.sleep(10)

                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    self._set_state(False, str(e))
                    log.warning("donatex donations hub error (%s), reconnecting in 10s...", e)
                    await asyncio.sleep(10)
        finally:
            self._set_state(False, self.runtime_state.error if self.runtime_state else last_error)

    async def run_music_hub(self) -> None:
        """Connects to music-widgets-hub to register widget presence and receive song orders."""
        while True:
            try:
                if not self.widget_id:
                    await self.fetch_music_widget_id()

                if not self.widget_id:
                    await asyncio.sleep(15)
                    continue

                log.info("donatex: negotiating music widget hub for %s...", self.widget_id)
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
                    async with session.post(MUSIC_HUB_NEGOTIATE) as resp:
                        resp.raise_for_status()
                        data = await resp.json()

                    connection_token = data.get("connectionToken") or data.get("connectionId")
                    ws_url = f"{MUSIC_HUB_WS}?id={connection_token}"

                    async with session.ws_connect(ws_url, heartbeat=15) as ws:
                        self.music_ws = ws
                        await ws.send_str(json.dumps({"protocol": "json", "version": 1}) + RECORD_SEP)
                        await ws.receive_str()

                        # 1. Join widget group to report presence to DonateX dashboard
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
                        log.info("donatex: music widget connected & joined group! (OBS widget online)")

                        # 2. Start periodic Heartbeat task
                        async def heartbeat_loop():
                            try:
                                hb_id = 1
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
                            except (asyncio.CancelledError, Exception):
                                pass

                        hb_task = asyncio.create_task(heartbeat_loop())
                        try:
                            buffer = ""
                            async for msg in ws:
                                if msg.type == aiohttp.WSMsgType.TEXT:
                                    buffer += msg.data
                                    while RECORD_SEP in buffer:
                                        raw, buffer = buffer.split(RECORD_SEP, 1)
                                        if not raw.strip():
                                            continue
                                        try:
                                            await self.handle_music_message(json.loads(raw), ws)
                                        except Exception as e:
                                            log.warning("donatex music hub parse error: %s", e)
                                elif msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                                    break
                        finally:
                            hb_task.cancel()
                            try:
                                await hb_task
                            except (asyncio.CancelledError, Exception):
                                pass
                            self.music_ws = None

                log.warning("donatex music hub closed cleanly, reconnecting in 10s...")
                await asyncio.sleep(10)

            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("donatex music hub error (%s), reconnecting in 10s...", e)
                await asyncio.sleep(10)

    async def handle_donation_message(self, msg: dict) -> None:
        if msg.get("type") != 1:
            return

        target = msg.get("target")
        args = msg.get("arguments") or []
        if not args or not isinstance(args[0], dict):
            return

        data = args[0]
        if target in ("DonationCreated", "DonationRerun"):
            user = data.get("username") or data.get("name") or "anonymous"
            amount = data.get("amount") or data.get("amountInRub") or ""
            currency = data.get("currency") or "RUB"
            message = (data.get("message") or "").strip()
            music_link = data.get("musicLink") or ""
            amount_str = f"{amount} {currency}".strip()
            body = f"{user} · {amount_str}".strip(" ·")

            youtube_id = extract_youtube_id(music_link) or extract_youtube_id(message)

            voice_file = data.get("voiceFilePath") or data.get("voice_file_path")
            ai_voice_file = data.get("aiResponseVoiceFilePath") or data.get("ai_response_voice_file_path")
            ai_response = data.get("aiResponse") or data.get("ai_response")

            payload = {
                "type": "alert",
                "kind": "donate",
                "user": user,
                "amount": amount_str,
                "message": message,
                "body": body,
                "isTest": data.get("isTest", False),
                "isRerun": target == "DonationRerun",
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

            donation_id = str(data.get("donationId") or data.get("id") or "").strip() or None
            if youtube_id:
                self._remember_music_donation(youtube_id, user, amount_str, message, donation_id=donation_id)
                # If ReceiveNewSong already arrived for this video before DonationCreated, enrich it now
                existing_entry = self._active_music_by_yt.get(youtube_id)
                existing_did = existing_entry[0] if existing_entry else None
                if music_link and existing_did and not is_placeholder_donor(user):
                    await self.broadcast(
                        {
                            "type": "media_request",
                            "user": user,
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
                        "user": user,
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
            link = data.get("link") or data.get("musicLink") or ""
            title = data.get("title") or "YouTube Track"
            yt_id = data.get("videoId") or extract_youtube_id(link)
            self.current_donation_id = data.get("donationId") or data.get("id")

            donor = extract_real_donor(data)
            amount_str = str(data.get("amount") or "").strip()
            message_str = str(data.get("message") or "").strip()

            if yt_id:
                cached = self._lookup_music_donation(yt_id, self.current_donation_id)
                if cached:
                    if not donor:
                        donor = cached.get("user", "")
                    if not amount_str:
                        amount_str = cached.get("amount", "")
                    if not message_str:
                        message_str = cached.get("message", "")

                if not donor:
                    try:
                        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=2)) as session:
                            async with session.get(MUSIC_CURRENT_API, headers=self.headers) as resp:
                                if resp.status == 200:
                                    cur = await resp.json()
                                    donor = extract_real_donor(cur)
                    except Exception:
                        pass

                if self.current_donation_id:
                    self._active_music_by_yt[yt_id] = (str(self.current_donation_id), time.monotonic())

                log.info(
                    "donatex: ReceiveNewSong: %s (%s) by %s [donationId: %s]",
                    title,
                    yt_id,
                    donor or "viewer",
                    self.current_donation_id,
                )
                req_payload = {
                    "type": "media_request",
                    "user": donor or "viewer",
                    "title": title,
                    "youtubeId": yt_id,
                    "link": link,
                    "source": "donatex",
                    "donationId": self.current_donation_id,
                }
                if amount_str:
                    req_payload["amount"] = amount_str
                if message_str:
                    req_payload["message"] = message_str
                await self.broadcast(req_payload)

        elif target in ("SongSkipped", "SkipSong", "PlayNextSong"):
            log.info("donatex: music skipped by server dashboard (%s)", target)
            donation_id = self.current_donation_id
            self.current_donation_id = None
            await self.broadcast(
                {
                    "type": "media_control",
                    "action": "skip",
                    "origin": "donatex_server",
                    "requestId": donation_id,
                    "donationId": donation_id or "",
                }
            )

    async def run(self) -> None:
        await asyncio.gather(
            self.run_donations_hub(),
            self.run_music_hub(),
        )


active_adapter = None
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
    if rt is not None:
        rt.connected = False
        rt.error = None
    else:
        is_connected = False
        last_error = None

    token = config.get("token") or config.get("api_key") or ""
    token = token.strip()
    if not token:
        log.warning("donatex: token is empty in config, adapter disabled")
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
