#!/usr/bin/env python3
"""Generate grayscale transition masks for OBS Stinger (Track Matte -> Mask).

Pure Python (no Pillow / numpy). Writes raw grayscale frames piped to ffmpeg.

A mask is grayscale video:
  * black  (0)   -> show scene A
  * white  (255) -> show scene B
  * gray   (mid) -> blend A / B

OBS mixes the *live rendered pixels* of both scenes per this map - no alpha
codecs, no Playwright, no heavy dependencies. Output is small H.264 MP4.

Usage:
    python tools/generate_mattes.py --effect doom-melt \
        --out src/transitions/doom-melt.mp4 --duration-ms 800
    python tools/generate_mattes.py --effect all
"""

from __future__ import annotations

import argparse
import math
import os
import random
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

WIDTH = 1920
HEIGHT = 1080
FPS = 60

DEFAULT_DURATIONS_MS = {
    "doom-melt": 800,
    "datamosh": 600,
    "scanline": 400,
}


def _progress(t: float, duration_ms: int) -> float:
    if duration_ms <= 0:
        return 1.0
    return max(0.0, min(1.0, t / (duration_ms / 1000.0)))


def doom_melt_frame(
    t: float,
    duration_ms: int,
    width: int = WIDTH,
    height: int = HEIGHT,
    seed: int = 0xDEAD,
    fps: int = FPS,
) -> bytes:
    """Doom (1993) level-load melt: columns drip down revealing scene B.

    160 columns partitioned evenly across width; each column finishes between
    45% and 98% of duration. One "quirk" column lags to 98% on purpose.
    """
    progress = _progress(t, duration_ms)
    total_bytes = width * height
    if progress <= 0.0:
        return bytes(total_bytes)
    if progress >= 1.0:
        return bytes([255]) * total_bytes

    cols = 160
    rng = random.Random(seed)
    finish_times = [0.45 + rng.random() * 0.53 for _ in range(cols)]
    quirk_col = rng.randint(0, cols - 1)
    finish_times[quirk_col] = 0.98

    buf = bytearray(total_bytes)
    for c in range(cols):
        ft = finish_times[c]
        if progress >= ft:
            reveal_h = height
        else:
            reveal_h = min(height, int(height * progress / max(ft, 0.001)))
        if reveal_h <= 0:
            continue

        x_start = (c * width) // cols
        x_end = ((c + 1) * width) // cols
        seg_w = x_end - x_start
        if seg_w <= 0:
            continue
        white_seg = bytes([255]) * seg_w
        for y in range(reveal_h):
            base = y * width + x_start
            buf[base : base + seg_w] = white_seg

    return bytes(buf)


