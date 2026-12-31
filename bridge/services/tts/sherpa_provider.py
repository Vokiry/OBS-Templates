"""Standard local CPU ONNX TTS provider powered by sherpa-onnx.

Strictly lazy: `sherpa_onnx` is never imported until local synthesis is invoked,
keeping idle RAM at 0 MB when TTS is off or routed to cloud providers.
Supports built-in official Russian Piper models and arbitrary drop-in
sherpa-onnx models (Piper, VITS, Kokoro, Matcha) placed in `bridge/models/tts/`.
"""

from __future__ import annotations

import array
import asyncio
import gc
import importlib.metadata
import importlib.util
import io
import json
import logging
import math
import os
import re
import shutil
import sys
import tarfile
import tempfile
import threading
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
_MAX_ARCHIVE_BYTES = 512 * 1024 * 1024  # 512 MB hard ceiling for downloaded archives
_MAX_TAR_MEMBERS = 4096
_MAX_TAR_FILE_BYTES = 512 * 1024 * 1024
_MAX_TAR_TOTAL_BYTES = 1024 * 1024 * 1024  # 1 GB decompressed ceiling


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
    """Convert iterable of float32 samples [-1.0, 1.0] to 16-bit little-endian mono WAV bytes."""
    pcm = array.array("h")
    for s in samples:
        val = float(s)
        if not math.isfinite(val):
            val = 0.0
        elif val > 1.0:
            val = 1.0
        elif val < -1.0:
            val = -1.0
        pcm.append(int(round(val * 32767.0)))
    if sys.byteorder == "big":
        pcm.byteswap()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(int(sample_rate))
        wf.writeframes(pcm.tobytes())
    return buf.getvalue()


