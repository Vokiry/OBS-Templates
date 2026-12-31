"""Tests for grayscale OBS transition matte generator."""

from __future__ import annotations

import pytest

from tools.generate_mattes import EFFECTS, generate_video


@pytest.mark.parametrize("effect_name", list(EFFECTS))
@pytest.mark.parametrize("dims", [(1920, 1080), (1000, 500)])
def test_matte_frame_endpoints_are_pure_black_and_white(effect_name: str, dims: tuple[int, int]) -> None:
    width, height = dims
    frame_fn = EFFECTS[effect_name]
    duration_ms = 600

    start = frame_fn(0.0, duration_ms, width, height, fps=60)
    end = frame_fn(duration_ms / 1000.0, duration_ms, width, height, fps=60)

    assert len(start) == width * height
    assert len(end) == width * height
    assert set(start) == {0}, f"{effect_name} {dims} frame 0 is not pure black"
    assert set(end) == {255}, f"{effect_name} {dims} final frame is not pure white"


def test_datamosh_flicker_settles_before_end() -> None:
    frame_fn = EFFECTS["datamosh"]
    # At progress 0.99 (past the 0.92 glitch cutoff), every block with switch_time <= 0.99 is white.
    near_end_95 = frame_fn(0.95, 1000, 320, 180, fps=60)
    near_end_99 = frame_fn(0.99, 1000, 320, 180, fps=60)
    assert near_end_99.count(255) >= near_end_95.count(255)


def test_generate_video_rejects_invalid_dimensions(tmp_path) -> None:
    with pytest.raises(ValueError):
        generate_video(EFFECTS["scanline"], tmp_path / "bad.mp4", 400, width=101, height=100)
    with pytest.raises(ValueError):
        generate_video(EFFECTS["scanline"], tmp_path / "bad.mp4", 0, width=100, height=100)
