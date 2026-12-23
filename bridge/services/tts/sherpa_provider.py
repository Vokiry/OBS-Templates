"""Standard local CPU ONNX TTS provider powered by sherpa-onnx.

Strictly lazy: `sherpa_onnx` is never imported until local synthesis is invoked,
keeping idle RAM at 0 MB when TTS is off or routed to cloud providers.
Supports built-in official Russian Piper models and arbitrary drop-in
sherpa-onnx models (Piper, VITS, Kokoro, Matcha) placed in `bridge/models/tts/`.
"""

from __future__ import annotations

import array
import asyncio
import importlib.metadata
import importlib.util
import io
import json
import logging
import os
import re
import shutil
import tarfile
import tempfile
import wave
from collections import OrderedDict
from pathlib import Path
from typing import Any

import aiohttp

from services.tts.base import TTSAudio, TTSProvider

log = logging.getLogger("bridge.tts.sherpa")

SHERPA_RELEASE_BASE = "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models"

SHERPA_CATALOG: dict[str, dict[str, Any]] = {
    "ru_dmitri": {
        "id": "ru_dmitri",
        "label": "Dmitri (RU · Мужской · Piper)",
        "archive": "vits-piper-ru_RU-dmitri-medium.tar.bz2",
        "url": f"{SHERPA_RELEASE_BASE}/vits-piper-ru_RU-dmitri-medium.tar.bz2",
        "size_mb": 63,
        "lang": "ru",
    },
    "ru_irina": {
        "id": "ru_irina",
        "label": "Irina (RU · Женский · Piper)",
        "archive": "vits-piper-ru_RU-irina-medium.tar.bz2",
        "url": f"{SHERPA_RELEASE_BASE}/vits-piper-ru_RU-irina-medium.tar.bz2",
        "size_mb": 63,
        "lang": "ru",
    },
    "ru_denis": {
        "id": "ru_denis",
        "label": "Denis (RU · Мужской · Piper)",
        "archive": "vits-piper-ru_RU-denis-medium.tar.bz2",
        "url": f"{SHERPA_RELEASE_BASE}/vits-piper-ru_RU-denis-medium.tar.bz2",
        "size_mb": 63,
        "lang": "ru",
    },
    "ru_ruslan": {
        "id": "ru_ruslan",
        "label": "Ruslan (RU · Мужской · Piper)",
        "archive": "vits-piper-ru_RU-ruslan-medium.tar.bz2",
        "url": f"{SHERPA_RELEASE_BASE}/vits-piper-ru_RU-ruslan-medium.tar.bz2",
        "size_mb": 63,
        "lang": "ru",
    },
}

DEFAULT_SHERPA_VOICE = "ru_dmitri"
_SAFE_VOICE_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")
_MAX_ARCHIVE_BYTES = 512 * 1024 * 1024  # 512 MB hard ceiling for downloaded models


def has_sherpa_onnx() -> bool:
    """Check whether sherpa-onnx is installed without eagerly importing it."""
    return importlib.util.find_spec("sherpa_onnx") is not None


def get_sherpa_version() -> str | None:
    """Return installed sherpa-onnx distribution version without importing the native module."""
    try:
        return importlib.metadata.version("sherpa-onnx")
    except importlib.metadata.PackageNotFoundError:
        return None


def _is_v2_plus(version: str | None) -> bool:
    if not version:
        return False
    head = version.split(".", 1)[0]
    return head.isdigit() and int(head) >= 2


def is_safe_voice_id(voice_id: str) -> bool:
    """Validate that a local voice/model directory identifier cannot traverse paths."""
    return bool(voice_id and _SAFE_VOICE_ID_RE.match(voice_id) and ".." not in voice_id)


def pcm_float_to_wav(samples: Any, sample_rate: int) -> bytes:
    """Convert iterable of float32 samples [-1.0, 1.0] to 16-bit mono WAV bytes using stdlib."""
    pcm = array.array("h")
    for s in samples:
        val = float(s)
        if val > 1.0:
            val = 1.0
        elif val < -1.0:
            val = -1.0
        pcm.append(int(round(val * 32767.0)))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(int(sample_rate))
        wf.writeframes(pcm.tobytes())
    return buf.getvalue()


