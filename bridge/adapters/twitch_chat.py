import asyncio
import logging
import random
import re
import sys
import time
from dataclasses import dataclass

import aiohttp
import websockets

from adapters.base import ExponentialBackoff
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
    session: aiohttp.ClientSession | None = None,
    token_cache: dict | None = None,
) -> dict:
    cached_badge_map = get_cached_badges()

    if not client_id or not client_secret:
        return cached_badge_map

    owns_session = session is None
    if owns_session:
        session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8))
    try:
        app_token = None
        now = time.monotonic()
        if token_cache is not None:
            if token_cache.get("token") and token_cache.get("expires_at", 0.0) > now + 60.0:
                app_token = token_cache["token"]

        if not app_token:
            # POST body, not URL params — per OWASP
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
                tok_data = await r.json()
                app_token = tok_data.get("access_token")
                if token_cache is not None and app_token:
                    ttl = float(tok_data.get("expires_in") or 3600)
                    token_cache["token"] = app_token
                    token_cache["expires_at"] = now + ttl

        if not app_token:
            return cached_badge_map

        headers = {"Client-Id": client_id, "Authorization": f"Bearer {app_token}"}
        fetched: dict[str, str] = {}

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

        if room_id and str(room_id).isdigit():
            async with session.get(
                "https://api.twitch.tv/helix/chat/badges",
                params={"broadcaster_id": str(room_id)},
                headers=headers,
            ) as r:
                if r.status == 200:
                    chan_data = await r.json()
                    chan_badges: dict[str, str] = {}
                    for b in chan_data.get("data", []):
                        set_id = b.get("set_id")
                        for v in b.get("versions", []):
                            v_id = v.get("id")
                            img_url = (
                                v.get("image_url_2x") or v.get("image_url_1x") or v.get("image_url_4x")
                            )
                            if set_id and v_id and img_url:
                                chan_badges[f"{set_id}/{v_id}"] = img_url
                    log.info("loaded %d channel badges for room %s", len(chan_badges), room_id)
                    if fetched:
                        base_map = update_cached_badges(fetched)
                        return {**base_map, **chan_badges}
                    return {**cached_badge_map, **chan_badges}

        if fetched:
            return update_cached_badges(fetched)
    except Exception as e:
        log.debug("could not fetch Twitch badges from Helix: %s", e)
    finally:
        if owns_session and session is not None:
            await session.close()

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
_CTCP_ACTION_RE = re.compile(r"^\x01ACTION (.*)\x01$")


def unescape_ircv3_tag(value: str) -> str:
    """Single-pass IRCv3 tag value unescaping (avoids double-unescaping \\s)."""
    return _IRCV3_UNESCAPE_RE.sub(lambda m: _IRCV3_UNESCAPE_MAP[m.group(1)], value)


@dataclass
class IRCMessage:
    tags: dict[str, str]
    prefix: str
    command: str
    params: list[str]
    trailing: str


def parse_irc_frame(line: str) -> IRCMessage | None:
    """Parse a raw RFC-1459 / IRCv3 line into structured components."""
    raw = line.rstrip("\r\n")
    if not raw:
        return None
    tags: dict[str, str] = {}
    rest = raw
    if rest.startswith("@"):
        parts = rest[1:].split(" ", 1)
        if len(parts) < 2:
            return None
        tag_str, rest = parts
        for pair in tag_str.split(";"):
            if "=" in pair:
                k, v = pair.split("=", 1)
                tags[k] = unescape_ircv3_tag(v)
            elif pair:
                tags[pair] = ""

    prefix = ""
    if rest.startswith(":"):
        parts = rest[1:].split(" ", 1)
        if len(parts) < 2:
            return None
        prefix, rest = parts

    trailing = ""
    if " :" in rest:
        rest, trailing = rest.split(" :", 1)

    tokens = rest.split()
    if not tokens:
        return None
    return IRCMessage(
        tags=tags,
        prefix=prefix,
        command=tokens[0].upper(),
        params=tokens[1:],
        trailing=trailing,
    )


