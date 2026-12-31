import asyncio
import json
import logging
import secrets
import time
from collections import OrderedDict
from pathlib import Path
from urllib.parse import urlencode

import aiohttp
import websockets

from adapters.base import ExponentialBackoff
from core.net_guard import is_safe_http_url
from services.file_service import atomic_write_text

log = logging.getLogger("bridge.donationalerts")

USER_API = "https://www.donationalerts.com/api/v1/user/oauth"
SUBSCRIBE_API = "https://www.donationalerts.com/api/v1/centrifuge/subscribe"
TOKEN_API = "https://www.donationalerts.com/oauth/token"
WS_URL = "wss://centrifugo.donationalerts.com/connection/websocket"

TOKEN_FILE = Path(__file__).parent.parent / ".da_token.json"

_OAUTH_STATE_TTL = 900.0  # 15 minutes
_MAX_OAUTH_STATES = 64
_OAUTH_STATES: OrderedDict[str, float] = OrderedDict()
_TOKEN_UPDATED_EVENTS: set[asyncio.Event] = set()


class TokenRevokedError(ValueError):
    """Raised only when DonationAlerts explicitly rejects a refresh token (HTTP 400/401)."""


def build_da_redirect_uri(config: dict) -> str:
    """Build canonical DonationAlerts OAuth callback URI from server config."""
    server_cfg = config.get("server", {})
    host = str(server_cfg.get("host", "127.0.0.1")).strip().strip("[]") or "localhost"
    if host in ("127.0.0.1", "0.0.0.0", "::", "::1"):
        host = "localhost"
    port = int(server_cfg.get("port", 8787))
    return f"http://{host}:{port}/api/da/callback"


def resolve_da_credentials(da_cfg: dict) -> tuple[str, str, str]:
    """Return ``(client_id, client_secret, manual_access_token)`` with legacy 40-char secret detection."""
    client_id = str(da_cfg.get("client_id", "") or "").strip()
    client_secret = str(da_cfg.get("client_secret", "") or "").strip()
    access_token = str(da_cfg.get("access_token", "") or "").strip()
    if not client_secret and len(access_token) == 40 and not access_token.startswith("eyJ"):
        client_secret = access_token
        access_token = ""
    return client_id, client_secret, access_token


def notify_token_updated() -> None:
    """Wake up any running DonationAlerts adapter waiting on OAuth callback completion."""
    for evt in list(_TOKEN_UPDATED_EVENTS):
        evt.set()


def create_oauth_state() -> str:
    """Create and store a short-lived bounded CSRF state nonce for DonationAlerts OAuth."""
    now = time.monotonic()
    for key, exp in list(_OAUTH_STATES.items()):
        if exp <= now:
            _OAUTH_STATES.pop(key, None)
    while len(_OAUTH_STATES) >= _MAX_OAUTH_STATES:
        _OAUTH_STATES.popitem(last=False)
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
    """Atomically write token JSON with restricted owner-only permissions."""
    content = json.dumps(data, ensure_ascii=False)
    atomic_write_text(path, content, mode=0o600)


def normalize_donation(data: dict) -> dict:
    username = data.get("username") or data.get("name") or "anonymous"
    raw_amount = data.get("amount")
    if raw_amount is None or raw_amount == "":
        raw_amount = data.get("amount_formatted")
    amount = "" if raw_amount is None else raw_amount
    currency = str(data.get("currency", "") or "")
    raw_msg = data.get("message")
    message = str(raw_msg).strip() if isinstance(raw_msg, str) else ""
    msg_type = str(data.get("message_type") or "").strip().lower()
    amount_str = f"{amount} {currency}".strip()
    body = f"{username} · {amount_str}".strip(" ·")

    voice_url = data.get("audio_url") or data.get("voice_url")
    if not voice_url and msg_type == "audio" and is_safe_http_url(message):
        voice_url = message
    if voice_url and not is_safe_http_url(str(voice_url)):
        voice_url = None

    res: dict = {
        "type": "alert",
        "kind": "donate",
        "user": str(username),
        "amount": amount_str,
        "message": message if msg_type != "audio" else "(Голосовое сообщение)",
        "body": body,
        "isTest": bool(data.get("isTest") or data.get("is_test")),
    }
    if data.get("id") is not None:
        res["donationId"] = str(data["id"])
    if voice_url:
        res["voiceUrl"] = str(voice_url)
        log.info("donationalerts: donation includes audio: %s", voice_url)
    return res


