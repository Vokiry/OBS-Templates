"""Media Coordinator — serializes an authoritative FIFO of requested tracks."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections import deque
from typing import Any

log = logging.getLogger("bridge.coordinator.media")


def _norm_id(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


class MediaCoordinator:
    """Coordinates request identity, playback priority, and local-player restoration."""

    def __init__(self, media_service, broadcaster, auto_pause: bool = True, adapter_mgr=None) -> None:
        self.media_service = media_service
        self.broadcaster = broadcaster
        self.adapter_mgr = adapter_mgr
        self.auto_pause_enabled = auto_pause
        self.current_mode: str = "local"  # "local" | "request"
        self._was_playing_before_request: bool = False
        self._should_resume_local: bool = False
        self._active_request: dict[str, Any] | None = None
        self._request_queue: deque[dict[str, Any]] = deque()
        self.request_queue_len: int = 0
        self._lock = asyncio.Lock()

    @staticmethod
    def _with_identity(payload: dict) -> dict:
        request = dict(payload)
        raw_did = _norm_id(request.get("donationId"))
        raw_rid = _norm_id(request.get("requestId"))
        if raw_did:
            request["donationId"] = raw_did
        request["requestId"] = raw_rid or raw_did or str(uuid.uuid4())
        return request

    async def _broadcast_request_locked(self) -> None:
        self._active_request = self._request_queue[0] if self._request_queue else None
        self.broadcaster.last_media_request = self._active_request
        await self.broadcaster.broadcast({
            "type": "media_mode",
            "mode": "request",
            "request": self._active_request,
            "queue": list(self._request_queue),
            "queueLength": self.request_queue_len,
        })

    async def _finish_local_locked(self) -> None:
        self._active_request = None
        self.current_mode = "local"
        self.broadcaster.last_media_request = None
        should_resume = self._should_resume_local
        self._was_playing_before_request = False
        self._should_resume_local = False
        # Restoration depends on the state captured at request start, not a hot-reloaded preference.
        if should_resume and self.media_service:
            log.info("media_coordinator: restoring previously playing local player")
            await self.media_service.play()
        await self.broadcaster.broadcast({
            "type": "media_mode",
            "mode": "local",
            "request": None,
            "queue": [],
            "queueLength": 0,
            "track": self.media_service.last_track_state if self.media_service else None,
        })

    _PLACEHOLDER_USERS = {
        "",
        "viewer",
        "anonymous",
        "заказ трека",
        "добавление трека в очередь",
    }

    @classmethod
    def _is_placeholder_user(cls, value: Any) -> bool:
        return str(value or "").strip().lower() in cls._PLACEHOLDER_USERS

    async def handle_media_request_started(self, payload: dict) -> None:
        """Add or enrich a uniquely identified request without duplicating the FIFO."""
        request = self._with_identity(payload)
        is_enrichment = bool(request.pop("isEnrichment", False))
        req_did = _norm_id(request.get("donationId"))
        async with self._lock:
            for index, existing in enumerate(self._request_queue):
                existing_did = _norm_id(existing.get("donationId"))
                same_id = _norm_id(existing["requestId"]) == _norm_id(request["requestId"])
                same_donation = bool(req_did and existing_did == req_did)
                same_yt_enrichment = is_enrichment and bool(
                    request.get("youtubeId") and existing.get("youtubeId") == request.get("youtubeId")
                )
                if same_id or same_donation or same_yt_enrichment:
                    merged = dict(existing)
                    for key, value in request.items():
                        if value in (None, ""):
                            continue
                        if (
                            key == "user"
                            and self._is_placeholder_user(value)
                            and not self._is_placeholder_user(existing.get("user"))
                        ):
                            continue
                        if (
                            key == "title"
                            and value == "YouTube Track"
                            and existing.get("title")
                            and existing.get("title") != "YouTube Track"
                        ):
                            continue
                        merged[key] = value
                    merged["requestId"] = existing["requestId"]
                    if existing_did:
                        merged["donationId"] = existing_did
                    self._request_queue[index] = merged
                    await self._broadcast_request_locked()
                    return

            if is_enrichment:
                return

            self._request_queue.append(request)
            self.request_queue_len = len(self._request_queue)
            if self.current_mode != "request":
                self.current_mode = "request"
                local_status = self.media_service.last_track_state.get("status") if self.media_service else None
                self._was_playing_before_request = local_status == "Playing"
                self._should_resume_local = self.auto_pause_enabled and self._was_playing_before_request
                if self._should_resume_local and self.media_service:
                    await self.media_service.pause()
            await self._broadcast_request_locked()

    async def handle_media_request_ended(
        self, request_id: str | None = None, donation_id: str | None = None
    ) -> bool:
        """Finish the active request only when its identity matches; stale or wildcard events are ignored."""
        req_id = _norm_id(request_id)
        don_id = _norm_id(donation_id)
        if not req_id and not don_id:
            log.debug("media_coordinator: ignoring completion without requestId/donationId")
            return False

        async with self._lock:
            if not self._request_queue:
                return False
            active = self._request_queue[0]
            active_rid = _norm_id(active.get("requestId"))
            active_did = _norm_id(active.get("donationId"))
            if req_id and active_rid != req_id:
                log.info("media_coordinator: ignored stale completion for %s", req_id)
                return False
            if don_id and active_did and active_did != don_id:
                log.info("media_coordinator: ignored completion for stale donation %s", don_id)
                return False

            self._request_queue.popleft()
            self.request_queue_len = len(self._request_queue)
            if self._request_queue:
                await self._broadcast_request_locked()
            else:
                await self._finish_local_locked()
            return True

    async def clear_requests(self) -> None:
        """Clear the complete request queue and restore the captured local state."""
        async with self._lock:
            if not self._request_queue and self.current_mode == "local":
                return
            self._request_queue.clear()
            self.request_queue_len = 0
            await self._finish_local_locked()

    async def skip_current(self) -> dict[str, bool | str]:
        """Serialize skip with completions and advance the FIFO atomically under _lock."""
        async with self._lock:
            if self.current_mode == "request" and self._request_queue:
                active = self._request_queue[0]
                active_rid = _norm_id(active.get("requestId"))
                donation_id = _norm_id(active.get("donationId"))
                if self.adapter_mgr is not None:
                    donatex_skipped = await self.adapter_mgr.skip_media_track(donation_id=donation_id or None)
                else:
                    from adapters import donatex

                    donatex_skipped = await donatex.skip_track(donation_id=donation_id or None)

                # Pop active track atomically under lock so a concurrent natural finish cannot pop Track 2
                self._request_queue.popleft()
                self.request_queue_len = len(self._request_queue)
                await self.broadcaster.broadcast({
                    "type": "media_control",
                    "action": "skip",
                    "requestId": active_rid,
                    "donationId": donation_id,
                    "donatex_skipped": bool(donatex_skipped),
                    "_from_coordinator": True,
                })
                if self._request_queue:
                    await self._broadcast_request_locked()
                else:
                    await self._finish_local_locked()
                return {"ok": True, "donatex_skipped": bool(donatex_skipped), "scope": "request"}
            if self.media_service and getattr(self.media_service, "enabled", False):
                success = await self.media_service.next_track()
                return {"ok": bool(success), "donatex_skipped": False, "scope": "local"}
            return {"ok": False, "donatex_skipped": False, "scope": "local"}
