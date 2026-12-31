"""Shared adapter utilities: event normalization, encoding, and exponential backoff."""

from __future__ import annotations

import json
import random

from core.net_guard import is_safe_http_url

TITLES = {
    "donate": "DONATION",
    "sub": "NEW SUB",
    "resub": "RESUB",
    "gift": "GIFT SUB",
    "raid": "RAID",
    "cheer": "CHEER",
    "follow": "NEW FOLLOWER",
}


class ExponentialBackoff:
    """Jittered exponential backoff timer shared by platform adapters."""

    def __init__(
        self,
        initial: float = 2.0,
        maximum: float = 60.0,
        factor: float = 2.0,
        jitter: float = 0.25,
    ) -> None:
        self.initial = initial
        self.maximum = maximum
        self.factor = factor
        self.jitter = jitter
        self._attempt = 0

    def reset(self) -> None:
        self._attempt = 0

    def next_delay(self) -> float:
        base = min(self.maximum, self.initial * (self.factor ** self._attempt))
        self._attempt += 1
        spread = random.uniform(1.0 - self.jitter, 1.0 + self.jitter)
        return max(0.5, base * spread)


def normalize(payload: dict) -> dict:
    """Convert any adapter payload into the overlay's normalized alert/event schema."""
    msg_type = payload.get("type")
    if msg_type and msg_type != "alert":
        return dict(payload)

    kind_raw = payload.get("kind")
    kind = str(kind_raw).strip().lower() if kind_raw not in (None, "") else "donate"
    title = payload.get("title") or TITLES.get(kind, kind.upper())
    body = payload.get("body")
    if body is None:
        user_val = payload.get("user")
        amount_val = payload.get("amount")
        user_str = "" if user_val is None else str(user_val)
        amount_str = "" if amount_val is None else str(amount_val)
        parts = [p for p in (user_str, amount_str) if p]
        body = " · ".join(parts)

    res: dict = {
        "type": "alert",
        "kind": kind,
        "title": str(title),
        "body": str(body),
    }

    for key in ("user", "amount", "message", "aiResponse", "source", "donationId"):
        val = payload.get(key)
        if val is not None and val != "":
            res[key] = str(val)

    for url_key in ("voiceUrl", "aiVoiceUrl"):
        val = payload.get(url_key)
        if val is not None and val != "":
            candidate = str(val).strip()
            if is_safe_http_url(candidate):
                res[url_key] = candidate

    for bool_key in ("isTest", "isRerun", "is_replay", "dnd"):
        if bool_key in payload:
            res[bool_key] = bool(payload[bool_key])

    return res


def encode(payload: dict) -> str:
    """Normalize and JSON-encode an event payload."""
    return json.dumps(normalize(payload), ensure_ascii=False)


def encode_normalized(payload: dict) -> str:
    """JSON-encode an already-normalized payload without double normalization."""
    return json.dumps(payload, ensure_ascii=False)
