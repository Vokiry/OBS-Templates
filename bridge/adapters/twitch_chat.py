import asyncio
import logging
import random
import re
import sys

import aiohttp
import websockets

from services.seven_tv_service import (
    SEED_BADGES,
    fetch_7tv_channel_emotes,
    get_cached_badges,
    resolve_drisnya_media,
    update_cached_badges,
)

log = logging.getLogger("bridge.twitch_chat")

IRC_WS_URL = "wss://irc-ws.chat.twitch.tv:443"


async def fetch_7tv_emotes(
    room_id: str,
    source: str = "direct",
    mirror: str = "https://enhanced.jeetbot.cc",
    network_service=None,
) -> tuple[dict, str]:
    return await fetch_7tv_channel_emotes(
        room_id,
        source=source,
        mirror=mirror,
        network_service=network_service,
    )


MEDIA_REGEX = re.compile(
    r"(https?://(?:[a-zA-Z0-9-]+\.)*drisnya\.online/[^\s]+|https?://(?:[a-zA-Z0-9-]+\.)*tenor\.com/[^\s]+|https?://(?:[a-zA-Z0-9-]+\.)*giphy\.com/[^\s]+|https?://(?:[a-zA-Z0-9-]+\.)*imgur\.com/[^\s]+)",
    re.IGNORECASE,
)


async def fetch_all_twitch_badges(
    client_id: str = "",
    client_secret: str = "",
    room_id: str | None = None,
    *,
    include_global: bool = True,
) -> dict:
    cached_badge_map = get_cached_badges()

    if not client_id or not client_secret:
        return cached_badge_map

    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as session:
            # 1. Get Twitch App Access Token (POST body, not URL params — per OWASP)
            async with session.post(
                "https://id.twitch.tv/oauth2/token",
                data={
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "grant_type": "client_credentials",
                },
            ) as r:
                if r.status != 200:
                    return cached_badge_map
                app_token = (await r.json()).get("access_token")

            if not app_token:
                return cached_badge_map

            headers = {"Client-Id": client_id, "Authorization": f"Bearer {app_token}"}
            fetched: dict[str, str] = {}

            # 2. Fetch ALL global chat badges (only when requested, avoids duplicate download on room join)
            if include_global:
                async with session.get("https://api.twitch.tv/helix/chat/badges/global", headers=headers) as r:
                    if r.status == 200:
                        global_data = await r.json()
                        for b in global_data.get("data", []):
                            set_id = b.get("set_id")
                            for v in b.get("versions", []):
                                v_id = v.get("id")
                                img_url = v.get("image_url_2x") or v.get("image_url_1x") or v.get("image_url_4x")
                                if set_id and v_id and img_url:
                                    fetched[f"{set_id}/{v_id}"] = img_url
                        log.info("loaded %d Twitch global badge versions from Helix API", len(fetched))

            # 3. Fetch channel-specific badges if room_id is known (subscriber tiers, bits, etc.)
            if room_id:
                async with session.get(
                    f"https://api.twitch.tv/helix/chat/badges?broadcaster_id={room_id}", headers=headers
                ) as r:
                    if r.status == 200:
                        chan_data = await r.json()
                        for b in chan_data.get("data", []):
                            set_id = b.get("set_id")
                            for v in b.get("versions", []):
                                v_id = v.get("id")
                                img_url = (
                                    v.get("image_url_2x") or v.get("image_url_1x") or v.get("image_url_4x")
                                )
                                if set_id and v_id and img_url:
                                    fetched[f"{set_id}/{v_id}"] = img_url
                        log.info("loaded channel badges for room %s", room_id)

            if fetched:
                return update_cached_badges(fetched)
    except Exception as e:
        log.debug("could not fetch Twitch badges from Helix: %s", e)

    return cached_badge_map


__all__ = [
    "SEED_BADGES",
    "get_cached_badges",
    "resolve_drisnya_media",
    "fetch_7tv_emotes",
    "fetch_all_twitch_badges",
]


def parse_badges(badges_tag: str | None) -> list[dict]:
    badges = []
    if badges_tag:
        for item in badges_tag.split(","):
            if "/" in item:
                s, v = item.split("/", 1)
                badges.append({"set": s, "version": v})
    return badges


