"""Small filesystem helpers for atomic and permission-safe writes."""

import asyncio
import os
import sys
import tempfile
import time
from pathlib import Path


def atomic_write_bytes(path: Path, data: bytes, mode: int = 0o600) -> None:
    """Write a file in the same directory and atomically replace the destination."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, mode)
        attempts = 5 if sys.platform == "win32" else 1
        for attempt in range(attempts):
            try:
                os.replace(temporary, path)
                break
            except PermissionError:
                if attempt == attempts - 1:
                    raise
                time.sleep(0.02 * (attempt + 1))
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def atomic_write_text(path: Path, text: str, mode: int = 0o600) -> None:
    """Atomically write UTF-8 text."""
    atomic_write_bytes(path, text.encode("utf-8"), mode=mode)


async def async_atomic_write_bytes(path: Path, data: bytes, mode: int = 0o600) -> None:
    """Run atomic_write_bytes off the event loop."""
    await asyncio.to_thread(atomic_write_bytes, path, data, mode)


async def async_atomic_write_text(path: Path, text: str, mode: int = 0o600) -> None:
    """Run atomic_write_text off the event loop."""
    await asyncio.to_thread(atomic_write_text, path, text, mode)
