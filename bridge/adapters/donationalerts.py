import asyncio
import json
import logging
import os
import secrets
import time
from pathlib import Path
from urllib.parse import urlencode

import aiohttp
import websockets

log = logging.getLogger("bridge.donationalerts")

USER_API = "https://www.donationalerts.com/api/v1/user/oauth"
SUBSCRIBE_API = "https://www.donationalerts.com/api/v1/centrifuge/subscribe"
TOKEN_API = "https://www.donationalerts.com/oauth/token"
WS_URL = "wss://centrifugo.donationalerts.com/connection/websocket"

TOKEN_FILE = Path(__file__).parent.parent / ".da_token.json"

_OAUTH_STATE_TTL = 900.0  # 15 minutes
_OAUTH_STATES: dict[str, float] = {}


def create_oauth_state() -> str:
    """Create and store a short-lived CSRF state nonce for DonationAlerts OAuth."""
    now = time.monotonic()
    for key, exp in list(_OAUTH_STATES.items()):
        if exp <= now:
            _OAUTH_STATES.pop(key, None)
    state = secrets.token_urlsafe(24)
    _OAUTH_STATES[state] = now + _OAUTH_STATE_TTL
    return state


def consume_oauth_state(state: str) -> bool:
    """Validate and consume a DonationAlerts OAuth CSRF state nonce."""
    if not state:
        return False
    now = time.monotonic()
    for key, exp in list(_OAUTH_STATES.items()):
        if exp <= now:
            _OAUTH_STATES.pop(key, None)
    exp = _OAUTH_STATES.pop(state, None)
    return exp is not None and exp > now


def _write_token_file(path: Path, data: dict) -> None:
    """Write token JSON with restricted file permissions (owner-only)."""
    content = json.dumps(data, ensure_ascii=False)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0)
    fd = os.open(str(path), flags, 0o600)
    try:
        os.write(fd, content.encode("utf-8"))
    finally:
        os.close(fd)
    os.chmod(path, 0o600)


def normalize_donation(data: dict) -> dict:
    username = data.get("username") or data.get("name") or "anonymous"
    amount = data.get("amount") or data.get("amount_formatted") or ""
    currency = data.get("currency", "")
    message = (data.get("message") or "").strip()
    msg_type = (data.get("message_type") or "").strip().lower()
    amount_str = f"{amount} {currency}".strip()
    body = f"{username} · {amount_str}".strip(" ·")

    voice_url = data.get("audio_url") or data.get("voice_url")
    if not voice_url and msg_type == "audio" and message.startswith("http"):
        voice_url = message

    res = {
        "type": "alert",
        "kind": "donate",
        "user": username,
        "amount": amount_str,
        "message": message if msg_type != "audio" else "(Голосовое сообщение)",
        "body": body,
        "isTest": bool(data.get("isTest") or data.get("is_test")),
    }
    if voice_url:
        res["voiceUrl"] = voice_url
        log.info("donationalerts: donation includes audio: %s", voice_url)
    return res


async def exchange_da_code(client_id: str, client_secret: str, redirect_uri: str, code: str) -> dict:
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
        data = {
            "grant_type": "authorization_code",
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": redirect_uri,
            "code": code,
        }
        async with session.post(TOKEN_API, data=data) as resp:
            text = await resp.text()
            if resp.status != 200:
                log.error("DonationAlerts token exchange failed (HTTP %s): %s", resp.status, text)
                raise ValueError(f"DonationAlerts error ({resp.status}): {text}")
            tokens = json.loads(text)
            _write_token_file(TOKEN_FILE, tokens)
            log.info("donationalerts tokens saved to %s", TOKEN_FILE)
            return tokens


async def refresh_da_token(client_id: str, client_secret: str, refresh_token: str) -> dict:
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
        data = {
            "grant_type": "refresh_token",
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "scope": "oauth-user-show oauth-donation-subscribe",
        }
        async with session.post(TOKEN_API, data=data) as resp:
            resp.raise_for_status()
            tokens = await resp.json()
            _write_token_file(TOKEN_FILE, tokens)
            log.info("donationalerts tokens refreshed and saved")
            return tokens


