"""Yandex Alice TTS service via Uniproxy WebSocket.

Generates high-quality Ogg Opus audio from text using the internal
Yandex Browser SpeechKit endpoint. Zero external dependencies beyond
aiohttp (already in the project).
"""

import asyncio
import json
import logging
import math
import re
import uuid
import zlib

import aiohttp

log = logging.getLogger("tts")

# ---------------------------------------------------------------------------
# Protocol constants (Yandex Browser desktop integration)
# ---------------------------------------------------------------------------
DEFAULT_WS_ENDPOINT = "wss://uniproxy.alice.yandex.net/uni.ws"
DEFAULT_AUTH_TOKEN = "14e2f152-e03a-439d-9abe-f470c27db24e"
MAX_AUDIO_BYTES = 10 * 1024 * 1024

WS_HEADERS_TEMPLATE = {
    "User-Agent": "WebSocket++/0.8.2",
    "X-UPRX-APP-ID": "YaBro",
    "X-UPRX-APP-VERSION": "Windows",
    "X-UPRX-OS-VERSION": "10.0.22631",
    "X-UPRX-PLATFORM": "Windows",
    "X-UPRX-SPEECHKIT-VERSION": "4.15.0",
}

# ---------------------------------------------------------------------------
# Available voices (verified working on Uniproxy)
# ---------------------------------------------------------------------------
VOICES = {
    # Female
    "shitova.us": "Алиса (Татьяна Шитова)",
    "jane": "Джейн",
    "oksana": "Оксана",
    "alyss": "Алисса",
    "omazh": "Омаж",
    # Male
    "ermil": "Ермил",
    "zahar": "Захар",
    "kolya": "Коля",
    "kostya": "Костя",
    "valtz": "Вальц",
    "sasha": "Саша",
    # Special / fun
    "krosh": "Крош (Смешарики)",
    "robot": "Робот",
}

DEFAULT_RANDOM_POOL = [
    "ermil",
    "zahar",
    "jane",
    "alyss",
    "omazh",
    "oksana",
    "kolya",
    "valtz",
    "kostya",
    "sasha",
    "krosh",
    "robot",
]

FALLBACK_VOICE = "shitova.us"

# ---------------------------------------------------------------------------
# Text preprocessing for safe and clean TTS output
# ---------------------------------------------------------------------------
_RE_URL = re.compile(r"https?://\S+", re.IGNORECASE)
_RE_CHAR_SPAM = re.compile(r"(.)\1{4,}")  # ааааааа → аа
_RE_WORD_SPAM = re.compile(r"\b(\S+)(?:\s+\1){2,}\b", re.IGNORECASE)  # kek kek kek → kek
# Skip !command, /me, .bot — but do NOT drop ellipsis "..."
_RE_COMMAND = re.compile(r"^(?:[!/]|\.(?!\.))")

BOT_NAMES = frozenset(
    {
        "nightbot",
        "streamelements",
        "moobot",
        "fossabot",
        "streamlabs",
        "wizebot",
        "botrix",
        "soundalerts",
        "pretzelrocks",
        "sery_bot",
    }
)


def filter_blacklist(text: str, blacklist: list[str]) -> str:
    """Filter out banned words from TTS text, replacing with asterisks."""
    if not text or not blacklist:
        return text
    words = [re.escape(str(item).strip()) for item in blacklist if str(item).strip()]
    if not words:
        return text
    pattern = re.compile(rf"\b(?:{'|'.join(words)})\b", re.IGNORECASE)
    return pattern.sub("***", text)


def strip_masked_for_speech(text: str) -> str:
    """Replace masked '***' tokens with silence/pause before sending to speech synthesizers."""
    if not text:
        return ""
    cleaned = re.sub(r"\*{2,}", " ", text)
    return " ".join(cleaned.split()).strip()


def preprocess_text(
    text: str,
    max_length: int = 200,
    blacklist: list[str] | None = None,
    *,
    allow_commands: bool = False,
) -> str:
    """Clean chat message text for TTS synthesis and display card."""
    if not text:
        return ""
    # Skip bot commands unless explicitly forced (e.g. TTS test)
    if not allow_commands and _RE_COMMAND.match(text.strip()):
        return ""
    # Filter banned words
    if blacklist:
        text = filter_blacklist(text, blacklist)
        if not text.replace("*", "").strip():
            return ""
    # Remove URLs
    text = _RE_URL.sub("ссылка", text)
    # Collapse character spam (ааааааааа → аа)
    text = _RE_CHAR_SPAM.sub(r"\1\1", text)
    # Collapse word spam (kekw kekw kekw kekw → kekw)
    text = _RE_WORD_SPAM.sub(r"\1", text)
    # Trim whitespace
    text = " ".join(text.split())
    # Enforce length limit without collapsing long single words to a tiny prefix
    if len(text) > max_length:
        sliced = text[:max_length]
        sp = sliced.rfind(" ")
        if sp >= max_length // 2:
            sliced = sliced[:sp]
        text = sliced.rstrip() + "…"
    return text.strip()


def is_bot(username: str) -> bool:
    """Check if a username belongs to a known chat bot."""
    return username.lower().strip() in BOT_NAMES


def pick_voice(username: str, pool: list[str] | None = None) -> str:
    """Deterministic voice selection via CRC32 hash of lowercase nick."""
    if pool is not None and len(pool) == 0:
        return FALLBACK_VOICE
    if pool is None:
        pool = DEFAULT_RANDOM_POOL
    if not pool:
        return FALLBACK_VOICE
    idx = zlib.crc32(username.lower().encode("utf-8")) % len(pool)
    return pool[idx]


# ---------------------------------------------------------------------------
# TTS generator
# ---------------------------------------------------------------------------
_DEVICE_UUID = str(uuid.uuid4())


