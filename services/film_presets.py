"""Film look registry: variant id → grade function (single source for ``FILM_VARIANT_IDS``).

Hand-tuned looks are kernels in ``op_kernel``; stock emulations are parameter sets for the shared
``film_emulation_grade``. To add a stock, add one ``_stock(...)`` entry here.
"""
from __future__ import annotations

from collections.abc import Callable
from functools import partial

import numpy as np

from op_kernel import (
    apply_black_mist_film,
    apply_cinestill_800t,
    apply_film_luminous,
    apply_film_retro_literary_portrait,
    apply_film_vintage,
    apply_film_wong_kar_wai,
    apply_livehouse_cold_film_v2,
    apply_livehouse_cold_film_v3,
    apply_livehouse_cold_film_v4,
    apply_livehouse_film,
    apply_ricoh_gr_positive_film,
    film_emulation_grade,
)

FilmGrade = Callable[..., np.ndarray]


def _stock(**params: object) -> FilmGrade:
    return partial(film_emulation_grade, **params)


# Order is part of the contract: it is the order shown to the vibe resolver LLM.
FILM_GRADES: dict[str, FilmGrade] = {
    "film_default": apply_film_luminous,
    "film_livehouse": apply_livehouse_film,
    "film_cinestill_800t": apply_cinestill_800t,
    # CineStill 50D — daylight cinema, neutral-warm, light halation.
    "film_cinestill_50d": _stock(
        filmic=0.44, contrast=1.08, saturation=0.96, shadow_tint=(0.03, 0.02, 0.0),
        highlight_tint=(0.06, 0.04, 0.01), bloom=0.12, halation=0.06, clarity=0.10,
        grain=0.24, vignette=0.12, seed=66,
    ),
    "film_cold_v2": apply_livehouse_cold_film_v2,
    "film_cold_v3": apply_livehouse_cold_film_v3,
    "film_cold_v4": apply_livehouse_cold_film_v4,
    "film_black_mist": apply_black_mist_film,
    "film_ricoh_gr": apply_ricoh_gr_positive_film,
    # Kodak Portra 400 — soft contrast, warm skin, gentle highlights.
    "film_portra_400": _stock(
        filmic=0.52, black_lift=0.038, contrast=1.04, saturation=0.90,
        shadow_tint=(0.02, 0.01, 0.04), highlight_tint=(0.05, 0.03, 0.01), bloom=0.10,
        clarity=0.06, grain=0.28, vignette=0.12, seed=61,
    ),
    # Kodak Gold 200 — warm yellow-green consumer snapshot.
    "film_gold_200": _stock(
        filmic=0.46, contrast=1.10, saturation=1.05, shadow_tint=(-0.02, 0.03, 0.06),
        highlight_tint=(0.08, 0.06, 0.0), bloom=0.08, grain=0.34, vignette=0.16, seed=62,
    ),
    # Kodak Ektar 100 — vivid color, punchy contrast, clean neutrals.
    "film_ektar_100": _stock(
        filmic=0.40, contrast=1.15, saturation=1.16, shadow_tint=(0.0, 0.02, 0.04),
        highlight_tint=(0.03, 0.02, 0.0), clarity=0.12, grain=0.22, vignette=0.10, seed=63,
    ),
    # Fujifilm Pro 400H — soft pastels, cyan shadows, flattering skin.
    "film_fuji_400h": _stock(
        filmic=0.50, black_lift=0.04, contrast=1.02, saturation=0.88,
        shadow_tint=(0.04, 0.02, -0.02), highlight_tint=(0.02, 0.04, 0.03), bloom=0.06,
        clarity=0.05, grain=0.26, vignette=0.11, seed=64,
    ),
    # Fujifilm Classic Negative — lifted shadows, green-cyan mids, trendy stills.
    "film_fuji_classic_neg": _stock(
        filmic=0.55, black_lift=0.055, contrast=1.08, saturation=0.92,
        shadow_tint=(0.03, 0.04, 0.0), highlight_tint=(0.02, 0.05, 0.04), bloom=0.05,
        grain=0.30, vignette=0.13, seed=65,
    ),
    # Ilford HP5 Plus — classic B&W, moderate contrast, visible grain.
    "film_hp5_bw": _stock(
        filmic=0.50, contrast=1.12, saturation=0.0, clarity=0.10, grain=0.38, vignette=0.18,
        to_bw=True, seed=67,
    ),
    # Kodak Tri-X 400 — punchy B&W, deep blacks, gritty grain.
    "film_tri_x_bw": _stock(
        filmic=0.40, black_lift=0.02, contrast=1.22, saturation=0.0, clarity=0.14,
        grain=0.42, vignette=0.20, to_bw=True, seed=68,
    ),
    # Fuji Velvia 50 — ultra-saturated landscape slide (greens/blues pop).
    "film_velvia_50": _stock(
        filmic=0.40, contrast=1.16, saturation=1.24, shadow_tint=(0.04, 0.02, -0.03),
        highlight_tint=(0.02, 0.06, 0.05), bloom=0.06, clarity=0.14, grain=0.20,
        vignette=0.12, seed=69,
    ),
    # Fuji Superia 400 — punchy consumer color, warm shadows, vivid mids.
    "film_superia_400": _stock(
        filmic=0.44, contrast=1.12, saturation=1.18, shadow_tint=(-0.02, 0.03, 0.07),
        highlight_tint=(0.07, 0.05, 0.0), bloom=0.08, clarity=0.11, grain=0.26,
        vignette=0.14, seed=70,
    ),
    # Kodachrome 64 — rich reds/yellows, deep blues, classic vivid slide.
    "film_kodachrome_64": _stock(
        filmic=0.42, contrast=1.14, saturation=1.20, shadow_tint=(0.05, 0.0, -0.04),
        highlight_tint=(0.10, 0.05, -0.02), bloom=0.07, clarity=0.12, grain=0.22,
        vignette=0.11, seed=71,
    ),
    # Lomo / cross-process — shifted hues, high saturation, strong vignette.
    "film_lomo_xpro": _stock(
        filmic=0.46, black_lift=0.035, contrast=1.15, saturation=1.26,
        shadow_tint=(0.02, 0.06, 0.05), highlight_tint=(0.08, -0.02, 0.07), bloom=0.05,
        clarity=0.10, grain=0.28, vignette=0.22, seed=72,
    ),
    # Hyper-vivid grade for stage/neon — max clean saturation, low grain.
    "film_ultra_vivid": _stock(
        filmic=0.38, contrast=1.10, saturation=1.30, shadow_tint=(0.03, 0.02, 0.05),
        highlight_tint=(0.06, 0.04, 0.02), bloom=0.10, clarity=0.16, grain=0.18,
        vignette=0.08, seed=73,
    ),
    # Agfa Vista 200 — warm European snapshot, rich reds and greens.
    "film_agfa_vista_200": _stock(
        filmic=0.43, contrast=1.13, saturation=1.22, shadow_tint=(-0.01, 0.04, 0.06),
        highlight_tint=(0.09, 0.04, 0.01), bloom=0.09, clarity=0.11, grain=0.24,
        vignette=0.13, seed=74,
    ),
    # Fuji Astia 100F — vivid slide with softer skin tones, clean blues.
    "film_astia_100f": _stock(
        filmic=0.41, contrast=1.11, saturation=1.20, shadow_tint=(0.04, 0.03, -0.02),
        highlight_tint=(0.04, 0.05, 0.06), bloom=0.08, clarity=0.13, grain=0.20,
        vignette=0.10, seed=75,
    ),
    # Polaroid-inspired — lifted blacks, candy mids, punchy saturation.
    "film_polaroid_vivid": _stock(
        filmic=0.50, black_lift=0.06, contrast=1.08, saturation=1.24,
        shadow_tint=(0.03, 0.05, 0.06), highlight_tint=(0.08, 0.06, 0.03), bloom=0.11,
        clarity=0.08, grain=0.30, vignette=0.18, seed=76,
    ),
    # Concert neon pop — magenta/cyan push, very high chroma.
    "film_neon_pop": _stock(
        filmic=0.36, contrast=1.12, saturation=1.34, shadow_tint=(0.06, 0.02, 0.08),
        highlight_tint=(0.05, 0.06, 0.10), bloom=0.12, halation=0.04, clarity=0.14,
        grain=0.16, vignette=0.10, seed=77,
    ),
    # Teal & magenta split — social/cinema vivid (shadows teal, lights warm).
    "film_teal_magenta": _stock(
        filmic=0.42, contrast=1.14, saturation=1.28, shadow_tint=(0.05, 0.03, 0.02),
        highlight_tint=(0.08, 0.02, 0.07), bloom=0.09, clarity=0.12, grain=0.20,
        vignette=0.14, seed=78,
    ),
    # Sunset chrome — golden hour, orange/magenta richness.
    "film_sunset_chrome": _stock(
        filmic=0.44, contrast=1.12, saturation=1.26, shadow_tint=(0.02, 0.02, 0.08),
        highlight_tint=(0.12, 0.06, 0.02), bloom=0.14, clarity=0.10, grain=0.22,
        vignette=0.12, seed=79,
    ),
    # Holga-style — heavy vignette, oversaturated plastic-lens color.
    "film_holga_vivid": _stock(
        filmic=0.48, black_lift=0.04, contrast=1.10, saturation=1.30,
        shadow_tint=(0.04, 0.05, 0.03), highlight_tint=(0.07, 0.05, 0.04), bloom=0.06,
        clarity=0.06, grain=0.32, vignette=0.28, seed=80,
    ),
    # Fuji Provia 100F — neutral-vivid slide, clean blues and natural saturation.
    "film_provia_100f": _stock(
        filmic=0.39, contrast=1.13, saturation=1.21, shadow_tint=(0.04, 0.02, -0.01),
        highlight_tint=(0.03, 0.05, 0.07), bloom=0.07, clarity=0.15, grain=0.18,
        vignette=0.09, seed=81,
    ),
    # Dutch golden hour — amber highlights, teal shadows, painterly richness.
    "film_dutch_golden": _stock(
        filmic=0.45, contrast=1.11, saturation=1.23, shadow_tint=(0.05, 0.04, 0.0),
        highlight_tint=(0.11, 0.07, 0.02), bloom=0.13, clarity=0.09, grain=0.22,
        vignette=0.11, seed=82,
    ),
    # Aquamarine pop — cool cyan-greens, bright coastal vividness.
    "film_aquamarine_pop": _stock(
        filmic=0.40, contrast=1.12, saturation=1.27, shadow_tint=(0.05, 0.05, 0.02),
        highlight_tint=(0.02, 0.08, 0.10), bloom=0.08, clarity=0.13, grain=0.19,
        vignette=0.10, seed=83,
    ),
    # Rose gold — pink-gold highlights, lush skin-friendly chroma.
    "film_rose_gold": _stock(
        filmic=0.43, contrast=1.09, saturation=1.22, shadow_tint=(0.03, 0.02, 0.05),
        highlight_tint=(0.10, 0.05, 0.06), bloom=0.12, clarity=0.10, grain=0.21,
        vignette=0.12, seed=84,
    ),
    # Expired slide — faded lift + surprisingly strong color cast (magenta-green).
    "film_expired_slide": _stock(
        filmic=0.52, black_lift=0.05, contrast=1.06, saturation=1.18,
        shadow_tint=(0.04, 0.05, 0.04), highlight_tint=(0.06, 0.03, 0.08), bloom=0.10,
        clarity=0.07, grain=0.34, vignette=0.16, seed=85,
    ),
    # Candy chrome — maximum playful saturation, slight halation, livehouse candy look.
    "film_candy_chrome": _stock(
        filmic=0.35, contrast=1.11, saturation=1.36, shadow_tint=(0.05, 0.03, 0.09),
        highlight_tint=(0.09, 0.05, 0.08), bloom=0.14, halation=0.05, clarity=0.12,
        grain=0.17, vignette=0.09, seed=86,
    ),
    # Neon Tokyo — blue-magenta street signage, deep shadows (Lab: Film · Neon Tokyo).
    "film_neon_tokyo": _stock(
        filmic=0.37, black_lift=0.02, contrast=1.15, saturation=1.32,
        shadow_tint=(0.07, 0.02, 0.10), highlight_tint=(0.04, 0.05, 0.14), bloom=0.16,
        halation=0.07, clarity=0.13, grain=0.20, vignette=0.14, seed=87,
    ),
    # Electric cyan neon — cool blue-green glow, high clarity.
    "film_neon_cyan": _stock(
        filmic=0.36, contrast=1.14, saturation=1.30, shadow_tint=(0.06, 0.04, 0.02),
        highlight_tint=(0.0, 0.10, 0.14), bloom=0.14, halation=0.05, clarity=0.15,
        grain=0.18, vignette=0.11, seed=90,
    ),
    # Hot magenta neon — pink-purple lights, concert poster vibe.
    "film_neon_magenta": _stock(
        filmic=0.38, contrast=1.13, saturation=1.33, shadow_tint=(0.08, 0.02, 0.09),
        highlight_tint=(0.10, 0.03, 0.11), bloom=0.15, halation=0.06, clarity=0.12,
        grain=0.19, vignette=0.12, seed=91,
    ),
    # Club neon — purple + green lasers, crushed blacks, livehouse floor.
    "film_neon_club": _stock(
        filmic=0.35, black_lift=0.015, contrast=1.17, saturation=1.34,
        shadow_tint=(0.06, 0.03, 0.11), highlight_tint=(0.03, 0.12, 0.06), bloom=0.13,
        halation=0.05, clarity=0.14, grain=0.22, vignette=0.16, seed=92,
    ),
    # Neon signage — warm red signs + cool blue fill, street night mix.
    "film_neon_signage": _stock(
        filmic=0.39, contrast=1.12, saturation=1.28, shadow_tint=(0.04, 0.02, 0.08),
        highlight_tint=(0.12, 0.04, 0.06), bloom=0.17, halation=0.08, clarity=0.11,
        grain=0.21, vignette=0.13, seed=93,
    ),
    # Neon haze — diffused glow, soft halation, dreamy night air.
    "film_neon_haze": _stock(
        filmic=0.40, black_lift=0.03, contrast=1.08, saturation=1.26,
        shadow_tint=(0.05, 0.03, 0.09), highlight_tint=(0.06, 0.06, 0.12), bloom=0.20,
        halation=0.10, clarity=0.08, grain=0.23, vignette=0.15, seed=94,
    ),
    # Mexico sun — hot golden hour, teal-lean shadows, sun-baked saturated color (old cinema).
    "film_mexico_sun": _stock(
        filmic=0.46, black_lift=0.04, contrast=1.10, saturation=1.20,
        shadow_tint=(0.04, 0.05, 0.03), highlight_tint=(0.14, 0.08, 0.02), bloom=0.16,
        halation=0.06, clarity=0.08, grain=0.30, vignette=0.17, seed=95,
    ),
    # Spain passion — deep reds, gold highlights, bold contrast, flamenco-era heat.
    "film_spain_passion": _stock(
        filmic=0.43, black_lift=0.03, contrast=1.16, saturation=1.22,
        shadow_tint=(0.09, 0.01, 0.05), highlight_tint=(0.13, 0.07, 0.01), bloom=0.12,
        halation=0.07, clarity=0.10, grain=0.28, vignette=0.16, seed=96,
    ),
    # Latin cinema — faded 35mm base, rich warm-cool split, dusty heat haze (old movie reel).
    "film_latin_cinema": _stock(
        filmic=0.50, black_lift=0.05, contrast=1.12, saturation=1.16,
        shadow_tint=(0.05, 0.04, 0.06), highlight_tint=(0.11, 0.06, 0.03), bloom=0.14,
        halation=0.08, clarity=0.06, grain=0.34, vignette=0.19, seed=97,
    ),
    "film_wong_kar_wai": apply_film_wong_kar_wai,
    "film_retro_literary_portrait": apply_film_retro_literary_portrait,
    "film_vintage": apply_film_vintage,
}

FILM_VARIANT_IDS: tuple[str, ...] = tuple(FILM_GRADES)