class DonationAlertsAdapter:
    def __init__(self, token: str, broadcast, runtime_state=None):
        self.token = token.strip()
        self.broadcast = broadcast
        self.runtime_state = runtime_state
        self.channel = None

    async def get_user_info(self) -> tuple[int, str]:
        headers = {"Authorization": f"Bearer {self.token}"}
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
            async with session.get(USER_API, headers=headers) as resp:
                if resp.status == 401:
                    raise ValueError("DonationAlerts access token is invalid or expired (HTTP 401)")
                resp.raise_for_status()
                data = await resp.json()

        user_data = data.get("data", {})
        user_id = user_data.get("id")
        socket_token = user_data.get("socket_connection_token") or self.token
        if not user_id:
            raise ValueError(f"Could not get user ID from DonationAlerts API: {data}")
        return user_id, socket_token

    async def run(self) -> None:
        global is_connected, last_error
        user_id, socket_token = await self.get_user_info()
        self.channel = f"$alerts:donation_{user_id}"
        log.info("donationalerts authenticated (user_id: %s, channel: %s)", user_id, self.channel)

        async with websockets.connect(WS_URL) as ws:
            # 1. Connect to Centrifugo with socket_connection_token
            await ws.send(
                json.dumps(
                    {
                        "params": {"token": socket_token},
                        "id": 1,
                    }
                )
            )

            client = None
            for _ in range(5):
                raw = await ws.recv()
                reply = json.loads(raw)
                result = reply.get("result") or reply.get("data")
                if isinstance(result, dict) and "client" in result:
                    client = result["client"]
                    break

            if not client:
                raise ValueError("Could not get Centrifugo client ID from handshake response")

            if self.runtime_state is not None:
                self.runtime_state.connected = True
                self.runtime_state.error = None
            else:
                is_connected = True
                last_error = None
            log.info("donationalerts centrifugo connected (client: %s)", client)

            # 2. Subscribe to user channel via REST API
            await self._subscribe_channel(ws, client)

            # 3. Listen to incoming events
            async for raw in ws:
                try:
                    msg = json.loads(raw)
                    await self._handle(msg)
                except Exception as e:
                    log.warning("error parsing donationalerts message: %s", e)

    async def _subscribe_channel(self, ws, client: str) -> None:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
            async with session.post(
                SUBSCRIBE_API,
                headers={"Authorization": f"Bearer {self.token}"},
                json={"client": client, "channels": [self.channel]},
            ) as resp:
                resp.raise_for_status()
                payload = await resp.json()

        channels = payload.get("channels", [])
        for ch in channels:
            await ws.send(
                json.dumps(
                    {
                        "params": {
                            "channel": ch["channel"],
                            "token": ch["token"],
                        },
                        "method": 1,
                        "id": 2,
                    }
                )
            )
            log.info("donationalerts subscribed to %s", ch["channel"])

    async def _handle(self, message: dict) -> None:
        data_container = (
            (message.get("result") or {}).get("data")
            or (message.get("push") or {}).get("data")
            or message.get("data")
        )
        if not data_container:
            return

        if isinstance(data_container, str):
            try:
                data_container = json.loads(data_container)
            except Exception:
                pass

        if not isinstance(data_container, dict):
            return

        donation = data_container.get("data") or data_container
        if isinstance(donation, str):
            try:
                donation = json.loads(donation)
            except Exception:
                pass

        if not isinstance(donation, dict) or not (
            donation.get("amount") or donation.get("username") or donation.get("name")
        ):
            return

        log.info("donationalerts donation received from %s", donation.get("username") or donation.get("name"))
        await self.broadcast(normalize_donation(donation))


active_adapter = None
is_connected: bool = False
last_error: str | None = None


def get_status() -> dict:
    return {
        "connected": is_connected,
        "error": last_error,
    }


async def skip_donation() -> bool:
    if active_adapter:
        log.info("donationalerts: alert skip processed")
        return True
    return False