def _parse_speed(speed: str) -> float:
    try:
        val = float(speed)
        if math.isfinite(val):
            return max(0.1, min(3.0, val))
    except (ValueError, TypeError):
        pass
    return 1.0


def _parse_ws_json(raw: str) -> dict | None:
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


async def generate(
    text: str,
    voice: str = FALLBACK_VOICE,
    speed: str = "1.0",
    emotion: str = "neutral",
    lang: str = "ru-RU",
    endpoint: str = DEFAULT_WS_ENDPOINT,
    auth_token: str = DEFAULT_AUTH_TOKEN,
    timeout_sec: float = 25.0,
) -> bytes | None:
    """Generate Ogg Opus audio from text via Yandex Uniproxy.

    Returns raw Ogg Opus bytes on success, or None on failure.
    """
    session_id = str(uuid.uuid4())
    device_uuid = _DEVICE_UUID
    speed_num = _parse_speed(speed)

    headers = dict(WS_HEADERS_TEMPLATE)
    headers["X-UPRX-AUTH-TOKEN"] = auth_token
    headers["X-UPRX-SSID"] = session_id
    headers["X-UPRX-UUID"] = device_uuid

    timeout = aiohttp.ClientTimeout(total=timeout_sec, connect=5.0, sock_read=18.0)

    async def _run_generation() -> bytes | None:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.ws_connect(endpoint, headers=headers, receive_timeout=18.0) as ws:
                # 1. SynchronizeState
                sync_event = {
                    "event": {
                        "header": {
                            "messageId": str(uuid.uuid4()),
                            "name": "SynchronizeState",
                            "namespace": "System",
                        },
                        "payload": {
                            "accept_invalid_auth": True,
                            "auth_token": auth_token,
                            "device": " ",
                            "device_manufacturer": "",
                            "device_model": "",
                            "device_revision": "",
                            "emotion": emotion,
                            "network_type": "",
                            "oauth_token": "",
                            "platform_info": "Windows",
                            "speechkit_version": "4.15.0",
                            "speed": str(speed_num),
                            "uuid": device_uuid,
                            "voice": voice,
                            "yandexuid": "",
                            "vins": {
                                "application": {
                                    "app_id": "YaBro",
                                    "app_version": "Windows",
                                    "device_manufacturer": "",
                                    "device_model": "",
                                    "device_revision": "",
                                    "os_version": "10.0.22631",
                                    "platform": "Windows",
                                    "uuid": device_uuid,
                                }
                            },
                        },
                    }
                }
                await ws.send_str(json.dumps(sync_event))

                # Wait for SynchronizeStateResponse using structured JSON parsing
                synced = False
                async for msg in ws:
                    if msg.type == aiohttp.WSMsgType.TEXT:
                        parsed = _parse_ws_json(msg.data)
                        if parsed is None:
                            continue
                        header = (parsed.get("directive") or {}).get("header") or {}
                        name = str(header.get("name") or "")
                        if name == "SynchronizeStateResponse" or "SynchronizeStateResponse" in msg.data:
                            synced = True
                            break
                        if parsed.get("error") or name.lower() == "error":
                            log.warning("tts: server error during sync: %s", msg.data[:200])
                            return None
                    elif msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                        log.warning("tts: ws closed during sync")
                        return None
                if not synced:
                    log.warning("tts: ws ended without SynchronizeStateResponse")
                    return None

                # Prepend acoustic lead-in pause to eliminate audio driver buffer ramp-up stutter
                clean_text = text.strip()
                if not clean_text.startswith("..."):
                    clean_text = "... " + clean_text

                gen_event = {
                    "event": {
                        "header": {
                            "messageId": str(uuid.uuid4()),
                            "name": "Generate",
                            "namespace": "TTS",
                        },
                        "payload": {
                            "emotion": emotion,
                            "format": "audio/opus",
                            "lang": lang,
                            "oauth_token": "",
                            "quality": "UltraHigh",
                            "text": clean_text,
                            "voice": voice,
                            "speed": speed_num,
                        },
                    }
                }
                await ws.send_str(json.dumps(gen_event))

                # 3. Collect audio stream with strict ceiling
                audio = bytearray()
                async for msg in ws:
                    if msg.type == aiohttp.WSMsgType.BINARY:
                        # First 4 bytes are internal transport header — skip
                        if len(msg.data) > 4:
                            if len(audio) + len(msg.data) - 4 > MAX_AUDIO_BYTES:
                                log.warning("tts: audio stream exceeded %d bytes cap", MAX_AUDIO_BYTES)
                                return None
                            audio.extend(msg.data[4:])
                    elif msg.type == aiohttp.WSMsgType.TEXT:
                        parsed = _parse_ws_json(msg.data)
                        if parsed is not None:
                            if "streamcontrol" in parsed:
                                fin_event = {
                                    "event": {
                                        "header": {
                                            "messageId": str(uuid.uuid4()),
                                            "name": "SpeechFinished",
                                            "namespace": "TTS",
                                        },
                                        "payload": {},
                                    }
                                }
                                await ws.send_str(json.dumps(fin_event))
                                break
                            header = (parsed.get("directive") or {}).get("header") or {}
                            if parsed.get("error") or str(header.get("name") or "").lower() == "error":
                                log.warning("tts: server error: %s", msg.data[:200])
                                return None
                        elif "streamcontrol" in msg.data:
                            break

                return bytes(audio) if audio else None

    try:
        return await asyncio.wait_for(_run_generation(), timeout=timeout_sec)
    except asyncio.TimeoutError:
        log.warning("tts: generation timed out for voice=%s len=%d", voice, len(text))
        return None
    except Exception as e:
        log.warning("tts: generation failed: %s", e)
        return None