async def exchange_da_code(
    client_id: str,
    client_secret: str,
    redirect_uri: str,
    code: str,
    token_file: Path | None = None,
) -> dict:
    target = token_file or TOKEN_FILE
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
            await asyncio.to_thread(_write_token_file, target, tokens)
            log.info("donationalerts tokens saved to %s", target)
            notify_token_updated()
            return tokens


async def refresh_da_token(
    client_id: str,
    client_secret: str,
    refresh_token: str,
    token_file: Path | None = None,
    session: aiohttp.ClientSession | None = None,
) -> dict:
    target = token_file or TOKEN_FILE
    owns_session = session is None
    if owns_session:
        session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10))
    try:
        data = {
            "grant_type": "refresh_token",
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "scope": "oauth-user-show oauth-donation-subscribe",
        }
        async with session.post(TOKEN_API, data=data) as resp:
            if resp.status in (400, 401):
                body = await resp.text()
                raise TokenRevokedError(f"DonationAlerts refresh rejected (HTTP {resp.status}): {body[:200]}")
            resp.raise_for_status()
            tokens = await resp.json()
            if not isinstance(tokens, dict) or not tokens.get("access_token"):
                raise ValueError("DonationAlerts refresh response missing access_token")
            # Preserve existing refresh_token if the provider did not rotate it
            tokens.setdefault("refresh_token", refresh_token)
            await asyncio.to_thread(_write_token_file, target, tokens)
            log.info("donationalerts tokens refreshed and saved")
            return tokens
    finally:
        if owns_session and session is not None:
            await session.close()


class _UnauthorizedError(Exception):
    """Raised on HTTP 401 from DonationAlerts REST endpoints."""


