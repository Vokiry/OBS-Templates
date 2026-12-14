"""Sound catalog management service."""

import json
from pathlib import Path

from services.file_service import atomic_write_text


def get_sounds_catalog(src_dir: Path) -> dict:
    """Read sounds directory and return available files, current mappings, and volume."""
    sounds_dir = src_dir / "sounds"
    audio_exts = {".wav", ".mp3", ".ogg", ".flac"}
    available_files = []
    if sounds_dir.exists():
        available_files = sorted([f.name for f in sounds_dir.iterdir() if f.suffix.lower() in audio_exts])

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
            if "masterVolume" in raw:
                master_volume = float(raw["masterVolume"])
            for k, v in raw.get("sounds", {}).items():
                f = v.get("file", "")
                if "/" in f:
                    f = f.split("/")[-1]
                mapping[k] = f
        except Exception:
            pass

    return {
        "available_files": available_files,
        "mapping": mapping,
        "masterVolume": master_volume,
    }


def save_sounds_catalog(src_dir: Path, mapping: dict, master_volume: float = 0.7) -> dict:
    """Save sound mappings and master volume to sounds.json."""
    sounds_dir = src_dir / "sounds"
    sounds_dir.mkdir(parents=True, exist_ok=True)
    sounds_json_path = sounds_dir / "sounds.json"
    existing_volumes: dict[str, float] = {}
    if sounds_json_path.exists():
        try:
            prev = json.loads(sounds_json_path.read_text(encoding="utf-8"))
            for k, v in prev.get("sounds", {}).items():
                if isinstance(v, dict) and isinstance(v.get("volume"), (int, float)):
                    existing_volumes[k] = max(0.0, min(1.0, float(v["volume"])))
        except Exception:
            pass

    safe_sounds = {}
    for k, fname in mapping.items():
        if not isinstance(k, str) or not isinstance(fname, str):
            continue
        clean_name = Path(fname.replace("\\", "/")).name
        if not clean_name or clean_name in (".", ".."):
            continue
        safe_sounds[k] = {
            "file": f"../sounds/{clean_name}",
            "volume": existing_volumes.get(k, 0.8),
        }
    data = {
        "masterVolume": max(0.0, min(1.0, float(master_volume))),
        "sounds": safe_sounds,
    }
    atomic_write_text(sounds_json_path, json.dumps(data, indent=2, ensure_ascii=False), mode=0o644)
    return data