def datamosh_frame(
    t: float,
    duration_ms: int,
    width: int = WIDTH,
    height: int = HEIGHT,
    seed: int = 0xC0DE,
    fps: int = FPS,
) -> bytes:
    """Datamosh-style block corruption: 40x40px blocks flip A->B in random order.

    ~15% of blocks glitch back briefly during 0.70 < progress < 0.92 so the
    ending frames always settle cleanly to solid white (scene B).
    """
    progress = _progress(t, duration_ms)
    total_bytes = width * height
    if progress <= 0.0:
        return bytes(total_bytes)
    if progress >= 1.0:
        return bytes([255]) * total_bytes

    bw, bh = 40, 40
    cols = math.ceil(width / bw)
    rows = math.ceil(height / bh)

    rng = random.Random(seed)
    switch_times = [[rng.random() for _ in range(cols)] for _ in range(rows)]

    glitch_blocks = set()
    for _ in range(int(cols * rows * 0.15)):
        glitch_blocks.add((rng.randint(0, rows - 1), rng.randint(0, cols - 1)))

    in_glitch_window = 0.70 < progress < 0.92 and (int(progress * max(1, fps)) % 4) < 2
    buf = bytearray(total_bytes)
    white_cache: dict[int, bytes] = {}

    for r in range(rows):
        y0 = r * bh
        y1 = min((r + 1) * bh, height)
        for c in range(cols):
            if progress < switch_times[r][c]:
                continue
            if in_glitch_window and (r, c) in glitch_blocks:
                continue

            x0 = c * bw
            x1 = min((c + 1) * bw, width)
            seg_w = x1 - x0
            white_seg = white_cache.get(seg_w)
            if white_seg is None:
                white_seg = bytes([255]) * seg_w
                white_cache[seg_w] = white_seg
            for y in range(y0, y1):
                base = y * width + x0
                buf[base : base + seg_w] = white_seg

    # Horizontal tear lines mid-transition
    if 0.30 < progress < 0.70:
        tear_row = int(height * (0.40 + 0.20 * math.sin(progress * 12.0)))
        if 0 <= tear_row < height:
            base = tear_row * width
            buf[base : base + width] = bytes(
                255 if ((tear_row + x) // 8) % 2 == 0 else 0 for x in range(width)
            )

    return bytes(buf)


def scanline_frame(
    t: float,
    duration_ms: int,
    width: int = WIDTH,
    height: int = HEIGHT,
    seed: int = 0,
    fps: int = FPS,
) -> bytes:
    """Clean horizontal scanline wipe top->bottom with a 4px leading edge."""
    progress = _progress(t, duration_ms)
    total_bytes = width * height
    if progress <= 0.0:
        return bytes(total_bytes)
    if progress >= 1.0:
        return bytes([255]) * total_bytes

    edge_h = 4
    fill_h = int((height + edge_h) * progress)
    buf = bytearray(total_bytes)

    solid_end = min(fill_h, height)
    if solid_end > 0:
        buf[0 : solid_end * width] = bytes([255]) * (solid_end * width)

    edge_start = max(0, fill_h - edge_h)
    if edge_start < solid_end:
        edge_len = (solid_end - edge_start) * width
        buf[edge_start * width : solid_end * width] = bytes([192]) * edge_len

    return bytes(buf)


EFFECTS = {
    "doom-melt": doom_melt_frame,
    "datamosh": datamosh_frame,
    "scanline": scanline_frame,
}


def generate_video(
    frame_func,
    out_path: Path,
    duration_ms: int,
    fps: int = FPS,
    width: int = WIDTH,
    height: int = HEIGHT,
    seed: int = 0,
) -> None:
    if not shutil.which("ffmpeg"):
        raise RuntimeError("ffmpeg not found in PATH")
    if duration_ms <= 0:
        raise ValueError("duration_ms must be > 0")
    if fps <= 0:
        raise ValueError("fps must be > 0")
    if width <= 0 or height <= 0 or width % 2 != 0 or height % 2 != 0:
        raise ValueError("width and height must be positive even integers for yuv420p")

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    num_frames = max(2, round((duration_ms * fps) / 1000))
    duration_sec = duration_ms / 1000.0

    fd, tmp_name = tempfile.mkstemp(prefix=f".{out_path.stem}.", suffix=".tmp.mp4", dir=out_path.parent)
    os.close(fd)
    tmp_path = Path(tmp_name)

    cmd = [
        "ffmpeg", "-y",
        "-f", "rawvideo",
        "-pix_fmt", "gray",
        "-s", f"{width}x{height}",
        "-r", str(fps),
        "-color_range", "pc",
        "-i", "-",
        "-c:v", "libx264",
        "-pix_fmt", "yuv420p",
        "-color_range", "pc",
        "-qp", "0",
        "-preset", "slow",
        "-movflags", "+faststart",
        "-an",
        str(tmp_path),
    ]

    try:
        with tempfile.TemporaryFile() as stderr_file:
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=stderr_file)
            assert proc.stdin is not None
            try:
                for i in range(num_frames):
                    t = (i / (num_frames - 1)) * duration_sec
                    frame = frame_func(t, duration_ms, width, height, seed=seed, fps=fps)
                    proc.stdin.write(frame)
            except BrokenPipeError:
                pass
            finally:
                try:
                    proc.stdin.close()
                except OSError:
                    pass

            returncode = proc.wait()
            if returncode != 0:
                stderr_file.seek(0)
                stderr = stderr_file.read().decode("utf-8", errors="replace")
                raise RuntimeError(f"ffmpeg exited {returncode}: {stderr}")
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, out_path)
    finally:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate OBS transition masks")
    parser.add_argument(
        "--effect",
        choices=list(EFFECTS) + ["all"],
        default="all",
        help="Effect to generate (default: all)",
    )
    parser.add_argument("--out", type=Path, help="Output MP4 path (required for single effect)")
    parser.add_argument(
        "--duration-ms",
        type=int,
        default=None,
        help="Override duration in milliseconds (default: per-effect 800/600/400)",
    )
    parser.add_argument("--fps", type=int, default=FPS, help="Frame rate")
    parser.add_argument("--width", type=int, default=WIDTH)
    parser.add_argument("--height", type=int, default=HEIGHT)
    parser.add_argument("--seed", type=int, default=0, help="RNG seed (0 = deterministic per effect)")
    args = parser.parse_args()

    if args.duration_ms is not None and args.duration_ms <= 0:
        print("error: --duration-ms must be > 0", file=sys.stderr)
        return 2
    if args.fps <= 0:
        print("error: --fps must be > 0", file=sys.stderr)
        return 2
    if args.width <= 0 or args.height <= 0 or args.width % 2 != 0 or args.height % 2 != 0:
        print("error: --width and --height must be positive even integers", file=sys.stderr)
        return 2

    effects = list(EFFECTS) if args.effect == "all" else [args.effect]
    default_seeds = {"doom-melt": 0xDEAD, "datamosh": 0xC0DE, "scanline": 0}
    for name in effects:
        seed = args.seed if args.seed else default_seeds[name]
        if args.effect != "all" and not args.out:
            print("error: --out required for single effect", file=sys.stderr)
            return 2

        out_path = args.out or Path(f"src/transitions/{name}.mp4")
        duration_ms = args.duration_ms if args.duration_ms is not None else DEFAULT_DURATIONS_MS[name]

        print(f"[generate] {name} -> {out_path} ({duration_ms} ms @ {args.fps} fps)")
        generate_video(EFFECTS[name], out_path, duration_ms, args.fps, args.width, args.height, seed=seed)

    print("[OK] masks generated")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