def parse_emotes(emotes_tag: str | None) -> list[dict]:
    twitch_emotes = []
    if emotes_tag:
        for group in emotes_tag.split("/"):
            if ":" in group:
                emote_id, ranges = group.split(":", 1)
                for r in ranges.split(","):
                    if "-" in r:
                        try:
                            start, end = map(int, r.split("-", 1))
                            twitch_emotes.append(
                                {
                                    "id": emote_id,
                                    "start": start,
                                    "end": end + 1,
                                    "url": f"https://static-cdn.jtvnw.net/emoticons/v2/{emote_id}/default/dark/2.0",
                                }
                            )
                        except ValueError:
                            pass
    return twitch_emotes


_IRCV3_UNESCAPE_MAP = {
    ":": ";",
    "s": " ",
    "\\": "\\",
    "r": "\r",
    "n": "\n",
}
_IRCV3_UNESCAPE_RE = re.compile(r"\\([:s\\rn])")


def unescape_ircv3_tag(value: str) -> str:
    """Single-pass IRCv3 tag value unescaping (avoids double-unescaping \\s)."""
    return _IRCV3_UNESCAPE_RE.sub(lambda m: _IRCV3_UNESCAPE_MAP[m.group(1)], value)


def parse_irc_message(line: str, channel: str) -> dict | None:
    tags = {}
    rest = line
    if line.startswith("@"):
        try:
            tag_str, rest = line[1:].split(" ", 1)
            for pair in tag_str.split(";"):
                if "=" in pair:
                    k, v = pair.split("=", 1)
                    tags[k] = unescape_ircv3_tag(v)
        except ValueError:
            rest = line

    # 1. Standard Chat PRIVMSG
    if f"PRIVMSG #{channel}" in rest:
        parts = rest.split(f"PRIVMSG #{channel} :", 1)
        if len(parts) < 2:
            return None
        text = parts[1].rstrip("\r\n")
        prefix = parts[0].strip()
        nick = prefix.split("!")[0].lstrip(":")
        user = tags.get("display-name") or nick
        color = tags.get("color") or None
        twitch_emotes = parse_emotes(tags.get("emotes"))
        badges = parse_badges(tags.get("badges"))

        subtype = "message"
        custom_reward_id = tags.get("custom-reward-id")
        if custom_reward_id:
            subtype = "reward"

        msg_data = {
            "type": "chat",
            "subtype": subtype,
            "user": user,
            "text": text,
            "color": color,
            "emotes": twitch_emotes,
            "badges": badges,
        }
        if custom_reward_id:
            msg_data["customRewardId"] = custom_reward_id
        return msg_data

    # 2. Announcement via USERNOTICE
    if f"USERNOTICE #{channel}" in rest:
        msg_id = tags.get("msg-id", "").lower()
        if msg_id == "announcement":
            parts = rest.split(f"USERNOTICE #{channel}", 1)
            after = parts[1].strip()
            text = ""
            if after.startswith(":"):
                text = after[1:].rstrip("\r\n")
            elif " :" in after:
                text = after.split(" :", 1)[1].rstrip("\r\n")

            prefix = parts[0].strip()
            nick = prefix.split("!")[0].lstrip(":") if "!" in prefix else tags.get("login", "")
            user = tags.get("display-name") or nick or "announcement"
            color = tags.get("color") or None
            announcement_color = tags.get("msg-param-color", "PRIMARY").upper()
            twitch_emotes = parse_emotes(tags.get("emotes"))
            badges = parse_badges(tags.get("badges"))

            return {
                "type": "chat",
                "subtype": "announcement",
                "user": user,
                "text": text,
                "color": color,
                "announcementColor": announcement_color,
                "emotes": twitch_emotes,
                "badges": badges,
            }

    return None


is_connected: bool = False
last_error: str | None = None


def get_status() -> dict:
    return {
        "connected": is_connected,
        "error": last_error,
    }


