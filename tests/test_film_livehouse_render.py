from __future__ import annotations

import unittest

import numpy as np

from op_kernel import apply_film_vintage, apply_livehouse_film
from services.film_presets import FILM_VARIANT_IDS
from services.film_render_service import _apply_variant


class FilmLivehouseRenderTests(unittest.TestCase):
    def test_apply_livehouse_film_small_rgb(self) -> None:
        rgb = np.random.default_rng(0).integers(0, 255, (320, 480, 3), dtype=np.uint8)
        out = apply_livehouse_film(rgb)
        self.assertEqual(out.shape, rgb.shape)
        self.assertEqual(out.dtype, np.uint8)

    def test_apply_variant_film_livehouse(self) -> None:
        rgb = np.random.default_rng(1).integers(0, 255, (256, 384, 3), dtype=np.uint8)
        out = _apply_variant(rgb, "film_livehouse")
        self.assertEqual(out.shape, rgb.shape)

    def test_vintage_film_is_adaptive_warm_bright_and_grainy(self) -> None:
        dark = np.full((180, 260, 3), 40, dtype=np.uint8)
        out = apply_film_vintage(dark)

        self.assertIn("film_vintage", FILM_VARIANT_IDS)
        self.assertEqual(out.shape, dark.shape)
        self.assertEqual(out.dtype, np.uint8)
        self.assertGreater(float(out.mean()), float(dark.mean()) + 20.0)
        self.assertGreater(float(out[:, :, 0].mean()), float(out[:, :, 2].mean()) + 8.0)
        self.assertGreater(float(out.astype(np.float32).var()), 1.0)

    def test_vintage_film_keeps_bright_frame_highlight_detail(self) -> None:
        ramp = np.linspace(80, 245, 260, dtype=np.uint8)
        rgb = np.broadcast_to(ramp[None, :, None], (180, 260, 3)).copy()
        out = _apply_variant(rgb, "film_vintage")

        clipped = np.mean(np.all(out == 255, axis=2))
        self.assertLess(float(clipped), 0.15)
        self.assertGreater(float(np.percentile(out, 90)), 210.0)
        self.assertLess(float(np.percentile(out, 90)), float(np.percentile(rgb, 90)))

    def test_vintage_film_reduces_dominant_magenta_cast(self) -> None:
        rgb = np.full((180, 260, 3), [160, 2, 220], dtype=np.uint8)
        out = _apply_variant(rgb, "film_vintage").astype(np.float32)

        input_cast = (float(rgb[0, 0, 0]) + float(rgb[0, 0, 2])) * 0.5 - float(rgb[0, 0, 1])
        output_mean = out.mean(axis=(0, 1))
        output_cast = float((output_mean[0] + output_mean[2]) * 0.5 - output_mean[1])
        self.assertLess(output_cast, input_cast * 0.75)
        self.assertGreater(float(output_mean[1]), 20.0)


    def test_default_film_brightens_dark_stage_without_fading_color(self) -> None:
        rgb = np.full((180, 260, 3), 6, dtype=np.uint8)
        rgb[:, 60:] = (10, 50, 90)
        rgb[40:140, 100:180] = (150, 30, 25)
        out = _apply_variant(rgb, "film_default").astype(np.float32)

        def saturation(px: np.ndarray) -> float:
            return float((px.max() - px.min()) / px.max())

        for y, x in ((20, 220), (90, 140)):
            self.assertGreater(float(out[y, x].mean()), float(rgb[y, x].mean()) * 1.2)
            self.assertGreater(saturation(out[y, x]), saturation(rgb[y, x].astype(np.float32)) * 0.9)
        self.assertLess(float(out[90, 5].max()), 14.0)
        # The lit subject spills light onto the backdrop right next to it.
        self.assertGreater(float(out[90, 186].mean()), float(out[20, 250].mean()) + 2.0)


    def test_default_film_does_not_boost_magenta_light(self) -> None:
        rgb = np.full((180, 260, 3), (190, 70, 119), dtype=np.uint8)
        out = _apply_variant(rgb, "film_default").astype(np.float32).mean(axis=(0, 1))
        self.assertLess(float((out[0] - out[1]) / out[0]), (190 - 70) / 190)


if __name__ == "__main__":
    unittest.main()
