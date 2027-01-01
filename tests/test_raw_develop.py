from __future__ import annotations

import numpy as np

from op_kernel import linear_to_oklab, oklab_to_srgb_u8
from services.raw_develop import match_camera_look


def _lab(rgb: np.ndarray) -> np.ndarray:
    return linear_to_oklab(np.power(rgb.astype(np.float32) / 255.0, 2.2))


def _stage() -> np.ndarray:
    frame = np.zeros((300, 200, 3), dtype=np.float32)
    frame[:] = (12, 20, 60)
    frame[60:240, 60:140] = (170, 120, 95)
    frame[60:240, 60:80] = (190, 70, 119)
    return frame * np.linspace(0.6, 1.1, 300, dtype=np.float32)[:, None, None]


def test_dark_raw_with_cut_off_green_gets_the_camera_color_back() -> None:
    camera = _stage()
    raw = camera * 0.55
    raw[:, :, 1] *= np.where(camera[:, :, 0] > camera[:, :, 1] * 2, 0.25, 1.0)

    out = oklab_to_srgb_u8(match_camera_look(_lab(raw), _lab(camera))).astype(np.float32)

    for y, x in ((150, 70), (150, 110), (150, 20)):  # pink rim light, skin, backdrop
        assert np.abs(out[y, x] - camera[y, x]).max() < 14


def test_matching_frame_is_left_alone() -> None:
    camera = _stage()
    out = oklab_to_srgb_u8(match_camera_look(_lab(camera), _lab(camera))).astype(np.float32)
    assert np.abs(out - camera)[20:280].mean() < 3