async def run(config: dict, broadcast) -> None:
    global is_connected, last_error
    rt = config.get("_runtime_state")
    network_service = config.get("_network_service")

    def _set_state(connected: bool, error: str | None = None) -> None:
        global is_connected, last_error
        if rt is not None:
            rt.connected = connected
            rt.error = error
        else:
            is_connected = connected
            last_error = error

    _set_state(False, None)
    channel = config.get("channel", "").strip().lstrip("#").lower()
    if not channel:
        log.warning("twitch_chat: channel is not specified in config, chat listener disabled")
        return

    source = config.get("seven_tv_source", "direct")
    mirror = config.get("seven_tv_mirror", "https://enhanced.jeetbot.cc")
    client_id = config.get("client_id", "")
    client_secret = config.get("client_secret", "")

    # Preload and broadcast all global badges once
    all_badges = await fetch_all_twitch_badges(client_id, client_secret, include_global=True)
    await broadcast({"type": "twitch_badges", "badges": all_badges})

    async def broadcast_badges_and_7tv(room_id: str):
        # Fetch only channel-specific badges on room join (global already loaded)
        badges = await fetch_all_twitch_badges(client_id, client_secret, room_id, include_global=False)
        await broadcast({"type": "twitch_badges", "badges": badges})
        emotes, cdn_base = await fetch_7tv_emotes(
            room_id, source=source, mirror=mirror, network_service=network_service
        )
        if emotes:
            await broadcast(
                {
                    "type": "7tv_emotes",
                    "channel": channel,
                    "roomId": room_id,
                    "cdnBase": cdn_base,
                    "emotes": emotes,
                }
            )

    bg_tasks: set[asyncio.Task] = set()

    def _spawn(coro) -> asyncio.Task:
        t = asyncio.create_task(coro)
        bg_tasks.add(t)

        def _done(task: asyncio.Task) -> None:
            bg_tasks.discard(task)
            if not task.cancelled():
                exc = task.exception()
                if exc:
                    log.debug("twitch_chat background task error: %s", exc)

        t.add_done_callback(_done)
        return t

    async def _resolve_and_broadcast(msg: dict, raw_url: str) -> None:
        resolved_url = await resolve_drisnya_media(raw_url, network_service=network_service)
        msg["mediaUrl"] = resolved_url
        await broadcast(msg)

    def _is_twitch_eventsub_connected() -> bool:
        for mod_name in ("adapters.twitch", "bridge.adapters.twitch"):
            mod = sys.modules.get(mod_name)
            if mod is not None and getattr(mod, "is_connected", False):
                return True
        return False

    try:
        while True:
            try:
                nick = f"justinfan{random.randint(10000, 99999)}"
                log.info("connecting to Twitch IRC chat for #%s...", channel)
                async with websockets.connect(IRC_WS_URL) as ws:
                    await ws.send("CAP REQ :twitch.tv/tags twitch.tv/commands")
                    await ws.send(f"PASS oauth:{nick}")
                    await ws.send(f"NICK {nick}")
                    await ws.send(f"JOIN #{channel}")
                    _set_state(True, None)
                    log.info("connected and listening to #%s chat", channel)

                    room_id_fetched = False
                    async for raw in ws:
                        for line in raw.splitlines():
                            if not line:
                                continue
                            if line.startswith("PING"):
                                await ws.send("PONG" + line[4:])
                                continue
                            if not room_id_fetched and "room-id=" in line:
                                for item in line.split(";"):
                                    if "room-id=" in item:
                                        try:
                                            val = item.split("room-id=")[1].split()[0]
                                            room_id_fetched = True
                                            _spawn(broadcast_badges_and_7tv(val))
                                        except Exception:
                                            pass
                                        break
                            msg = parse_irc_message(line, channel)
                            if msg:
                                # Deduplicate Channel Points redemptions when Twitch EventSub is connected
                                if msg.get("customRewardId") and _is_twitch_eventsub_connected():
                                    continue
                                m_match = MEDIA_REGEX.search(msg["text"])
                                if m_match:
                                    raw_url = m_match.group(1).rstrip('.,!?;:)"')
                                    if "drisnya.online/post/" in raw_url.lower():
                                        _spawn(_resolve_and_broadcast(msg, raw_url))
                                        continue
                                    msg["mediaUrl"] = raw_url
                                await broadcast(msg)

                _set_state(False, None)
                log.warning("twitch_chat connection closed cleanly, reconnecting in 5s...")
                await asyncio.sleep(5)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                _set_state(False, str(exc))
                log.warning("twitch_chat connection dropped (%s), reconnecting in 5s...", exc)
                await asyncio.sleep(5)
    finally:
        if rt is not None:
            rt.connected = False
        else:
            is_connected = False
        for t in list(bg_tasks):
            t.cancel()
        if bg_tasks:
            await asyncio.gather(*bg_tasks, return_exceptions=True)
        bg_tasks.clear()
