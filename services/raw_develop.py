"""Develop a RAW so that it matches the camera's own JPEG of the same frame.

LibRaw's plain sRGB output cuts saturated stage LEDs off at zero green, which turns pink light on
skin into fluorescent purple, and its auto exposure misses the intended brightness. Every ARW embeds
the camera JPEG, so brightness and color are fitted to it per photo and applied at RAW resolution.
"""
from __future__ import annotations

import io

import cv2
import numpy as np
from PIL import Image, ImageOps

from op_kernel import linear_to_oklab, oklab_to_srgb_u8

_XYZ_TO_SRGB = np.array(
    [[3.2404542, -1.5371385, -0.4985314],
     [-0.9692660, 1.8760108, 0.0415560],
     [0.0556434, -0.2040259, 1.0572252]], dtype=np.float32,
)
_FIT_LONG_SIDE = 400
_TONE_PERCENTILES = np.concatenate([np.linspace(0.0, 90.0, 46), np.linspace(91.0, 99.8, 30)])


def _embedded_jpeg(raw) -> np.ndarray | None:
    import rawpy  # type: ignore

    try:
        thumb = raw.extract_thumb()
        if thumb.format != rawpy.ThumbFormat.JPEG:
            return None
        return np.asarray(ImageOps.exif_transpose(Image.open(io.BytesIO(thumb.data))).convert("RGB"))
    except (rawpy.LibRawError, OSError):
        return None


def _small(lab: np.ndarray, size: tuple[int, int]) -> np.ndarray:
    # The blur hides the lens correction that only the camera JPEG has.
    return cv2.GaussianBlur(cv2.resize(lab, size, interpolation=cv2.INTER_AREA), (0, 0), 2)


def _features(light: np.ndarray, a: np.ndarray, b: np.ndarray) -> np.ndarray:
    return np.stack(
        [a, b, light * a, light * b, light * light * a, light * light * b,
         a * a, a * b, b * b, light * a * a, light * a * b, light * b * b,
         a * a * a, a * a * b, a * b * b, b * b * b,
         light, light * light, np.ones_like(light)],
        axis=-1,
    )


def match_camera_look(lab: np.ndarray, camera_lab: np.ndarray) -> np.ndarray:
    """Map OKLab ``lab`` onto the brightness and color of ``camera_lab`` (same frame, any size)."""
    h, w = lab.shape[:2]
    scale = _FIT_LONG_SIDE / max(h, w)
    size = (max(1, round(w * scale)), max(1, round(h * scale)))
    source, target = _small(lab, size), _small(camera_lab, size)

    rising = np.arange(len(_TONE_PERCENTILES)) * 1e-6
    x = np.maximum.accumulate(np.percentile(source[:, :, 0], _TONE_PERCENTILES)) + rising
    y = np.maximum.accumulate(np.percentile(target[:, :, 0], _TONE_PERCENTILES))
    x = np.concatenate([[0.0], x, [max(1.0, x[-1] + 0.01)]])
    y = np.concatenate([[0.0], y, [max(1.0, y[-1])]])

    def toned(img: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        light = np.interp(img[:, :, 0], x, y).astype(np.float32)
        gain = light / np.maximum(img[:, :, 0], 0.02)
        return light, img[:, :, 1] * gain, img[:, :, 2] * gain

    light, a, b = (v.ravel() for v in toned(source))
    wanted = target[:, :, 1:].reshape(-1, 2)
    # A small colored light counts as much as a large backdrop; near-black noise hardly counts.
    cell = np.clip((a + 0.4) * 50, 0, 39).astype(int) * 40 + np.clip((b + 0.4) * 50, 0, 39).astype(int)
    weight = np.bincount(cell, minlength=1600)[cell] ** -0.5 * np.clip(light / 0.1, 0.05, 1.0)
    features = _features(light, a, b).astype(np.float64)
    norm = np.abs(features).max(axis=0) + 1e-6
    design = features / norm * weight[:, None]
    gram = design.T @ design
    ridge = 1e-4 * np.trace(gram) / len(gram) * np.eye(len(gram))
    coef = np.linalg.solve(gram + ridge, design.T @ (wanted * weight[:, None])) / norm[:, None]

    light, a, b = toned(lab)
    color = _features(light, a, b) @ coef.astype(np.float32)
    low, high = wanted.min(axis=0), wanted.max(axis=0)
    margin = 0.05 * (high - low)
    return np.concatenate([light[:, :, None], np.clip(color, low - margin, high + margin)], axis=2).astype(np.float32)


def develop_like_camera(raw, *, half_size: bool = False) -> np.ndarray | None:
    """sRGB uint8 develop of an open ``rawpy`` image, or None when there is no usable embedded JPEG."""
    import rawpy  # type: ignore

    camera = _embedded_jpeg(raw)
    if camera is None:
        return None
    xyz = raw.postprocess(
        use_camera_wb=True, no_auto_bright=True, output_bps=16, gamma=(1, 1),
        output_color=rawpy.ColorSpace.XYZ, half_size=half_size,
    )
    if abs(np.log((xyz.shape[1] / xyz.shape[0]) / (camera.shape[1] / camera.shape[0]))) > 0.03:
        return None  # cropped in camera: the two frames do not line up
    lab = linear_to_oklab((xyz.astype(np.float32) / 65535.0) @ _XYZ_TO_SRGB.T)
    camera_lab = linear_to_oklab(np.power(camera.astype(np.float32) / 255.0, 2.2))
    return oklab_to_srgb_u8(match_camera_look(lab, camera_lab))
