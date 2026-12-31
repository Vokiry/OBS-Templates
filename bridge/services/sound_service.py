"""Sound catalog management service."""

import json
import math
import re
from pathlib import Path

from services.file_service import atomic_write_text

AUDIO_EXTENSIONS = {".wav", ".mp3", ".ogg", ".flac"}
_VALID_SOUND_KEY_RE = re.compile(r"^[a-zA-Z0-9_-]{1,32}$")


def _clamp_volume(value: object, fallback: float = 0.7) -> float:
    try:
        num = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return fallback
    if not math.isfinite(num):
        return fallback
    return max(0.0, min(1.0, num))


def get_sounds_catalog(src_dir: Path) -> dict:
    """Read sounds directory and return available files, current mappings, and volume."""
    sounds_dir = src_dir / "sounds"
    available_files = []
    if sounds_dir.exists():
        available_files = sorted(
            f.name for f in sounds_dir.iterdir() if f.is_file() and f.suffix.lower() in AUDIO_EXTENSIONS
        )

    mapping = {
        "donate": "donate.wav",
        "sub": "sub.wav",
        "resub": "sub.wav",
        "gift": "sub.wav",
        "raid": "raid.wav",
        "cheer": "cheer.wav",
        "follow": "follow.wav",
        "default": "default.wav",
    }
    master_volume = 0.7
    sounds_json_path = sounds_dir / "sounds.json"
    if sounds_json_path.exists():
        try:
            raw = json.loads(sounds_json_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                if "masterVolume" in raw:
                    master_volume = _clamp_volume(raw["masterVolume"], 0.7)
                raw_sounds = raw.get("sounds", {})
                if isinstance(raw_sounds, dict):
                    for k, v in raw_sounds.items():
                        if not isinstance(v, dict):
                            continue
                        f = str(v.get("file", ""))
                        if "/" in f:
                            f = f.split("/")[-1]
                        if f:
                            mapping[k] = f
        except Exception:
            pass

    return {
        "available_files": available_files,
        "mapping": mapping,
        "masterVolume": master_volume,
    }


def load_sounds_broadcast_payload(src_dir: Path) -> dict:
    """Load sounds.json (or fall back to default catalog) into a WebSocket sounds_update payload."""
    sounds_json_path = src_dir / "sounds" / "sounds.json"
    if sounds_json_path.exists():
        try:
            raw_sounds = json.loads(sounds_json_path.read_text(encoding="utf-8"))
            if isinstance(raw_sounds, dict) and isinstance(raw_sounds.get("sounds"), dict):
                return {
                    "type": "sounds_update",
                    "sounds": raw_sounds.get("sounds", {}),
                    "masterVolume": _clamp_volume(raw_sounds.get("masterVolume", 0.7), 0.7),
                }
        except Exception:
            pass
    sounds_data = get_sounds_catalog(src_dir)
    return {
        "type": "sounds_update",
        "sounds": {
            k: {"file": f"../sounds/{v}", "volume": 0.8}
            for k, v in sounds_data.get("mapping", {}).items()
        },
        "masterVolume": _clamp_volume(sounds_data.get("masterVolume", 0.7), 0.7),
    }


def save_sounds_catalog(src_dir: Path, mapping: dict, master_volume: float = 0.7) -> dict:
    """Save sound mappings and master volume to sounds.json."""
    if not isinstance(mapping, dict):
        raise ValueError("sounds.mapping must be an object")
    sounds_dir = src_dir / "sounds"
    sounds_dir.mkdir(parents=True, exist_ok=True)
    sounds_json_path = sounds_dir / "sounds.json"
    existing_volumes: dict[str, float] = {}
    if sounds_json_path.exists():
        try:
            prev = json.loads(sounds_json_path.read_text(encoding="utf-8"))
            if isinstance(prev, dict) and isinstance(prev.get("sounds"), dict):
                for k, v in prev["sounds"].items():
                    if isinstance(v, dict) and isinstance(v.get("volume"), (int, float)):
                        existing_volumes[k] = _clamp_volume(v["volume"], 0.8)
        except Exception:
            pass

    safe_sounds = {}
    for k, fname in mapping.items():
        if not isinstance(k, str) or not isinstance(fname, str):
            continue
        clean_key = k.strip()
        if not _VALID_SOUND_KEY_RE.fullmatch(clean_key):
            continue
        clean_name = Path(fname.replace("\\", "/")).name
        if not clean_name or clean_name in (".", ".."):
            continue
        if Path(clean_name).suffix.lower() not in AUDIO_EXTENSIONS:
            continue
        safe_sounds[clean_key] = {
            "file": f"../sounds/{clean_name}",
            "volume": existing_volumes.get(clean_key, 0.8),
        }
    data = {
        "masterVolume": _clamp_volume(master_volume, 0.7),
        "sounds": safe_sounds,
    }
    atomic_write_text(sounds_json_path, json.dumps(data, indent=2, ensure_ascii=False), mode=0o644)
    return data
