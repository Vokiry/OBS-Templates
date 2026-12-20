"""WebSocket connection manager, state cache, and broadcast dispatcher."""

import asyncio
import base64
import json
import logging
import re
import time
import uuid
from collections import deque as _deque
from datetime import datetime
from pathlib import Path

from aiohttp import WSMsgType, web

from adapters import base
from core.config_schema import DEFAULT_CONFIG
from core.security import api_key_required, has_valid_api_key, is_same_origin
from services import yandex_tts
from services.file_service import atomic_write_text
from services.goal_service import parse_amount

log = logging.getLogger("bridge.broadcaster")


class Broadcaster:
    """Manages WebSocket clients, caches broadcast states, and handles overlay events."""

    MAX_CLIENTS = 50  # prevent memory exhaustion from too many WebSocket connections

    def __init__(self):
        self.clients: set[web.WebSocketResponse] = set()
        self._control_clients: set[web.WebSocketResponse] = set()
        self._client_topics: dict[web.WebSocketResponse, set[str] | None] = {}
        self.last_status = None
        self.last_7tv_emotes = None
        self.last_twitch_badges = None
        self.last_sounds_config = None
        self.last_chat_config = None
        self.active_poll = None
        self.active_prediction = None
        self.chat_history: _deque = _deque(maxlen=30)
        self.last_stream_stats = None
        self.goal_config = None
        self.last_goal = None
        self.config_path: Path | None = None
        self.last_alert = None
        self.dnd_active = False
        self._background_tasks: set[asyncio.Task] = set()  # prevent GC of fire-and-forget tasks
        self._goal_persist_lock = asyncio.Lock()
        self.adapter_mgr = None

        # Appearance, Theme & Ending Card
        self.current_theme = DEFAULT_CONFIG["appearance"]["theme"]
        self.last_theme = None
        self.last_ending_config = None

        # TTS state
        self.tts_config: dict = {}
        self._tts_queue: _deque = _deque(maxlen=4)
        self._tts_worker_running = False
        self._tts_worker_task: asyncio.Task | None = None
        self._tts_generation = 0

        # Media & Lyrics state
        self.last_now_playing = None
        self.last_lyrics = None
        self.last_media_mode = None
        self.last_media_request = None
        self.last_media_config = None
        self.media_coordinator = None

    def init_goal(self, goal_cfg: dict, config_path: Path | None = None) -> None:
        """Initialize donation goal configuration and pre-calculate percent."""
        self.goal_config = dict(goal_cfg)
        if config_path:
            self.config_path = config_path
        cur = float(self.goal_config.get("current", 0.0))
        tgt = max(0.01, float(self.goal_config.get("target", 10000.0)))
        pct = round(min(100.0, (cur / tgt) * 100), 1)
        self.last_goal = {
            "type": "goal_update",
            "enabled": bool(self.goal_config.get("enabled", False)),
            "title": str(self.goal_config.get("title", "Сбор на цель")),
            "current": cur,
            "target": tgt,
            "currency": str(self.goal_config.get("currency", "RUB")),
            "percent": pct,
        }

    def _persist_goal_current(self) -> None:
        """Persist updated goal progress exclusively within the [goal] section of config.toml."""
        if not self.config_path or not self.config_path.exists() or not self.goal_config:
            return
        try:
            txt = self.config_path.read_text("utf-8")
            new_cur = f"{float(self.goal_config['current']):.1f}"
            section_match = re.search(r"(?m)^\[goal\]\s*$", txt)
            if not section_match:
                return
            start = section_match.end()
            next_section = re.search(r"(?m)^\[", txt[start:])
            end = start + next_section.start() if next_section else len(txt)
            goal_body = txt[start:end]
            new_goal_body = re.sub(
                r"(?m)^([ \t]*current\s*=\s*)[-+]?[0-9]+(?:\.[0-9]+)?",
                rf"\g<1>{new_cur}",
                goal_body,
                count=1,
            )
            if new_goal_body != goal_body:
                atomic_write_text(self.config_path, txt[:start] + new_goal_body + txt[end:])
        except Exception as e:
            log.warning("failed to persist goal progress to config.toml: %s", e)

    # ── Appearance & Theme ───────────────────────────────────────────────

    def init_appearance(self, appearance_cfg: dict) -> None:
        """Initialize active visual theme preset."""
        default_theme = DEFAULT_CONFIG["appearance"]["theme"]
        theme = str((appearance_cfg or {}).get("theme", default_theme)).strip() or default_theme
        self.current_theme = theme
        self.last_theme = {"type": "theme_update", "theme": theme}

    def init_ending(self, ending_cfg: dict | None, channel: str = "") -> None:
        """Initialize Ending Card text/schedule/links broadcast payload."""
        cfg = ending_cfg or {}
        clean_ch = str(channel or "").strip().lstrip("#")
        default_twitch = f"twitch.tv/{clean_ch}" if clean_ch else ""
        self.last_ending_config = {
            "type": "ending_config",
            "message": str(cfg.get("message") or "thanks for watching").strip(),
            "next_stream": str(cfg.get("next_stream", "")).strip(),
            "twitch": str(cfg.get("twitch") if cfg.get("twitch") is not None else default_twitch).strip(),
            "discord": str(cfg.get("discord", "")).strip(),
        }

    # ── TTS integration ──────────────────────────────────────────────────

    def init_tts(self, tts_cfg: dict) -> None:
        """Initialize Text-To-Speech settings."""
        self.tts_config = dict(tts_cfg)

    def _tts_mode(self) -> str:
        return str(self.tts_config.get("mode", "off")).lower()

    def _tts_voice_for_user(self, username: str) -> str:
        # Check VIP assignments first
        vip = self.tts_config.get("vip_voices", {})
        if username.lower() in {k.lower() for k in vip}:
            for k, v in vip.items():
                if k.lower() == username.lower():
                    return v
        # Deterministic pick from random pool
        pool = self.tts_config.get("random_pool", yandex_tts.DEFAULT_RANDOM_POOL)
        if not pool:
            pool = yandex_tts.DEFAULT_RANDOM_POOL
        return yandex_tts.pick_voice(username, pool)

    def enqueue_tts(
        self,
        username: str,
        text: str,
        is_reward: bool = False,
        force: bool = False,
        force_voice: str | None = None,
        force_speed: str | None = None,
        force_emotion: str | None = None,
    ) -> None:
        """Sanitize and enqueue text for TTS synthesis."""
        mode = self._tts_mode()
        if not force:
            if mode == "off":
                return
            if mode == "rewards" and not is_reward:
                return
            if yandex_tts.is_bot(username):
                return
        blacklist = self.tts_config.get("blacklist", [])
        cleaned = yandex_tts.preprocess_text(
            text,
            max_length=int(self.tts_config.get("max_length", 200)),
            blacklist=blacklist,
        )
        if not cleaned:
            return
        show_card = (is_reward and mode == "rewards") or (force and is_reward)
        voice = force_voice or self._tts_voice_for_user(username)
        speed = str(force_speed or self.tts_config.get("speed", "1.0"))
        emotion = str(force_emotion or self.tts_config.get("emotion", "neutral"))
        self._tts_queue.append(
            {
                "username": username,
                "text": cleaned,
                "voice": voice,
                "speed": speed,
                "emotion": emotion,
                "show_card": show_card,
                "force": bool(force),
            }
        )
        if self._tts_worker_task is None:
            self._tts_worker_running = True
            self._tts_worker_task = self._create_background_task(self._tts_worker())

    async def _tts_worker(self) -> None:
        """Worker loop processing TTS queue with rate-limit protection."""
        current_task = asyncio.current_task()
        generation = self._tts_generation
        self._tts_worker_running = True
        try:
            while self._tts_queue and generation == self._tts_generation:
                item = self._tts_queue.popleft()
                speed = item.get("speed") or str(self.tts_config.get("speed", "1.0"))
                emotion = item.get("emotion") or str(self.tts_config.get("emotion", "neutral"))
                endpoint = str(self.tts_config.get("endpoint", yandex_tts.DEFAULT_WS_ENDPOINT))
                auth_token = str(self.tts_config.get("auth_token", yandex_tts.DEFAULT_AUTH_TOKEN))

                audio = await yandex_tts.generate(
                    text=item["text"],
                    voice=item["voice"],
                    speed=speed,
                    emotion=emotion,
                    endpoint=endpoint,
                    auth_token=auth_token,
                )
                if audio and generation == self._tts_generation:
                    if self.dnd_active and not item.get("force"):
                        log.debug("tts: skipping speech delivery because DND is active")
                    else:
                        payload = {
                            "type": "tts_speak",
                            "audio_b64": base64.b64encode(audio).decode("ascii"),
                            "nickname": item["username"],
                            "text": item["text"],
                            "show_card": item["show_card"],
                            "volume": float(self.tts_config.get("volume", 0.8)),
                        }
                        await self.broadcast(payload)
                    # Minimum gap between TTS generations (rate-limit protection)
                    await asyncio.sleep(0.8)
                else:
                    log.debug("tts: skipping failed generation for %s", item["username"])
        except asyncio.CancelledError:
            pass
        except Exception as e:
            log.warning("tts: worker error: %s", e)
        finally:
            if self._tts_worker_task is current_task:
                self._tts_worker_running = False
                self._tts_worker_task = None

    async def stop_tts(self) -> None:
        """Cancel synthesis, clear the queue, and stop audio on every overlay."""
        self._tts_generation += 1
        self._tts_queue.clear()
        worker = self._tts_worker_task
        self._tts_worker_task = None
        self._tts_worker_running = False
        if worker and not worker.done():
            worker.cancel()
        await self.broadcast({"type": "tts_stop"})

    # ── WebSocket Lifecycle ──────────────────────────────────────────────

    def _accepts(self, socket: web.WebSocketResponse, msg_type: str | None) -> bool:
        """Return True if the client subscribed to msg_type (or subscribed to all topics)."""
        topics = self._client_topics.get(socket)
        if topics is None:
            return True
        return bool(msg_type) and msg_type in topics

    async def attach(self, request: web.Request) -> web.WebSocketResponse:
        """Attach a read-only overlay; only authenticated same-origin clients may send commands."""
        origin = request.headers.get("Origin", "")
        same_origin = is_same_origin(request, origin) if origin else False
        if origin and not same_origin:
            log.warning("WebSocket connection rejected: origin %s not allowed", origin)
            return web.Response(status=403, text="Origin not allowed")

        if len(self.clients) >= self.MAX_CLIENTS:
            log.warning("WebSocket connection rejected: max %d clients reached", self.MAX_CLIENTS)
            return web.Response(status=503, text="Too many connections")

        raw_topics = request.query.get("topics", "").strip()
        topics: set[str] | None = None
        if raw_topics:
            parsed = {t.strip() for t in raw_topics.split(",") if t.strip()}
            if parsed:
                topics = parsed

        control_allowed = (same_origin and not api_key_required()) or has_valid_api_key(request)
        socket = web.WebSocketResponse(heartbeat=20)
        await socket.prepare(request)
        self.clients.add(socket)
        self._client_topics[socket] = topics
        if control_allowed:
            self._control_clients.add(socket)
        log.info(
            "overlay attached (%d total, control=%s, topics=%s)",
            len(self.clients),
            control_allowed,
            ",".join(sorted(topics)) if topics else "all",
        )

        # Immediately send matching cached state to newly attached overlay
        async def _send_cached(payload: dict) -> None:
            if self._accepts(socket, payload.get("type")):
                await socket.send_str(base.encode(payload))

        try:
            if self.last_status:
                await _send_cached(self.last_status)
            if self.last_theme:
                await _send_cached(self.last_theme)
            if self.dnd_active:
                await _send_cached({"type": "dnd_status", "active": True})
            if self.last_7tv_emotes:
                await _send_cached(self.last_7tv_emotes)
            if self.last_twitch_badges:
                await _send_cached(self.last_twitch_badges)
            if self.last_sounds_config:
                await _send_cached(self.last_sounds_config)
            if self.last_chat_config:
                await _send_cached(self.last_chat_config)
            if self.active_poll:
                ends_at = self.active_poll.get("endsAt")
                if ends_at:
                    try:
                        if datetime.fromisoformat(ends_at).timestamp() < time.time():
                            self.active_poll = None
                    except Exception:
                        pass
                if self.active_poll and self.active_poll.get("action") != "end":
                    await _send_cached(self.active_poll)
            if self.active_prediction:
                st = str(self.active_prediction.get("status", "")).lower()
                if st in ("resolved", "canceled") or self.active_prediction.get("action") == "end":
                    self.active_prediction = None
                else:
                    await _send_cached(self.active_prediction)
            if self.chat_history and self._accepts(socket, "chat_history"):
                await socket.send_str(
                    base.encode({"type": "chat_history", "messages": list(self.chat_history)})
                )
            if self.last_stream_stats:
                await _send_cached(self.last_stream_stats)
            if self.last_goal:
                await _send_cached(self.last_goal)
            if self.last_now_playing:
                await _send_cached(self.last_now_playing)
            if self.last_lyrics:
                await _send_cached(self.last_lyrics)
            if self.last_media_mode:
                await _send_cached(self.last_media_mode)
            if self.last_media_request and self.last_media_request.get("user"):
                await _send_cached(self.last_media_request)
            if self.last_media_config:
                await _send_cached(self.last_media_config)
            if self.last_ending_config:
                await _send_cached(self.last_ending_config)
        except Exception:
            pass

        try:
            async for msg in socket:
                if msg.type == WSMsgType.TEXT:
                    try:
                        data = json.loads(msg.data)
                        if isinstance(data, dict) and socket in self._control_clients:
                            await self.handle_client_event(data)
                    except Exception:
                        log.warning("failed to handle WebSocket client command", exc_info=True)
                elif msg.type == WSMsgType.ERROR:
                    break
        finally:
            self.clients.discard(socket)
            self._control_clients.discard(socket)
            self._client_topics.pop(socket, None)
            log.info("overlay detached (%d total)", len(self.clients))
        return socket

    async def handle_client_event(self, data: dict) -> None:
        """Handle events received from client overlays or OBS dock."""
        msg_type = data.get("type")
        if msg_type == "media_finished":
            donation_id = data.get("donationId")
            request_id = data.get("requestId")
            accepted = True
            if self.media_coordinator:
                accepted = await self.media_coordinator.handle_media_request_ended(request_id, donation_id)
            else:
                self.last_media_request = None
            if not accepted:
                return
            if self.adapter_mgr is not None:
                self._create_background_task(self.adapter_mgr.skip_media_track(donation_id=donation_id))
            else:
                from adapters import donatex

                self._create_background_task(donatex.skip_track(donation_id=donation_id))
        elif msg_type == "media_control":
            if data.get("action") == "skip":
                log.info("media skip requested by client")
                if self.media_coordinator:
                    await self.media_coordinator.skip_current()
                    return
                if self.adapter_mgr is not None:
                    await self.adapter_mgr.skip_media_track(donation_id=data.get("donationId"))
                else:
                    from adapters import donatex

                    await donatex.skip_track(donation_id=data.get("donationId"))
            await self.broadcast(data)
        elif msg_type == "alert_skip":
            log.info("alert skip requested by client")
            if self.adapter_mgr is not None:
                await self.adapter_mgr.skip_donations()
            else:
                from adapters import donatex, donationalerts

                await donatex.skip_donation()
                await donationalerts.skip_donation()
            await self.broadcast({"type": "alert_skip"})
        elif msg_type == "tts_stop":
            log.info("TTS stop requested by client")
            await self.stop_tts()
        elif msg_type == "alert_replay":
            if self.last_alert:
                log.info("replaying last alert: %s", self.last_alert.get("title"))
                replay_payload = dict(self.last_alert)
                replay_payload.pop("dnd", None)
                replay_payload["is_replay"] = True
                await self.broadcast(replay_payload)
        elif msg_type == "dnd_control":
            self.dnd_active = bool(data.get("active"))
            log.info("DND mode toggled: %s", self.dnd_active)
            await self.broadcast({"type": "dnd_status", "active": self.dnd_active})
        elif msg_type == "tts_test":
            self.enqueue_tts(
                username=str(data.get("user") or "Tester"),
                text=str(data.get("text") or "Проверка синтеза речи."),
                force=True,
                force_voice=str(data["voice"]) if data.get("voice") is not None else None,
                force_speed=str(data["speed"]) if data.get("speed") is not None else None,
                force_emotion=str(data["emotion"]) if data.get("emotion") is not None else None,
            )
        elif msg_type == "media_request_ended":
            request_id = data.get("requestId")
            donation_id = data.get("donationId")
            if self.media_coordinator and (request_id or donation_id):
                await self.media_coordinator.handle_media_request_ended(request_id, donation_id)
        elif msg_type in ("status", "countdown_control", "chat_clear"):
            await self.broadcast(data)

    def _create_background_task(self, coro):
        """Create a background task with proper reference tracking to prevent GC."""
        task = asyncio.create_task(coro)
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        return task

    async def _clear_poll_delayed(self, delay: float):
        await asyncio.sleep(delay)
        self.active_poll = None

    async def _clear_prediction_delayed(self, delay: float):
        await asyncio.sleep(delay)
        self.active_prediction = None

    async def broadcast(self, payload: dict) -> None:
        """Concurrently broadcast a normalized payload to all connected clients."""
        msg_type = payload.get("type")
        if msg_type == "status":
            self.last_status = payload
        elif msg_type == "7tv_emotes":
            self.last_7tv_emotes = payload
        elif msg_type == "twitch_badges":
            self.last_twitch_badges = payload
        elif msg_type == "theme_update":
            self.last_theme = payload
            self.current_theme = payload.get("theme", self.current_theme)
        elif msg_type == "ending_config":
            self.last_ending_config = payload
        elif msg_type == "sounds_update":
            self.last_sounds_config = payload
        elif msg_type == "stream_stats":
            self.last_stream_stats = payload
        elif msg_type == "goal_update":
            self.last_goal = payload
        elif msg_type == "now_playing":
            self.last_now_playing = payload
        elif msg_type == "lyrics_update":
            self.last_lyrics = payload
        elif msg_type == "media_mode":
            self.last_media_mode = payload
        elif msg_type == "media_config":
            self.last_media_config = payload
        elif msg_type == "media_request":
            payload["requestId"] = str(payload.get("requestId") or payload.get("donationId") or uuid.uuid4())
            self.last_media_request = payload
            if self.media_coordinator:
                self._create_background_task(self.media_coordinator.handle_media_request_started(payload))
        elif msg_type == "media_control":
            action = payload.get("action")
            if action in ("skip", "stop"):
                if self.media_coordinator and self.media_coordinator.current_mode == "request":
                    if action == "stop":
                        self.last_media_request = None
                        self.last_media_mode = None
                        self._create_background_task(self.media_coordinator.clear_requests())
                    else:
                        self._create_background_task(
                            self.media_coordinator.handle_media_request_ended(
                                payload.get("requestId"), payload.get("donationId")
                            )
                        )
                else:
                    self.last_media_request = None
                    self.last_media_mode = None
        elif msg_type == "alert":
            self.last_alert = dict(payload)
            if self.dnd_active:
                payload["dnd"] = True
            is_real_donation = not (
                payload.get("is_replay") or payload.get("isTest") or payload.get("isRerun")
            )
            if (
                payload.get("kind") == "donate"
                and is_real_donation
                and self.goal_config
                and self.goal_config.get("enabled")
            ):
                amount_val = parse_amount(payload.get("amount"))
                if amount_val > 0:
                    self.goal_config["current"] = round(
                        float(self.goal_config.get("current", 0.0)) + amount_val, 2
                    )
                    cur = self.goal_config["current"]
                    tgt = max(0.01, float(self.goal_config.get("target", 10000.0)))
                    pct = round(min(100.0, (cur / tgt) * 100), 1)
                    goal_payload = {
                        "type": "goal_update",
                        "enabled": bool(self.goal_config.get("enabled", False)),
                        "title": str(self.goal_config.get("title", "Сбор на цель")),
                        "current": cur,
                        "target": tgt,
                        "currency": str(self.goal_config.get("currency", "RUB")),
                        "percent": pct,
                    }
                    self.last_goal = goal_payload

                    async def _persist_and_broadcast_goal(gp: dict) -> None:
                        async with self._goal_persist_lock:
                            await asyncio.to_thread(self._persist_goal_current)
                            await self.broadcast(gp)

                    self._create_background_task(_persist_and_broadcast_goal(goal_payload))
        elif msg_type == "chat":
            self.chat_history.append(payload)
            # TTS: enqueue chat messages for speech synthesis
            subtype = payload.get("subtype", "message")
            username = payload.get("user", "")
            text = payload.get("text", "")
            if subtype == "reward":
                reward_name = str(payload.get("rewardTitle", "")).strip().lower()
                configured_name = str(self.tts_config.get("reward_name", "TTS")).strip().lower()
                if reward_name == configured_name:
                    self.enqueue_tts(username, text, is_reward=True)
            elif subtype == "message":
                self.enqueue_tts(username, text, is_reward=False)
        elif msg_type == "chat_clear":
            self.chat_history.clear()
        elif msg_type == "poll":
            action = payload.get("action")
            if action in ("begin", "progress"):
                self.active_poll = payload
            elif action == "end":
                self.active_poll = payload
                self._create_background_task(self._clear_poll_delayed(12))
        elif msg_type == "prediction":
            action = payload.get("action")
            if action in ("begin", "progress", "lock"):
                self.active_prediction = payload
            elif action == "end":
                self.active_prediction = payload
                self._create_background_task(self._clear_prediction_delayed(12))

        clients = [socket for socket in list(self.clients) if self._accepts(socket, msg_type)]
        if not clients:
            return
        message = base.encode(payload)
        results = await asyncio.gather(
            *(socket.send_str(message) for socket in clients),
            return_exceptions=True,
        )
        for socket, result in zip(clients, results, strict=False):
            if isinstance(result, Exception):
                self.clients.discard(socket)
                self._control_clients.discard(socket)
                self._client_topics.pop(socket, None)