def safe_extract_tar(archive_path: Path, dest_dir: Path) -> None:
    """Safely extract a tar/tar.bz2/tar.gz archive into *dest_dir*, guarding against TarSlip.

    If all archive members live under a single top-level directory (typical for
    sherpa-onnx release tarballs), strips that single wrapper directory cleanly.
    """
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest_dir.resolve()

    with tarfile.open(archive_path, "r:*") as tf:
        members = tf.getmembers()
        if not members:
            raise ValueError("archive is empty")

        # Validate every member before extracting anything
        top_levels: set[str] = set()
        validated: list[tuple[tarfile.TarInfo, tuple[str, ...]]] = []
        for m in members:
            if m.issym() or m.islnk() or m.isdev() or m.isfifo():
                raise ValueError(f"unsupported archive member type: {m.name}")
            raw_parts = Path(m.name).parts
            clean_parts = tuple(p for p in raw_parts if p not in ("", "."))
            if not clean_parts:
                continue
            if Path(m.name).is_absolute() or any(p == ".." for p in clean_parts):
                raise ValueError(f"unsafe path in archive: {m.name}")
            top_levels.add(clean_parts[0])
            validated.append((m, clean_parts))

        strip_prefix = len(top_levels) == 1 and any(len(parts) > 1 for _, parts in validated)

        for m, parts in validated:
            rel_parts = parts[1:] if strip_prefix else parts
            if not rel_parts:
                continue
            target = (dest_dir / Path(*rel_parts)).resolve()
            try:
                target.relative_to(dest_resolved)
            except ValueError as exc:
                raise ValueError(f"archive member escapes destination: {m.name}") from exc

            if m.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif m.isfile():
                target.parent.mkdir(parents=True, exist_ok=True)
                extracted = tf.extractfile(m)
                if extracted is None:
                    continue
                with extracted, open(target, "wb") as out:
                    shutil.copyfileobj(extracted, out)


def detect_model_spec(model_dir: Path) -> dict[str, Any] | None:
    """Inspect a local directory and infer a sherpa-onnx model specification.

    Supports Piper/VITS, Kokoro, and Matcha models plus optional `manifest.json`.
    """
    if not model_dir.exists() or not model_dir.is_dir():
        return None

    manifest: dict[str, Any] = {}
    manifest_path = model_dir / "manifest.json"
    if manifest_path.is_file():
        try:
            loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                manifest = loaded
        except Exception:
            log.warning("sherpa: invalid manifest.json in %s", model_dir)

    onnx_files = sorted(p for p in model_dir.glob("*.onnx") if p.is_file())
    if not onnx_files:
        # Also allow a single nested directory (e.g. manual user extraction)
        subdirs = [d for d in model_dir.iterdir() if d.is_dir() and d.name != "espeak-ng-data"]
        if len(subdirs) == 1:
            nested = detect_model_spec(subdirs[0])
            if nested is not None:
                if manifest.get("label"):
                    nested["label"] = str(manifest["label"])
                if "sid" in manifest:
                    nested["sid"] = int(manifest["sid"])
                return nested
        return None

    tokens = model_dir / str(manifest.get("tokens") or "tokens.txt")
    if not tokens.is_file():
        return None

    data_dir = model_dir / str(manifest.get("data_dir") or "espeak-ng-data")
    lexicon = model_dir / str(manifest.get("lexicon") or "lexicon.txt")
    voices_bin = model_dir / str(manifest.get("voices") or "voices.bin")

    kind = str(manifest.get("kind") or "").strip().lower()
    if not kind:
        if voices_bin.is_file():
            kind = "kokoro"
        elif any("vocoder" in p.name.lower() or "vocos" in p.name.lower() for p in onnx_files) and len(onnx_files) >= 2:
            kind = "matcha"
        else:
            kind = "vits"

    spec: dict[str, Any] = {
        "kind": kind,
        "dir": model_dir,
        "tokens": tokens,
        "data_dir": data_dir if data_dir.is_dir() else None,
        "lexicon": lexicon if lexicon.is_file() else None,
        "sid": int(manifest.get("sid", 0)),
        "label": str(manifest.get("label") or "").strip(),
    }

    if kind == "kokoro":
        model_file = model_dir / str(manifest.get("model") or onnx_files[0].name)
        if not model_file.is_file() or not voices_bin.is_file():
            return None
        spec["model"] = model_file
        spec["voices"] = voices_bin
    elif kind == "matcha":
        vocoder = next(
            (p for p in onnx_files if "vocoder" in p.name.lower() or "vocos" in p.name.lower()),
            None,
        )
        acoustic = next((p for p in onnx_files if p != vocoder), None)
        if manifest.get("vocoder"):
            vocoder = model_dir / str(manifest["vocoder"])
        if manifest.get("model"):
            acoustic = model_dir / str(manifest["model"])
        if not vocoder or not acoustic or not vocoder.is_file() or not acoustic.is_file():
            return None
        spec["acoustic_model"] = acoustic
        spec["vocoder"] = vocoder
    else:
        model_file = model_dir / str(manifest.get("model") or onnx_files[0].name)
        if not model_file.is_file():
            return None
        spec["model"] = model_file

    return spec