def parse_irc_message(line: str, channel: str) -> dict | None:
    frame = parse_irc_frame(line)
    if frame is None:
        return None

    target_channel = f"#{channel.lstrip('#').lower()}"
    cmd = frame.command
    tags = frame.tags

    # 1. Server RECONNECT notice
    if cmd == "RECONNECT":
        return {"type": "_irc_reconnect"}

    # 2. ROOMSTATE carries authoritative room-id
    if cmd == "ROOMSTATE":
        if frame.params and frame.params[0].lower() == target_channel:
            rid = tags.get("room-id", "")
            if rid.isdigit():
                return {"type": "_roomstate", "roomId": rid}
        return None

    # 3. Moderation: CLEARCHAT (full clear or user timeout/ban)
    if cmd == "CLEARCHAT":
        if not frame.params or frame.params[0].lower() != target_channel:
            return None
        banned_user = frame.trailing.strip()
        if banned_user:
            return {"type": "chat_delete_user", "user": banned_user}
        return {"type": "chat_clear"}

    # 4. Moderation: CLEARMSG (single message deletion)
    if cmd == "CLEARMSG":
        if not frame.params or frame.params[0].lower() != target_channel:
            return None
        target_msg_id = tags.get("target-msg-id", "").strip()
        if target_msg_id:
            return {"type": "chat_delete", "msgId": target_msg_id}
        return None

    # 5. Standard Chat PRIVMSG
    if cmd == "PRIVMSG":
        if not frame.params or frame.params[0].lower() != target_channel:
            return None
        text = frame.trailing
        is_action = False
        action_match = _CTCP_ACTION_RE.match(text)
        if action_match:
            text = action_match.group(1)
            is_action = True

        nick = frame.prefix.split("!")[0]
        user = tags.get("display-name") or nick
        color = tags.get("color") or None
        twitch_emotes = parse_emotes(tags.get("emotes"))
        badges = parse_badges(tags.get("badges"))

        subtype = "message"
        custom_reward_id = tags.get("custom-reward-id")
        if custom_reward_id:
            subtype = "reward"

        msg_data: dict = {
            "type": "chat",
            "subtype": subtype,
            "user": user,
            "text": text,
            "color": color,
            "emotes": twitch_emotes,
            "badges": badges,
        }
        msg_id = tags.get("id", "").strip()
        if msg_id:
            msg_data["msgId"] = msg_id
        if is_action:
            msg_data["isAction"] = True
        if custom_reward_id:
            msg_data["customRewardId"] = custom_reward_id
        return msg_data

    # 6. Announcement via USERNOTICE
    if cmd == "USERNOTICE":
        if not frame.params or frame.params[0].lower() != target_channel:
            return None
        msg_id = tags.get("msg-id", "").lower()
        if msg_id == "announcement":
            nick = frame.prefix.split("!")[0] if "!" in frame.prefix else tags.get("login", "")
            user = tags.get("display-name") or nick or "announcement"
            color = tags.get("color") or None
            announcement_color = tags.get("msg-param-color", "PRIMARY").upper()
            twitch_emotes = parse_emotes(tags.get("emotes"))
            badges = parse_badges(tags.get("badges"))

            payload = {
                "type": "chat",
                "subtype": "announcement",
                "user": user,
                "text": frame.trailing,
                "color": color,
                "announcementColor": announcement_color,
                "emotes": twitch_emotes,
                "badges": badges,
            }
            irc_id = tags.get("id", "").strip()
            if irc_id:
                payload["msgId"] = irc_id
            return payload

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
    is_adapter_connected = config.get("_is_adapter_connected")
    has_capability = config.get("_has_capability")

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
        _set_state(False, "Channel is not specified")
        log.warning("twitch_chat: channel is not specified in config, chat listener disabled")
        return

    source = config.get("seven_tv_source", "direct")
    mirror = config.get("seven_tv_mirror", "https://enhanced.jeetbot.cc")
    client_id = str(config.get("client_id", "") or "").strip()
    client_secret = str(config.get("client_secret", "") or "").strip()

    token_cache: dict = {}
    global_badges_loaded = False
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

    def _should_dedup_redemption() -> bool:
        if callable(has_capability):
            return bool(has_capability("twitch", "redemption"))
        if callable(is_adapter_connected):
            return bool(is_adapter_connected("twitch"))
        for mod_name in ("adapters.twitch", "bridge.adapters.twitch"):
            mod = sys.modules.get(mod_name)
            if mod is not None and getattr(mod, "is_connected", False):
                return True
        return False

    backoff = ExponentialBackoff(initial=2.0, maximum=45.0)
    http_session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10))

    async def broadcast_badges_and_7tv(room_id: str) -> None:
        nonlocal global_badges_loaded
        badges = await fetch_all_twitch_badges(
            client_id,
            client_secret,
            room_id,
            include_global=not global_badges_loaded,
            session=http_session,
            token_cache=token_cache,
        )
        global_badges_loaded = True
        await broadcast({"type": "twitch_badges", "badges": badges})
        emotes, cdn_base = await fetch_7tv_emotes(
            room_id, source=source, mirror=mirror, network_service=network_service
        )
        # Always broadcast 7TV emote map (even empty) so stale emotes from a previous channel are cleared
        await broadcast(
            {
                "type": "7tv_emotes",
                "channel": channel,
                "roomId": room_id,
                "cdnBase": cdn_base,
                "emotes": emotes,
            }
        )

    try:
        # Initial global badge load (never blocks chat forever if offline)
        initial_badges = await fetch_all_twitch_badges(
            client_id,
            client_secret,
            include_global=True,
            session=http_session,
            token_cache=token_cache,
        )
        global_badges_loaded = bool(initial_badges and len(initial_badges) > len(SEED_BADGES))
        await broadcast({"type": "twitch_badges", "badges": initial_badges})

        while True:
            connected_at = 0.0
            try:
                nick = f"justinfan{random.randint(10000, 99999)}"
                log.info("connecting to Twitch IRC chat for #%s...", channel)
                async with websockets.connect(IRC_WS_URL, ping_interval=20, ping_timeout=20) as ws:
                    await ws.send("CAP REQ :twitch.tv/tags twitch.tv/commands")
                    await ws.send(f"PASS oauth:{nick}")
                    await ws.send(f"NICK {nick}")
                    await ws.send(f"JOIN #{channel}")
                    _set_state(True, None)
                    connected_at = time.monotonic()
                    log.info("connected and listening to #%s chat", channel)

                    room_id_fetched = False
                    async for raw in ws:
                        for line in raw.splitlines():
                            if not line:
                                continue
                            if line.startswith("PING"):
                                await ws.send("PONG" + line[4:])
                                continue
                            msg = parse_irc_message(line, channel)
                            if not msg:
                                continue
                            m_type = msg.get("type")
                            if m_type == "_irc_reconnect":
                                log.info("twitch_chat: received RECONNECT from server")
                                return_to_reconnect = True
                                break
                            if m_type == "_roomstate":
                                if not room_id_fetched:
                                    room_id_fetched = True
                                    _spawn(broadcast_badges_and_7tv(msg["roomId"]))
                                continue
                            # Deduplicate Channel Points redemptions only when EventSub listens to redemptions
                            if msg.get("customRewardId") and _should_dedup_redemption():
                                continue
                            await broadcast(msg)
                        else:
                            return_to_reconnect = False
                        if return_to_reconnect:
                            break

                backoff.reset()
                _set_state(False, None)
                log.warning("twitch_chat connection closed, reconnecting in 2s...")
                await asyncio.sleep(2)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if connected_at and (time.monotonic() - connected_at) > 30.0:
                    backoff.reset()
                delay = backoff.next_delay()
                _set_state(False, str(exc))
                log.warning("twitch_chat connection dropped (%s), reconnecting in %.1fs...", exc, delay)
                await asyncio.sleep(delay)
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
        await http_session.close()