def safe_extract_tar(archive_path: Path, dest_dir: Path) -> None:
    """Safely extract a tar/tar.bz2/tar.gz archive into *dest_dir*, guarding against TarSlip & bombs."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest_dir.resolve()

    with tarfile.open(archive_path, "r:*") as tf:
        members = tf.getmembers()
        if not members:
            raise ValueError("archive is empty")
        if len(members) > _MAX_TAR_MEMBERS:
            raise ValueError(f"archive has too many members ({len(members)} > {_MAX_TAR_MEMBERS})")

        top_levels: set[str] = set()
        validated: list[tuple[tarfile.TarInfo, tuple[str, ...]]] = []
        for m in members:
            if not (m.isfile() or m.isdir()):
                raise ValueError(f"unsupported archive member type: {m.name}")
            if any(ord(ch) < 0x20 or ch == "\\" for ch in m.name):
                raise ValueError(f"unsafe path in archive: {m.name}")
            if m.isfile() and m.size > _MAX_TAR_FILE_BYTES:
                raise ValueError(f"archive member too large: {m.name}")
            raw_parts = Path(m.name).parts
            clean_parts = tuple(p for p in raw_parts if p not in ("", "."))
            if not clean_parts:
                continue
            if Path(m.name).is_absolute() or any(p == ".." for p in clean_parts):
                raise ValueError(f"unsafe path in archive: {m.name}")
            top_levels.add(clean_parts[0])
            validated.append((m, clean_parts))

        strip_prefix = len(top_levels) == 1 and any(len(parts) > 1 for _, parts in validated)
        total_written = 0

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
                file_written = 0
                with extracted, open(target, "wb") as out:
                    while True:
                        chunk = extracted.read(65536)
                        if not chunk:
                            break
                        file_written += len(chunk)
                        total_written += len(chunk)
                        if file_written > _MAX_TAR_FILE_BYTES:
                            raise ValueError(f"archive member exceeded size limit: {m.name}")
                        if total_written > _MAX_TAR_TOTAL_BYTES:
                            raise ValueError("archive exceeded total decompressed size limit")
                        out.write(chunk)


def _safe_manifest_path(model_dir: Path, raw_rel: Any) -> Path | None:
    rel = str(raw_rel or "").strip()
    if not rel or any(ord(ch) < 0x20 or ch == "\\" for ch in rel):
        return None
    root_resolved = model_dir.resolve()
    candidate = (model_dir / rel).resolve()
    try:
        candidate.relative_to(root_resolved)
    except ValueError:
        log.warning("sherpa: blocked manifest path traversal %r in %s", rel, model_dir)
        return None
    return candidate


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        if isinstance(val, bool):
            return default
        return int(val)
    except (TypeError, ValueError):
        return default


def detect_model_spec(model_dir: Path, *, _depth: int = 0) -> dict[str, Any] | None:
    """Inspect a local directory and infer a sherpa-onnx model specification.

    Supports Piper/VITS, Kokoro, and Matcha models plus optional `manifest.json`.
    """
    if _depth > 1 or not model_dir.exists() or not model_dir.is_dir() or model_dir.is_symlink():
        return None

    manifest: dict[str, Any] = {}
    manifest_path = model_dir / "manifest.json"
    if manifest_path.is_file() and not manifest_path.is_symlink():
        try:
            loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                manifest = loaded
        except Exception:
            log.warning("sherpa: invalid manifest.json in %s", model_dir)

    onnx_files = sorted(p for p in model_dir.glob("*.onnx") if p.is_file() and not p.is_symlink())
    if not onnx_files:
        subdirs = [
            d
            for d in model_dir.iterdir()
            if d.is_dir() and not d.is_symlink() and d.name != "espeak-ng-data"
        ]
        if len(subdirs) == 1 and _depth < 1:
            nested = detect_model_spec(subdirs[0], _depth=_depth + 1)
            if nested is not None:
                if manifest.get("label"):
                    nested["label"] = str(manifest["label"])
                if "sid" in manifest:
                    nested["sid"] = _safe_int(manifest.get("sid"), 0)
                return nested
        return None

    tokens = _safe_manifest_path(model_dir, manifest.get("tokens") or "tokens.txt")
    if tokens is None or not tokens.is_file():
        return None

    data_dir = _safe_manifest_path(model_dir, manifest.get("data_dir") or "espeak-ng-data")
    lexicon = _safe_manifest_path(model_dir, manifest.get("lexicon") or "lexicon.txt")
    voices_bin = _safe_manifest_path(model_dir, manifest.get("voices") or "voices.bin")

    kind = str(manifest.get("kind") or "").strip().lower()
    if not kind:
        if voices_bin is not None and voices_bin.is_file():
            kind = "kokoro"
        elif any("vocoder" in p.name.lower() or "vocos" in p.name.lower() for p in onnx_files) and len(onnx_files) >= 2:
            kind = "matcha"
        else:
            kind = "vits"

    spec: dict[str, Any] = {
        "kind": kind,
        "dir": model_dir,
        "tokens": tokens,
        "data_dir": data_dir if (data_dir is not None and data_dir.is_dir()) else None,
        "lexicon": lexicon if (lexicon is not None and lexicon.is_file()) else None,
        "sid": _safe_int(manifest.get("sid", 0), 0),
        "label": str(manifest.get("label") or "").strip(),
    }

    if kind == "kokoro":
        model_file = _safe_manifest_path(model_dir, manifest.get("model") or onnx_files[0].name)
        if model_file is None or not model_file.is_file() or voices_bin is None or not voices_bin.is_file():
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
            vocoder = _safe_manifest_path(model_dir, manifest["vocoder"])
        if manifest.get("model"):
            acoustic = _safe_manifest_path(model_dir, manifest["model"])
        if not vocoder or not acoustic or not vocoder.is_file() or not acoustic.is_file():
            return None
        spec["acoustic_model"] = acoustic
        spec["vocoder"] = vocoder
    else:
        model_file = _safe_manifest_path(model_dir, manifest.get("model") or onnx_files[0].name)
        if model_file is None or not model_file.is_file():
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
        self._engine_lock = threading.RLock()
        self._unload_epoch: int = 0
        self._install_locks: dict[str, asyncio.Lock] = {}
        self._installing: set[str] = set()
        self._models_cache: tuple[int, dict[str, dict[str, Any]]] | None = None

    def is_available(self, cfg: dict[str, Any] | None = None) -> bool:
        return has_sherpa_onnx()

    def _invalidate_models_cache(self) -> None:
        self._models_cache = None

    def discover_installed_models(self, *, use_cache: bool = True) -> dict[str, dict[str, Any]]:
        """Scan *models_dir* for ready sherpa-onnx models (cached by directory mtime_ns)."""
        if not self.models_dir.exists() or not self.models_dir.is_dir():
            self._models_cache = None
            return {}

        try:
            dir_mtime = self.models_dir.stat().st_mtime_ns
        except OSError:
            dir_mtime = 0
        if use_cache and self._models_cache is not None and self._models_cache[0] == dir_mtime:
            return dict(self._models_cache[1])

        found: dict[str, dict[str, Any]] = {}
        for entry in sorted(self.models_dir.iterdir()):
            if not entry.is_dir() or entry.is_symlink() or entry.name.startswith("."):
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

        self._models_cache = (dir_mtime, found)
        return dict(found)

    def list_voices(self) -> dict[str, str]:
        return {vid: spec["label"] for vid, spec in self.discover_installed_models().items()}

    def get_catalog_status(
        self, installed: dict[str, dict[str, Any]] | None = None
    ) -> list[dict[str, Any]]:
        """Return catalog items plus any custom user models found in models_dir."""
        active_installed = installed if installed is not None else self.discover_installed_models()
        items: list[dict[str, Any]] = []
        for vid, meta in SHERPA_CATALOG.items():
            items.append(
                {
                    "id": vid,
                    "label": meta["label"],
                    "size_mb": meta["size_mb"],
                    "lang": meta["lang"],
                    "installed": vid in active_installed,
                    "installing": vid in self._installing,
                    "is_custom": False,
                }
            )
        for vid, spec in active_installed.items():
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
        needs_espeak = (not installed) or any(
            spec.get("data_dir") and not spec.get("lexicon") for spec in installed.values()
        )
        compat_warn = None
        if _is_v2_plus(version) and needs_espeak:
            compat_warn = (
                f"sherpa-onnx {version} dropped built-in espeak-ng for Piper models; "
                "install sherpa-onnx>=1.10,<2 via requirements-local-tts.txt"
            )
        loaded_mod = sys.modules.get("sherpa_onnx")
        loaded_ver = getattr(loaded_mod, "__version__", None) if loaded_mod is not None else None
        restart_required = bool(loaded_ver and version and loaded_ver != version)

        with self._engine_lock:
            loaded_count = len(self._cache)

        return {
            "id": self.provider_id,
            "label": self.label,
            "is_local": self.is_local,
            "supports_emotions": self.supports_emotions,
            "available": available,
            "version": version,
            "restart_required": restart_required,
            "compat_warning": compat_warn,
            "ready": available and bool(installed) and compat_warn is None,
            "voices": {vid: spec["label"] for vid, spec in installed.items()},
            "models_dir": str(self.models_dir),
            "installed_count": len(installed),
            "loaded_count": loaded_count,
            "catalog": self.get_catalog_status(installed=installed),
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

    def _synthesize_sync(
        self,
        text: str,
        voice_id: str,
        spec: dict[str, Any],
        speed: float,
        num_threads: int,
    ) -> bytes | None:
        key = (voice_id, num_threads)
        # Serialize espeak-ng/ONNX engine access & cache mutations across worker/event-loop threads
        with self._engine_lock:
            if key in self._cache:
                self._cache.move_to_end(key)
                engine, loaded_spec = self._cache[key]
            else:
                epoch_before = self._unload_epoch
                engine = self._build_offline_tts(spec, num_threads)
                if epoch_before != self._unload_epoch:
                    del engine
                    return None
                loaded_spec = spec
                self._cache[key] = (engine, loaded_spec)
                while len(self._cache) > self.max_loaded_models:
                    evicted_key, _ = self._cache.popitem(last=False)
                    log.debug("sherpa: evicted cached model %s from RAM", evicted_key)

            sid = _safe_int(loaded_spec.get("sid", 0), 0)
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
        with self._engine_lock:
            self._unload_epoch += 1
            if self._cache:
                log.info("sherpa: unloading %d cached model(s) from RAM", len(self._cache))
                self._cache.clear()
                gc.collect()

    def unload_voice(self, voice_id: str) -> None:
        with self._engine_lock:
            self._unload_epoch += 1
            stale = [k for k in self._cache if k[0] == voice_id]
            for k in stale:
                self._cache.pop(k, None)
            if stale:
                gc.collect()

    def evict_except(self, keep_voice: str, keep_threads: int) -> None:
        """Evict cached engines that do not match the newly configured (voice, threads) pair."""
        keep_key = (keep_voice, keep_threads)
        with self._engine_lock:
            stale = [k for k in self._cache if k != keep_key]
            for k in stale:
                self._cache.pop(k, None)
            if stale:
                gc.collect()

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
                        if resp.url.scheme != "https":
                            raise RuntimeError("refusing non-HTTPS redirect during model download")
                        if resp.status != 200:
                            raise RuntimeError(f"download failed with HTTP {resp.status}")
                        cl = resp.content_length
                        if cl is not None and cl > _MAX_ARCHIVE_BYTES:
                            raise ValueError("model archive exceeds 512 MB safety limit")
                        with open(archive_file, "wb") as out:
                            async for chunk in resp.content.iter_chunked(64 * 1024):
                                total_bytes += len(chunk)
                                if total_bytes > _MAX_ARCHIVE_BYTES:
                                    raise ValueError("downloaded model exceeds 512 MB safety limit")
                                await asyncio.to_thread(out.write, chunk)

                await asyncio.to_thread(safe_extract_tar, archive_file, extract_dir)
                if await asyncio.to_thread(detect_model_spec, extract_dir) is None:
                    raise ValueError("extracted archive does not contain a valid sherpa-onnx TTS model")

                def _swap_dir() -> None:
                    with self._engine_lock:
                        self.unload_voice(voice_id)
                        if target_dir.exists():
                            shutil.rmtree(target_dir)
                        os.replace(extract_dir, target_dir)
                        self._invalidate_models_cache()

                await asyncio.to_thread(_swap_dir)
                log.info("sherpa: installed model %s (%d bytes downloaded)", voice_id, total_bytes)
                return {"ok": True, "voice_id": voice_id, "bytes": total_bytes}
            finally:
                self._installing.discard(voice_id)
                await asyncio.to_thread(shutil.rmtree, tmp_dir, True)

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
        with self._engine_lock:
            self.unload_voice(voice_id)
            shutil.rmtree(target)
            self._invalidate_models_cache()
        log.info("sherpa: removed local model %s", voice_id)
        return True
