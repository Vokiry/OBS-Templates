import asyncio
import logging
import time
from pathlib import Path
from urllib.parse import urlparse

from adapters.base import ExponentialBackoff

log = logging.getLogger("bridge.twitch")


def normalize_twitch(kind: str, user: str, detail: str, *, message: str = "") -> dict:
    clean_user = str(user or "").strip()
    clean_detail = str(detail or "").strip()
    body = f"{clean_user} · {clean_detail}".strip(" ·")
    payload: dict = {"type": "alert", "kind": kind, "body": body}
    if clean_user:
        payload["user"] = clean_user
    if message:
        payload["message"] = str(message)
    return payload


def extract_sub_event(event) -> dict | None:
    """Extract channel.subscribe alert, skipping gifted subs (handled by gift_event)."""
    if getattr(event, "is_gift", False):
        return None
    raw_tier = getattr(event, "tier", "1000")
    try:
        tier = max(1, int(raw_tier) // 1000)
    except (TypeError, ValueError):
        tier = 1
    user = getattr(event, "user_name", None) or getattr(event, "user_login", None) or "Viewer"
    return normalize_twitch("sub", user, f"tier {tier}")


def extract_resub_event(event) -> dict:
    months = getattr(event, "cumulative_months", None) or getattr(event, "duration_months", None) or 1
    user = getattr(event, "user_name", None) or getattr(event, "user_login", None) or "Viewer"
    msg_obj = getattr(event, "message", None)
    msg_text = str(getattr(msg_obj, "text", "") or "").strip()
    return normalize_twitch("resub", user, f"{months} months", message=msg_text)


def extract_gift_event(event) -> dict:
    is_anon = bool(getattr(event, "is_anonymous", False))
    gifter = "anonymous" if is_anon else (getattr(event, "user_name", None) or "anonymous")
    total = getattr(event, "total", 1) or 1
    return normalize_twitch("gift", gifter, f"× {total}")


def extract_cheer_event(event) -> dict:
    is_anon = bool(getattr(event, "is_anonymous", False))
    user = "anonymous" if is_anon else (getattr(event, "user_name", None) or "anonymous")
    bits = getattr(event, "bits", 0) or 0
    msg_text = str(getattr(event, "message", "") or "").strip()
    return normalize_twitch("cheer", user, f"{bits} bits", message=msg_text)


def extract_raid_event(event) -> dict:
    raider = getattr(event, "from_broadcaster_user_name", None) or "Raider"
    viewers = getattr(event, "viewers", 0) or 0
    return normalize_twitch("raid", raider, f"{viewers} viewers")


def extract_follow_event(event) -> dict:
    user = getattr(event, "user_name", None) or getattr(event, "user_login", None) or "Follower"
    return normalize_twitch("follow", user, "")


def extract_poll_event(kind: str, event) -> dict:
    raw_choices = getattr(event, "choices", None) or []
    total_votes = sum(int(getattr(c, "votes", 0) or 0) for c in raw_choices)
    choices = []
    for c in raw_choices:
        votes = int(getattr(c, "votes", 0) or 0)
        pct = round((votes / total_votes * 100), 1) if total_votes > 0 else 0
        choices.append(
            {
                "id": getattr(c, "id", ""),
                "title": getattr(c, "title", ""),
                "votes": votes,
                "percent": pct,
            }
        )
    end_dt = getattr(event, "ends_at", None) or getattr(event, "ended_at", None)
    ends_at = end_dt.isoformat() if hasattr(end_dt, "isoformat") else (str(end_dt) if end_dt else None)
    default_status = "completed" if kind == "end" else "active"
    status = getattr(event, "status", None) or default_status
    return {
        "type": "poll",
        "action": kind,
        "id": getattr(event, "id", ""),
        "title": getattr(event, "title", ""),
        "choices": choices,
        "totalVotes": total_votes,
        "status": str(status).lower(),
        "endsAt": ends_at,
    }


def extract_prediction_event(kind: str, event) -> dict:
    raw_outcomes = getattr(event, "outcomes", None) or []
    total_points = sum(int(getattr(o, "channel_points", 0) or 0) for o in raw_outcomes)
    winning_outcome_id = getattr(event, "winning_outcome_id", None)
    outcomes = []
    for o in raw_outcomes:
        points = int(getattr(o, "channel_points", 0) or 0)
        users = int(getattr(o, "users", 0) or 0)
        pct = round((points / total_points * 100), 1) if total_points > 0 else 0
        oid = getattr(o, "id", "")
        outcomes.append(
            {
                "id": oid,
                "title": getattr(o, "title", ""),
                "color": getattr(o, "color", "blue"),
                "points": points,
                "users": users,
                "percent": pct,
                "isWinner": bool(winning_outcome_id and oid == winning_outcome_id),
            }
        )
    default_status = "locked" if kind == "lock" else ("resolved" if kind == "end" else "active")
    status = getattr(event, "status", None) or default_status
    return {
        "type": "prediction",
        "action": kind,
        "id": getattr(event, "id", ""),
        "title": getattr(event, "title", ""),
        "status": str(status).lower(),
        "outcomes": outcomes,
        "totalPoints": total_points,
        "winningOutcomeId": winning_outcome_id,
    }


def extract_redemption_event(event) -> dict:
    reward = getattr(event, "reward", None)
    reward_id = getattr(reward, "id", None) if reward else None
    reward_title = getattr(reward, "title", "Награда") if reward else "Награда"
    reward_cost = getattr(reward, "cost", 0) if reward else 0
    payload: dict = {
        "type": "chat",
        "subtype": "reward",
        "user": getattr(event, "user_name", None) or getattr(event, "user_login", None) or "Viewer",
        "rewardTitle": reward_title,
        "rewardCost": reward_cost,
        "text": getattr(event, "user_input", None) or "",
    }
    if reward_id:
        payload["rewardId"] = reward_id
    redemption_id = getattr(event, "id", None)
    if redemption_id:
        payload["redemptionId"] = redemption_id
    return payload


def _stop_eventsub_sync(eventsub) -> None:
    """Stop twitchAPI EventSubWebsocket from a worker thread (avoids blocking main event loop)."""
    if not getattr(eventsub, "_running", False):
        return
    stop_loop = asyncio.new_event_loop()
    try:
        stop_loop.run_until_complete(eventsub.stop())
    finally:
        stop_loop.close()


def _eventsub_is_dead(eventsub) -> bool:
    """Inspect real twitchAPI 4.5+ EventSubWebsocket internals for silent death."""
    if not getattr(eventsub, "_running", False):
        return True
    thread = getattr(eventsub, "_socket_thread", None)
    if thread is not None and not thread.is_alive():
        return True
    tasks = getattr(eventsub, "_tasks", None) or ()
    if tasks and any(t.done() for t in tasks):
        return True
    return False


is_connected: bool = False
last_error: str | None = None


def get_status() -> dict:
    return {
        "connected": is_connected,
        "error": last_error,
    }


def _enqueue_drop_oldest(queue: asyncio.Queue, item: dict) -> None:
    if queue.full():
        try:
            queue.get_nowait()
        except asyncio.QueueEmpty:
            pass
    try:
        queue.put_nowait(item)
    except asyncio.QueueFull:
        pass


async def run(config: dict, broadcast) -> None:
    global is_connected, last_error
    rt = config.get("_runtime_state")

    def _set_state(connected: bool, error: str | None = None) -> None:
        global is_connected, last_error
        if rt is not None:
            rt.connected = connected
            rt.error = error
            if not connected:
                rt.capabilities.clear()
        else:
            is_connected = connected
            last_error = error

    client_id = str(config.get("client_id") or "").strip()
    client_secret = str(config.get("client_secret") or "").strip()
    if not client_id or not client_secret:
        _set_state(False, "Missing Twitch client_id or client_secret")
        log.warning("twitch adapter disabled: missing client_id or client_secret")
        return

    _set_state(False, None)
    from twitchAPI.eventsub.websocket import EventSubWebsocket
    from twitchAPI.helper import first
    from twitchAPI.oauth import UserAuthenticationStorageHelper, UserAuthenticator
    from twitchAPI.twitch import Twitch
    from twitchAPI.type import AuthScope

    scopes = [
        AuthScope.BITS_READ,
        AuthScope.CHANNEL_READ_SUBSCRIPTIONS,
        AuthScope.CHANNEL_READ_POLLS,
        AuthScope.CHANNEL_READ_PREDICTIONS,
        AuthScope.CHANNEL_READ_REDEMPTIONS,
        AuthScope.MODERATOR_READ_CHATTERS,
    ]
    if config.get("include_follows"):
        scopes.append(AuthScope.MODERATOR_READ_FOLLOWERS)

    data_dir = Path(config.get("_data_dir") or Path(__file__).parent.parent)
    storage_path = data_dir / ".twitch_token.json"
    redirect_url = str(config.get("redirect_url") or "http://localhost:3000").strip() or "http://localhost:3000"
    parsed = urlparse(redirect_url)
    redirect_port = parsed.port or 3000

    async def auth_gen(tw, sc):
        log.info("Twitch authorization required. Opening %s...", redirect_url)
        auth = UserAuthenticator(
            tw,
            sc,
            force_verify=False,
            url=redirect_url,
            port=redirect_port,
        )
        try:
            return await auth.authenticate()
        finally:
            try:
                auth.stop()
            except Exception:
                pass

    main_loop = asyncio.get_running_loop()
    backoff = ExponentialBackoff(initial=3.0, maximum=60.0)

    async def _run_session() -> float:
        twitch = None
        eventsub = None
        event_queue: asyncio.Queue[dict] = asyncio.Queue(maxsize=256)
        reconnect_event = asyncio.Event()
        connected_at = 0.0

        def make_handler(kind: str, extract):
            async def handler(data):
                try:
                    payload = extract(data.event)
                    if payload is None:
                        return
                    if payload.get("type") == "alert":
                        log.info("twitch %s alert: %s", kind, payload.get("body", ""))
                    main_loop.call_soon_threadsafe(_enqueue_drop_oldest, event_queue, payload)
                except Exception:
                    log.exception("%s handler failed", kind)

            return handler

        def revocation_handler(data) -> None:
            log.warning("twitch EventSub subscription revoked: %s", data)
            main_loop.call_soon_threadsafe(reconnect_event.set)

        async def drain_events() -> None:
            while True:
                payload = await event_queue.get()
                try:
                    await broadcast(payload)
                except Exception:
                    log.exception("failed to broadcast twitch event")

        drain_task = asyncio.create_task(drain_events())
        stats_task: asyncio.Task | None = None
        try:
            twitch = await Twitch(client_id, client_secret)
            helper = UserAuthenticationStorageHelper(
                twitch, scopes, storage_path=storage_path, auth_generator_func=auth_gen
            )
            await helper.bind()
            try:
                storage_path.chmod(0o600)
            except OSError:
                pass

            user = await first(twitch.get_users())
            if not user:
                raise RuntimeError("Twitch get_users() returned no authenticated user")
            user_id = user.id
            log.info("twitch authenticated as %s (%s)", user.display_name, user_id)

            eventsub = EventSubWebsocket(twitch, revocation_handler=revocation_handler)
            await asyncio.to_thread(eventsub.start)

            subscribed_count = 0
            capabilities: set[str] = set()

            async def _subscribe(label: str, coro_fn, capability: str | None = None) -> None:
                nonlocal subscribed_count
                try:
                    await coro_fn()
                    subscribed_count += 1
                    if capability:
                        capabilities.add(capability)
                except Exception as exc:
                    log.warning("twitch %s listener failed: %s", label, exc)

            await _subscribe(
                "cheer",
                lambda: eventsub.listen_channel_cheer(user_id, make_handler("cheer", extract_cheer_event)),
            )
            await _subscribe(
                "sub",
                lambda: eventsub.listen_channel_subscribe(user_id, make_handler("sub", extract_sub_event)),
            )
            await _subscribe(
                "resub",
                lambda: eventsub.listen_channel_subscription_message(
                    user_id, make_handler("resub", extract_resub_event)
                ),
            )
            await _subscribe(
                "gift",
                lambda: eventsub.listen_channel_subscription_gift(
                    user_id, make_handler("gift", extract_gift_event)
                ),
            )
            await _subscribe(
                "raid",
                lambda: eventsub.listen_channel_raid(
                    make_handler("raid", extract_raid_event), to_broadcaster_user_id=user_id
                ),
            )
            if config.get("include_follows"):
                await _subscribe(
                    "follow",
                    lambda: eventsub.listen_channel_follow_v2(
                        user_id, user_id, make_handler("follow", extract_follow_event)
                    ),
                )
            await _subscribe(
                "poll_begin",
                lambda: eventsub.listen_channel_poll_begin(
                    user_id, make_handler("poll_begin", lambda e: extract_poll_event("begin", e))
                ),
            )
            await _subscribe(
                "poll_progress",
                lambda: eventsub.listen_channel_poll_progress(
                    user_id, make_handler("poll_progress", lambda e: extract_poll_event("progress", e))
                ),
            )
            await _subscribe(
                "poll_end",
                lambda: eventsub.listen_channel_poll_end(
                    user_id, make_handler("poll_end", lambda e: extract_poll_event("end", e))
                ),
            )
            await _subscribe(
                "pred_begin",
                lambda: eventsub.listen_channel_prediction_begin(
                    user_id,
                    make_handler("pred_begin", lambda e: extract_prediction_event("begin", e)),
                ),
            )
            await _subscribe(
                "pred_progress",
                lambda: eventsub.listen_channel_prediction_progress(
                    user_id,
                    make_handler("pred_progress", lambda e: extract_prediction_event("progress", e)),
                ),
            )
            await _subscribe(
                "pred_lock",
                lambda: eventsub.listen_channel_prediction_lock(
                    user_id,
                    make_handler("pred_lock", lambda e: extract_prediction_event("lock", e)),
                ),
            )
            await _subscribe(
                "pred_end",
                lambda: eventsub.listen_channel_prediction_end(
                    user_id,
                    make_handler("pred_end", lambda e: extract_prediction_event("end", e)),
                ),
            )
            await _subscribe(
                "redemption",
                lambda: eventsub.listen_channel_points_custom_reward_redemption_add(
                    user_id, make_handler("redemption", extract_redemption_event)
                ),
                capability="redemption",
            )

            if subscribed_count == 0:
                raise RuntimeError("No Twitch EventSub subscriptions succeeded")

            if rt is not None:
                rt.capabilities = capabilities
            _set_state(True, None)
            connected_at = time.monotonic()
            log.info("twitch eventsub active (%d subscriptions)", subscribed_count)

            async def poll_stream_stats(client, uid):
                while True:
                    try:
                        stream = await first(client.get_streams(user_id=[uid]))
                        if stream:
                            viewers = getattr(stream, "viewer_count", 0)
                            st_at = getattr(stream, "started_at", None)
                            started_at = (
                                st_at.isoformat()
                                if hasattr(st_at, "isoformat")
                                else (str(st_at) if st_at else None)
                            )
                            chatters = None
                            try:
                                c_resp = await client.get_chatters(
                                    broadcaster_id=uid, moderator_id=uid, first=1
                                )
                                chatters = getattr(c_resp, "total", None)
                            except Exception:
                                pass
                            await broadcast(
                                {
                                    "type": "stream_stats",
                                    "live": True,
                                    "viewers": viewers,
                                    "chatters": chatters,
                                    "started_at": started_at,
                                }
                            )
                        else:
                            await broadcast(
                                {
                                    "type": "stream_stats",
                                    "live": False,
                                    "viewers": 0,
                                    "chatters": 0,
                                    "started_at": None,
                                }
                            )
                    except Exception as poll_err:
                        err_str = str(poll_err)
                        if "401" in err_str or "Unauthorized" in err_str:
                            log.warning("twitch stream stats auth error; reconnecting: %s", poll_err)
                            reconnect_event.set()
                            return
                        log.debug("twitch stream stats poll error: %s", poll_err)
                    await asyncio.sleep(45)

            stats_task = asyncio.create_task(poll_stream_stats(twitch, user_id))
            while True:
                await asyncio.sleep(5)
                if reconnect_event.is_set():
                    raise RuntimeError("Twitch EventSub reconnect requested")
                if _eventsub_is_dead(eventsub):
                    raise RuntimeError("Twitch EventSub websocket loop terminated")
        finally:
            if stats_task is not None:
                stats_task.cancel()
                try:
                    await stats_task
                except (asyncio.CancelledError, Exception):
                    pass
            drain_task.cancel()
            try:
                await drain_task
            except (asyncio.CancelledError, Exception):
                pass
            _set_state(False, rt.error if rt is not None else last_error)
            if eventsub is not None:
                try:
                    await asyncio.wait_for(asyncio.to_thread(_stop_eventsub_sync, eventsub), timeout=3.0)
                except Exception:
                    pass
            if twitch is not None:
                try:
                    await twitch.close()
                except Exception:
                    pass
        return connected_at

    try:
        while True:
            session_started = 0.0
            try:
                session_started = await _run_session()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if session_started and (time.monotonic() - session_started) > 30.0:
                    backoff.reset()
                delay = backoff.next_delay()
                _set_state(False, str(exc))
                log.warning("twitch connection lost (%s), reconnecting in %.1fs", exc, delay)
                await asyncio.sleep(delay)
    finally:
        if rt is not None:
            rt.connected = False
            rt.capabilities.clear()
        else:
            is_connected = False