class DonationAlertsAdapter:
    _MAX_SEEN_IDS = 256

    def __init__(
        self,
        token: str,
        broadcast,
        runtime_state=None,
        http_session: aiohttp.ClientSession | None = None,
    ):
        self.token = token.strip()
        self.broadcast = broadcast
        self.runtime_state = runtime_state
        self.http_session = http_session
        self.channel: str | None = None
        self._seen_ids: OrderedDict[str, None] = OrderedDict()

    async def _get_session(self) -> tuple[aiohttp.ClientSession, bool]:
        if self.http_session is not None and not self.http_session.closed:
            return self.http_session, False
        return aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)), True

    async def get_user_info(self) -> tuple[int, str]:
        headers = {"Authorization": f"Bearer {self.token}"}
        session, owns = await self._get_session()
        try:
            async with session.get(USER_API, headers=headers) as resp:
                if resp.status == 401:
                    raise _UnauthorizedError("DonationAlerts access token is invalid or expired (HTTP 401)")
                resp.raise_for_status()
                data = await resp.json()
        finally:
            if owns:
                await session.close()

        user_data = data.get("data", {}) if isinstance(data, dict) else {}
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

        async with websockets.connect(WS_URL, ping_interval=25, ping_timeout=20) as ws:
            # 1. Connect to Centrifugo with socket_connection_token
            await ws.send(json.dumps({"params": {"token": socket_token}, "id": 1}))

            client = None
            for _ in range(5):
                raw = await asyncio.wait_for(ws.recv(), timeout=15.0)
                for line in str(raw).splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    reply = json.loads(line)
                    if isinstance(reply, dict) and reply.get("error"):
                        raise ValueError(f"Centrifugo handshake error: {reply['error']}")
                    result = reply.get("result") or reply.get("data") if isinstance(reply, dict) else None
                    if isinstance(result, dict) and "client" in result:
                        client = result["client"]
                        break
                if client:
                    break

            if not client:
                raise ValueError("Could not get Centrifugo client ID from handshake response")

            # 2. Subscribe to user channel via REST API BEFORE marking connected
            await self._subscribe_channel(ws, client)

            if self.runtime_state is not None:
                self.runtime_state.connected = True
                self.runtime_state.error = None
            else:
                is_connected = True
                last_error = None
            log.info("donationalerts centrifugo connected (client: %s)", client)

            # 3. Listen to incoming NDJSON frames
            async for raw in ws:
                for line in str(raw).splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        msg = json.loads(line)
                        if not isinstance(msg, dict):
                            continue
                        # Reply to Centrifugo server pings
                        if msg == {} or ("ping" in msg and len(msg) == 1):
                            await ws.send("{}")
                            continue
                        if msg.get("id") == 2 and msg.get("error"):
                            raise ValueError(f"Centrifugo subscribe failed: {msg['error']}")
                        await self._handle(msg)
                    except ValueError:
                        raise
                    except Exception as e:
                        log.warning("error parsing donationalerts message: %s", e)

    async def _subscribe_channel(self, ws, client: str) -> None:
        session, owns = await self._get_session()
        try:
            async with session.post(
                SUBSCRIBE_API,
                headers={"Authorization": f"Bearer {self.token}"},
                json={"client": client, "channels": [self.channel]},
            ) as resp:
                if resp.status == 401:
                    raise _UnauthorizedError("DonationAlerts subscribe unauthorized (HTTP 401)")
                resp.raise_for_status()
                payload = await resp.json()
        finally:
            if owns:
                await session.close()

        channels = payload.get("channels", []) if isinstance(payload, dict) else []
        if not channels:
            raise ValueError("DonationAlerts subscribe API returned no channels")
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

    def _is_duplicate(self, donation: dict) -> bool:
        raw_id = donation.get("id")
        if raw_id is None or raw_id == "":
            return False
        did = str(raw_id)
        if did in self._seen_ids:
            return True
        self._seen_ids[did] = None
        while len(self._seen_ids) > self._MAX_SEEN_IDS:
            self._seen_ids.popitem(last=False)
        return False

    async def _handle(self, message: dict) -> None:
        result = message.get("result")
        push = message.get("push")
        data_container = (
            (result.get("data") if isinstance(result, dict) else None)
            or (push.get("data") if isinstance(push, dict) else None)
            or message.get("data")
        )
        if not data_container:
            return

        if isinstance(data_container, str):
            try:
                data_container = json.loads(data_container)
            except Exception:
                return

        if not isinstance(data_container, dict):
            return

        donation = data_container.get("data") or data_container
        if isinstance(donation, str):
            try:
                donation = json.loads(donation)
            except Exception:
                return

        if not isinstance(donation, dict) or not (
            donation.get("amount") is not None
            or donation.get("username")
            or donation.get("name")
        ):
            return

        if self._is_duplicate(donation):
            log.debug("donationalerts: skipping duplicate donation id=%s", donation.get("id"))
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
    client_id, client_secret, static_token = resolve_da_credentials(config)

    token_file = (Path(config["_data_dir"]) / ".da_token.json") if config.get("_data_dir") else TOKEN_FILE

    redirect_cfg = {
        "server": {
            "host": config.get("_server_host", "127.0.0.1"),
            "port": config.get("_server_port", 8787),
        }
    }
    redirect_uri = build_da_redirect_uri(redirect_cfg)
    browser_opened = False
    wakeup_event = asyncio.Event()
    _TOKEN_UPDATED_EVENTS.add(wakeup_event)
    backoff = ExponentialBackoff(initial=3.0, maximum=60.0)
    immediate_refresh_used = False
    refreshed_token = ""
    token_file_mtime = 0.0
    http_session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10))

    async def _try_refresh() -> bool:
        nonlocal refreshed_token, token_file_mtime, immediate_refresh_used
        if immediate_refresh_used or not (client_id and client_secret and token_file.exists()):
            return False
        try:
            import inspect

            cached = json.loads(token_file.read_text(encoding="utf-8"))
            ref = cached.get("refresh_token") if isinstance(cached, dict) else None
            if not ref:
                return False
            log.info("donationalerts: refreshing expired access token...")
            sig = inspect.signature(refresh_da_token).parameters
            if "token_file" in sig and "session" in sig:
                refreshed = await refresh_da_token(
                    client_id, client_secret, ref, token_file=token_file, session=http_session
                )
            else:
                refreshed = await refresh_da_token(client_id, client_secret, ref)
            refreshed_token = str((refreshed or {}).get("access_token") or "").strip()
            try:
                token_file_mtime = token_file.stat().st_mtime
            except OSError:
                pass
            immediate_refresh_used = True
            return bool(refreshed_token)
        except TokenRevokedError as rev_err:
            log.warning("donationalerts: refresh token revoked, clearing file: %s", rev_err)
            token_file.unlink(missing_ok=True)
            refreshed_token = ""
            return False
        except Exception as ref_err:
            # Transient network/5xx error: KEEP token file intact!
            log.warning("donationalerts: transient refresh failure (keeping token): %s", ref_err)
            return False

    try:
        while True:
            connected_at = 0.0
            try:
                current_token = ""
                if token_file.exists():
                    try:
                        cur_mtime = token_file.stat().st_mtime
                        if refreshed_token and cur_mtime <= token_file_mtime:
                            current_token = refreshed_token
                        else:
                            cached = json.loads(token_file.read_text(encoding="utf-8"))
                            if isinstance(cached, dict):
                                current_token = str(cached.get("access_token") or "").strip()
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
                    wakeup_event.clear()
                    try:
                        await asyncio.wait_for(wakeup_event.wait(), timeout=15.0)
                    except asyncio.TimeoutError:
                        pass
                    continue

                browser_opened = False
                adapter = DonationAlertsAdapter(current_token, broadcast)
                adapter.runtime_state = rt
                adapter.http_session = http_session
                if rt is not None:
                    rt.instance = adapter
                else:
                    active_adapter = adapter
                try:
                    connected_at = time.monotonic()
                    await adapter.run()
                finally:
                    if rt is not None:
                        rt.instance = None
                        rt.connected = False
                    elif active_adapter is adapter:
                        active_adapter = None
                        is_connected = False

                immediate_refresh_used = False
                if connected_at and (time.monotonic() - connected_at) > 30.0:
                    backoff.reset()
                delay = backoff.next_delay()
                log.warning("donationalerts connection closed, reconnecting in %.1fs...", delay)
                await asyncio.sleep(delay)

            except asyncio.CancelledError:
                raise
            except _UnauthorizedError as exc:
                if await _try_refresh():
                    continue
                immediate_refresh_used = False
                delay = backoff.next_delay()
                _set_state(False, str(exc))
                log.warning("donationalerts auth error (%s), retrying in %.1fs...", exc, delay)
                await asyncio.sleep(delay)
            except Exception as exc:
                if "401" in str(exc) and await _try_refresh():
                    continue
                if connected_at and (time.monotonic() - connected_at) > 30.0:
                    backoff.reset()
                immediate_refresh_used = False
                delay = backoff.next_delay()
                _set_state(False, str(exc))
                log.warning("donationalerts connection error (%s), retrying in %.1fs...", exc, delay)
                await asyncio.sleep(delay)
    finally:
        _TOKEN_UPDATED_EVENTS.discard(wakeup_event)
        await http_session.close()
        if rt is not None:
            rt.instance = None
            rt.connected = False
        else:
            active_adapter = None
            is_connected = False