async def run(config: dict, broadcast) -> None:
    global active_adapter, is_connected, last_error
    rt = config.get("_runtime_state")

    def _set_state(connected: bool, error: str | None = None) -> None:
        global is_connected, last_error
        if rt is not None:
            rt.connected = connected
            rt.error = error
        else:
            is_connected = connected
            last_error = error

    _set_state(False, None)
    static_token = config.get("access_token", "").strip()
    client_id = str(config.get("client_id", "")).strip()
    client_secret = str(config.get("client_secret", "")).strip()

    # Detect if user pasted 40-char client_secret into access_token field:
    if not client_secret and len(static_token) == 40 and not static_token.startswith("eyJ"):
        client_secret = static_token
        static_token = ""

    server_host = str(config.get("_server_host", "127.0.0.1")).strip().strip("[]") or "localhost"
    if server_host in ("127.0.0.1", "0.0.0.0", "::", "::1"):
        server_host = "localhost"
    server_port = int(config.get("_server_port", 8787))
    redirect_uri = f"http://{server_host}:{server_port}/api/da/callback"
    browser_opened = False
    refreshed_token = ""
    token_file_mtime = 0.0

    try:
        while True:
            try:
                # Prefer TOKEN_FILE when present/updated (so /api/da/callback takes effect immediately),
                # while honoring in-memory refreshed tokens until TOKEN_FILE changes on disk.
                current_token = ""
                if TOKEN_FILE.exists():
                    try:
                        cur_mtime = TOKEN_FILE.stat().st_mtime
                        if refreshed_token and cur_mtime <= token_file_mtime:
                            current_token = refreshed_token
                        else:
                            with open(TOKEN_FILE, encoding="utf-8") as f:
                                cached = json.load(f)
                                current_token = cached.get("access_token", "")
                            token_file_mtime = cur_mtime
                            refreshed_token = ""
                    except Exception:
                        pass
                if not current_token:
                    current_token = refreshed_token or static_token

                if not current_token:
                    if client_id and client_secret:
                        if not browser_opened:
                            state = create_oauth_state()
                            query = urlencode(
                                {
                                    "client_id": client_id,
                                    "redirect_uri": redirect_uri,
                                    "response_type": "code",
                                    "scope": "oauth-user-show oauth-donation-subscribe",
                                    "state": state,
                                }
                            )
                            auth_url = f"https://www.donationalerts.com/oauth/authorize?{query}"
                            log.warning(
                                "\n========================================================================\n"
                                "[!] DonationAlerts требует подтверждения авторизации!\n"
                                "    Открой эту ссылку в браузере:\n"
                                "    %s\n"
                                "========================================================================",
                                auth_url,
                            )
                            browser_opened = True
                            try:
                                import webbrowser

                                await asyncio.to_thread(webbrowser.open, auth_url)
                            except Exception:
                                pass
                    else:
                        log.warning(
                            "donationalerts: укажите client_id и client_secret (или access_token) в config.toml"
                        )
                    await asyncio.sleep(15)
                    continue

                browser_opened = False
                adapter = DonationAlertsAdapter(current_token, broadcast)
                if rt is not None:
                    adapter.runtime_state = rt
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

                log.warning("donationalerts connection closed cleanly, reconnecting in 10s...")
                await asyncio.sleep(10)

            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # Handle token expiry by attempting refresh
                if "401" in str(exc) and client_id and client_secret and TOKEN_FILE.exists():
                    try:
                        with open(TOKEN_FILE, encoding="utf-8") as f:
                            cached = json.load(f)
                        ref = cached.get("refresh_token")
                        if ref:
                            log.info("donationalerts: refreshing expired access token...")
                            refreshed = await refresh_da_token(client_id, client_secret, ref)
                            refreshed_token = refreshed.get("access_token", "")
                            if TOKEN_FILE.exists():
                                try:
                                    token_file_mtime = TOKEN_FILE.stat().st_mtime
                                except OSError:
                                    pass
                            continue
                    except Exception as ref_err:
                        log.warning("donationalerts: could not refresh token: %s", ref_err)
                        TOKEN_FILE.unlink(missing_ok=True)
                        refreshed_token = ""

                _set_state(False, str(exc))
                log.warning("donationalerts connection error (%s), retrying in 10s...", exc)
                await asyncio.sleep(10)
    finally:
        if rt is not None:
            rt.instance = None
            rt.connected = False
        else:
            active_adapter = None
            is_connected = False