class SherpaTTSProvider(TTSProvider):
    """Local offline neural TTS provider using sherpa-onnx on CPU."""

    provider_id = "sherpa"
    label = "Sherpa-ONNX (Локальный CPU)"
    is_local = True
    supports_emotions = False

    def __init__(self, models_dir: Path, max_loaded_models: int = 2) -> None:
        self.models_dir = Path(models_dir)
        self.max_loaded_models = max(1, int(max_loaded_models))
        self._cache: OrderedDict[tuple[str, int], tuple[Any, dict[str, Any]]] = OrderedDict()
        self._install_locks: dict[str, asyncio.Lock] = {}
        self._installing: set[str] = set()

    def is_available(self) -> bool:
        return has_sherpa_onnx()

    def discover_installed_models(self) -> dict[str, dict[str, Any]]:
        """Scan *models_dir* for ready sherpa-onnx models (catalog + custom drop-in)."""
        found: dict[str, dict[str, Any]] = {}
        if not self.models_dir.exists() or not self.models_dir.is_dir():
            return found

        for entry in sorted(self.models_dir.iterdir()):
            if not entry.is_dir() or entry.name.startswith("."):
                continue
            spec = detect_model_spec(entry)
            if spec is None:
                continue
            vid = entry.name
            cat = SHERPA_CATALOG.get(vid)
            label = spec.get("label") or (cat["label"] if cat else f"{vid} (Custom · {spec['kind'].upper()})")
            spec["id"] = vid
            spec["label"] = label
            spec["is_custom"] = cat is None
            found[vid] = spec
        return found

    def list_voices(self) -> dict[str, str]:
        return {vid: spec["label"] for vid, spec in self.discover_installed_models().items()}

    def get_catalog_status(self) -> list[dict[str, Any]]:
        """Return catalog items plus any custom user models found in models_dir."""
        installed = self.discover_installed_models()
        items: list[dict[str, Any]] = []
        for vid, meta in SHERPA_CATALOG.items():
            items.append(
                {
                    "id": vid,
                    "label": meta["label"],
                    "size_mb": meta["size_mb"],
                    "lang": meta["lang"],
                    "installed": vid in installed,
                    "installing": vid in self._installing,
                    "is_custom": False,
                }
            )
        for vid, spec in installed.items():
            if vid not in SHERPA_CATALOG:
                items.append(
                    {
                        "id": vid,
                        "label": spec["label"],
                        "size_mb": None,
                        "lang": "custom",
                        "installed": True,
                        "installing": False,
                        "is_custom": True,
                        "kind": spec["kind"],
                    }
                )
        return items

    def get_status(self) -> dict[str, Any]:
        installed = self.discover_installed_models()
        available = self.is_available()
        version = get_sherpa_version() if available else None
        compat_warn = None
        if _is_v2_plus(version):
            compat_warn = (
                f"sherpa-onnx {version} dropped built-in espeak-ng for Piper models; "
                "install sherpa-onnx>=1.10,<2 via requirements-local-tts.txt"
            )
        return {
            "id": self.provider_id,
            "label": self.label,
            "is_local": self.is_local,
            "supports_emotions": self.supports_emotions,
            "available": available,
            "version": version,
            "compat_warning": compat_warn,
            "ready": available and bool(installed) and compat_warn is None,
            "voices": {vid: spec["label"] for vid, spec in installed.items()},
            "models_dir": str(self.models_dir),
            "installed_count": len(installed),
            "loaded_count": len(self._cache),
            "catalog": self.get_catalog_status(),
        }

    def _build_offline_tts(self, spec: dict[str, Any], num_threads: int) -> Any:
        """Instantiate sherpa_onnx.OfflineTts for a detected model spec (runs in worker thread)."""
        import sherpa_onnx

        ver = getattr(sherpa_onnx, "__version__", None) or get_sherpa_version()
        if _is_v2_plus(ver) and spec.get("data_dir") and not spec.get("lexicon"):
            log.warning(
                "sherpa: installed sherpa-onnx %s dropped built-in espeak-ng required by Piper "
                "models; run `pip install --only-binary=:all: -r bridge/requirements-local-tts.txt` "
                "to install sherpa-onnx>=1.10,<2",
                ver,
            )

        kind = spec["kind"]
        if kind == "kokoro":
            kokoro_kwargs: dict[str, Any] = {
                "model": str(spec["model"]),
                "voices": str(spec["voices"]),
                "tokens": str(spec["tokens"]),
            }
            if spec.get("data_dir"):
                kokoro_kwargs["data_dir"] = str(spec["data_dir"])
            if spec.get("lexicon"):
                kokoro_kwargs["lexicon"] = str(spec["lexicon"])
            model_cfg = sherpa_onnx.OfflineTtsModelConfig(
                kokoro=sherpa_onnx.OfflineTtsKokoroModelConfig(**kokoro_kwargs),
                num_threads=num_threads,
                provider="cpu",
            )
        elif kind == "matcha":
            matcha_kwargs: dict[str, Any] = {
                "acoustic_model": str(spec["acoustic_model"]),
                "vocoder": str(spec["vocoder"]),
                "tokens": str(spec["tokens"]),
            }
            if spec.get("data_dir"):
                matcha_kwargs["data_dir"] = str(spec["data_dir"])
            if spec.get("lexicon"):
                matcha_kwargs["lexicon"] = str(spec["lexicon"])
            model_cfg = sherpa_onnx.OfflineTtsModelConfig(
                matcha=sherpa_onnx.OfflineTtsMatchaModelConfig(**matcha_kwargs),
                num_threads=num_threads,
                provider="cpu",
            )
        else:
            vits_kwargs: dict[str, Any] = {
                "model": str(spec["model"]),
                "tokens": str(spec["tokens"]),
            }
            if spec.get("data_dir"):
                vits_kwargs["data_dir"] = str(spec["data_dir"])
            if spec.get("lexicon"):
                vits_kwargs["lexicon"] = str(spec["lexicon"])
            model_cfg = sherpa_onnx.OfflineTtsModelConfig(
                vits=sherpa_onnx.OfflineTtsVitsModelConfig(**vits_kwargs),
                num_threads=num_threads,
                provider="cpu",
            )

        tts_cfg = sherpa_onnx.OfflineTtsConfig(model=model_cfg, max_num_sentences=1)
        return sherpa_onnx.OfflineTts(tts_cfg)

    def _get_or_load_engine(self, voice_id: str, spec: dict[str, Any], num_threads: int) -> tuple[Any, dict[str, Any]]:
        key = (voice_id, num_threads)
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]

        engine = self._build_offline_tts(spec, num_threads)
        self._cache[key] = (engine, spec)
        while len(self._cache) > self.max_loaded_models:
            evicted_key, _ = self._cache.popitem(last=False)
            log.debug("sherpa: evicted cached model %s from RAM", evicted_key)
        return engine, spec

    def _synthesize_sync(
        self,
        text: str,
        voice_id: str,
        spec: dict[str, Any],
        speed: float,
        num_threads: int,
    ) -> bytes | None:
        engine, loaded_spec = self._get_or_load_engine(voice_id, spec, num_threads)
        sid = int(loaded_spec.get("sid", 0))
        audio = engine.generate(text, sid=sid, speed=speed)
        samples = getattr(audio, "samples", None)
        sample_rate = getattr(audio, "sample_rate", 0)
        if samples is None or len(samples) == 0 or not sample_rate:
            return None
        return pcm_float_to_wav(samples, int(sample_rate))

    async def synthesize(
        self,
        text: str,
        voice: str,
        speed: str = "1.0",
        emotion: str = "neutral",
        cfg: dict[str, Any] | None = None,
    ) -> TTSAudio | None:
        if not self.is_available():
            log.warning("sherpa: sherpa-onnx package is not installed")
            return None

        installed = self.discover_installed_models()
        if not installed:
            log.warning("sherpa: no local voice models installed in %s", self.models_dir)
            return None

        tts_cfg = cfg or {}
        resolved = voice if voice in installed else str(tts_cfg.get("local_voice") or "")
        if resolved not in installed:
            resolved = DEFAULT_SHERPA_VOICE if DEFAULT_SHERPA_VOICE in installed else next(iter(installed))

        try:
            speed_val = max(0.5, min(2.0, float(speed)))
        except (ValueError, TypeError):
            speed_val = 1.0

        try:
            num_threads = max(1, min(8, int(tts_cfg.get("local_threads", 2))))
        except (ValueError, TypeError):
            num_threads = 2

        try:
            wav_bytes = await asyncio.to_thread(
                self._synthesize_sync,
                text,
                resolved,
                installed[resolved],
                speed_val,
                num_threads,
            )
        except Exception as exc:
            log.warning("sherpa: synthesis failed for voice=%s: %s", resolved, exc)
            return None

        if not wav_bytes:
            return None
        return TTSAudio(data=wav_bytes, mime="audio/wav", provider=self.provider_id, voice=resolved)

    def unload(self) -> None:
        if self._cache:
            log.info("sherpa: unloading %d cached model(s) from RAM", len(self._cache))
            self._cache.clear()

    def unload_voice(self, voice_id: str) -> None:
        stale = [k for k in self._cache if k[0] == voice_id]
        for k in stale:
            self._cache.pop(k, None)

    async def install_model(self, voice_id: str) -> dict[str, Any]:
        """Download and safely extract an official catalog model into models_dir."""
        if voice_id not in SHERPA_CATALOG:
            raise ValueError(f"unknown sherpa catalog voice: {voice_id}")
        if not is_safe_voice_id(voice_id):
            raise ValueError("invalid voice_id")

        lock = self._install_locks.setdefault(voice_id, asyncio.Lock())
        async with lock:
            self.models_dir.mkdir(parents=True, exist_ok=True)
            target_dir = self.models_dir / voice_id
            if detect_model_spec(target_dir) is not None:
                return {"ok": True, "voice_id": voice_id, "already_installed": True}

            meta = SHERPA_CATALOG[voice_id]
            self._installing.add(voice_id)
            tmp_dir = Path(tempfile.mkdtemp(prefix=f".sherpa-dl-{voice_id}-", dir=self.models_dir))
            archive_file = tmp_dir / meta["archive"]
            extract_dir = tmp_dir / "extracted"
            try:
                log.info("sherpa: downloading model %s from %s", voice_id, meta["url"])
                timeout = aiohttp.ClientTimeout(total=600, connect=20, sock_read=60)
                total_bytes = 0
                async with aiohttp.ClientSession(timeout=timeout) as session:
                    async with session.get(meta["url"]) as resp:
                        if resp.status != 200:
                            raise RuntimeError(f"download failed with HTTP {resp.status}")
                        with open(archive_file, "wb") as out:
                            async for chunk in resp.content.iter_chunked(64 * 1024):
                                total_bytes += len(chunk)
                                if total_bytes > _MAX_ARCHIVE_BYTES:
                                    raise ValueError("downloaded model exceeds 512 MB safety limit")
                                out.write(chunk)

                await asyncio.to_thread(safe_extract_tar, archive_file, extract_dir)
                if detect_model_spec(extract_dir) is None:
                    raise ValueError("extracted archive does not contain a valid sherpa-onnx TTS model")

                self.unload_voice(voice_id)
                if target_dir.exists():
                    shutil.rmtree(target_dir)
                os.replace(extract_dir, target_dir)
                log.info("sherpa: installed model %s (%d bytes downloaded)", voice_id, total_bytes)
                return {"ok": True, "voice_id": voice_id, "bytes": total_bytes}
            finally:
                self._installing.discard(voice_id)
                shutil.rmtree(tmp_dir, ignore_errors=True)

    def remove_model(self, voice_id: str) -> bool:
        """Unload and delete a local model directory inside models_dir."""
        if not is_safe_voice_id(voice_id):
            raise ValueError("invalid voice_id")
        target = (self.models_dir / voice_id).resolve()
        root_resolved = self.models_dir.resolve()
        try:
            target.relative_to(root_resolved)
        except ValueError as exc:
            raise ValueError("invalid model path") from exc
        if not target.exists() or not target.is_dir():
            return False
        self.unload_voice(voice_id)
        shutil.rmtree(target)
        log.info("sherpa: removed local model %s", voice_id)
        return True
