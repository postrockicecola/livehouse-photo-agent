import type { GalleryExportItem, GalleryItem } from "@/components/types";
import {
  catalogBasenameForExport,
  DEFAULT_FILM_VARIANT,
  filmSourcePathQuotedForItem,
} from "@/lib/defaultFilmExport";
import { AUTOMATED_FILM_VARIANT, FILM_VARIANT_LABELS } from "@/lib/filmVariants";
import { filmRenderUrl, plainImageUrl } from "@/lib/imageUrls";
import { OPTICAL_NEUTRAL, opticalStateToApiPayload, type OpticalConsoleState } from "@/lib/opticalConsole";

/** One look in the Lab strip. */
export type StyleEntry = {
  id: string;
  label: string;
  group?: string;
  /** Image path query fragment (already ``encodeURIComponent``-safe from gallery API). */
  pathQuoted: string | null;
  /** When set, URL uses ``/api/lab/film-render`` with ``path=pathQuoted``. */
  filmVariant?: string;
  /** Curated optical treatment bundled with this preset. */
  optical?: OpticalConsoleState;
  /** Numeric grade params for ``film_automated`` (sent as ``&adjust=<json>``). */
  adjust?: Record<string, number> | null;
};

type StylePreset = Required<Pick<StyleEntry, "id" | "label" | "group" | "filmVariant" | "optical">>;

function opticalLook(values: Partial<OpticalConsoleState>): OpticalConsoleState {
  return { ...OPTICAL_NEUTRAL, ...values };
}

/** Curated combinations: a film emulsion plus a tuned optical treatment. */
const CURATED_STYLE_PRESETS: StylePreset[] = [
  {
    id: "look_retro_warm_memory",
    label: "复古 · 暖金回忆",
    filmVariant: "film_gold_200",
    group: "复古",
    optical: opticalLook({ air: 28, halation: 20, dream: 18, time: 46, wear: 22 }),
  },
  {
    id: "look_retro_faded_roll",
    label: "复古 · 褪色胶卷",
    filmVariant: "film_expired_slide",
    group: "复古",
    optical: opticalLook({ air: 22, night: 18, dream: 20, time: 58, wear: 48 }),
  },
  {
    id: "look_retro_hk_memory",
    label: "复古 · 港风旧梦",
    filmVariant: "film_wong_kar_wai",
    group: "复古",
    optical: opticalLook({ air: 36, halation: 42, night: 45, dream: 30, time: 42 }),
  },
  {
    id: "look_dream_soft_bloom",
    label: "梦幻 · 柔焦花雾",
    filmVariant: "film_portra_400",
    group: "梦幻",
    optical: opticalLook({ air: 30, halation: 6, dream: 36, time: 12 }),
  },
  {
    id: "look_dream_neon_haze",
    label: "梦幻 · 霓虹迷雾",
    filmVariant: "film_neon_haze",
    group: "梦幻",
    optical: opticalLook({ air: 22, halation: 8, night: 24, dream: 28, time: 14 }),
  },
  {
    id: "look_dream_shoegaze",
    label: "梦幻 · Shoegaze",
    filmVariant: "film_teal_magenta",
    group: "梦幻",
    optical: opticalLook({ air: 30, halation: 6, night: 30, dream: 32, flow: 8, time: 20 }),
  },
  {
    id: "look_vivid_slide",
    label: "浓彩 · 反转片",
    filmVariant: "film_velvia_50",
    group: "浓彩",
    optical: opticalLook({ air: 18, halation: 14, time: 20 }),
  },
  {
    id: "look_vivid_candy",
    label: "浓彩 · 糖果铬彩",
    filmVariant: "film_candy_chrome",
    group: "浓彩",
    optical: opticalLook({ air: 24, halation: 22, dream: 16, time: 18 }),
  },
  {
    id: "look_vivid_summer",
    label: "浓彩 · 盛夏热浪",
    filmVariant: "film_mexico_sun",
    group: "浓彩",
    optical: opticalLook({ air: 30, halation: 30, dream: 12, time: 24 }),
  },
  {
    id: "look_romance_rose",
    label: "浪漫 · 玫瑰恋曲",
    filmVariant: "film_rose_gold",
    group: "浪漫",
    optical: opticalLook({ air: 48, halation: 30, dream: 54, time: 26 }),
  },
  {
    id: "look_romance_portra",
    label: "浪漫 · 暖调人像",
    filmVariant: "film_portra_400",
    group: "浪漫",
    optical: opticalLook({ air: 38, halation: 22, dream: 36, time: 28 }),
  },
  {
    id: "look_romance_sunset",
    label: "浪漫 · 日落电影",
    filmVariant: "film_sunset_chrome",
    group: "浪漫",
    optical: opticalLook({ air: 46, halation: 38, dream: 42, time: 32 }),
  },
];

/** Non-film slots (paths only when API JSON includes ``style_variants``). */
const OTHER_STYLE_PRESETS = [
  { id: "leica", label: "Leica" },
  { id: "warm", label: "Warm" },
  { id: "cool", label: "Cool" },
  { id: "bw", label: "B&W" },
] as const;

function adjustmentsActive(adj: Record<string, number> | null | undefined): boolean {
  return Object.values(adj ?? {}).some((v) => typeof v === "number" && Math.abs(v) > 1e-3);
}

/** Every look for one photo, in strip order; entries without a source path stay visible but disabled. */
export function buildStyleEntries(item: GalleryItem): StyleEntry[] {
  const originalQuoted = item.before_path_quoted?.trim() || item.path_quoted?.trim();
  const pathQuoted = filmSourcePathQuotedForItem(item);
  const rows: StyleEntry[] = [];

  if (originalQuoted) {
    rows.push({ id: "original", label: "Original", pathQuoted: originalQuoted });
  }
  if (pathQuoted && adjustmentsActive(item.editing_adjustments)) {
    rows.push({
      id: AUTOMATED_FILM_VARIANT,
      label: FILM_VARIANT_LABELS[AUTOMATED_FILM_VARIANT],
      pathQuoted,
      filmVariant: AUTOMATED_FILM_VARIANT,
      adjust: item.editing_adjustments,
    });
  }
  for (const preset of CURATED_STYLE_PRESETS) rows.push({ ...preset, pathQuoted });
  for (const [id, label] of Object.entries(FILM_VARIANT_LABELS)) {
    if (id !== AUTOMATED_FILM_VARIANT) rows.push({ id, label, group: "经典", pathQuoted, filmVariant: id });
  }
  for (const preset of OTHER_STYLE_PRESETS) {
    const hit = item.style_variants?.find((v) => v.id === preset.id);
    rows.push({
      id: preset.id,
      label: hit?.label ?? preset.label,
      pathQuoted: hit?.path_quoted?.trim() || null,
    });
  }
  return rows;
}

export function styleEntryEnabled(entry: StyleEntry): boolean {
  return Boolean(entry.pathQuoted?.trim());
}

/** 主预览初始选中：Default → 会话 vibe → 其余胶片（不含原图默认）。 */
export function pickDefaultStyleId(entries: StyleEntry[], sessionFilmVariant?: string | null): string {
  const enabled = entries.filter(styleEntryEnabled);
  const sessionId = (sessionFilmVariant ?? "").trim();
  const hit =
    enabled.find((e) => e.id === DEFAULT_FILM_VARIANT) ??
    enabled.find((e) => e.id === sessionId) ??
    enabled.find((e) => e.filmVariant) ??
    enabled.find((e) => e.id !== "original");
  return hit?.id ?? "";
}

export function styleEntryPlainUrl(
  apiBase: string,
  entry: StyleEntry,
  maxSide: number,
  rotateDeg: number,
): string | null {
  const pq = entry.pathQuoted?.trim();
  return pq ? `${plainImageUrl(apiBase, pq, maxSide, rotateDeg)}&display_v=5` : null;
}

/** Film render of ``entry`` with its own optical treatment unless ``optical`` overrides it; null for non-film looks. */
export function styleEntryFilmUrl(
  apiBase: string,
  entry: StyleEntry,
  maxSide: number,
  rotateDeg: number,
  optical: OpticalConsoleState = entry.optical ?? OPTICAL_NEUTRAL,
): string | null {
  const pq = entry.pathQuoted?.trim();
  if (!pq || !entry.filmVariant) return null;
  return filmRenderUrl(apiBase, pq, entry.filmVariant, maxSide, {
    rotateDeg,
    adjust: entry.adjust,
    optical: opticalStateToApiPayload(optical),
  });
}

/** Export spec for ``entry`` with the current optical sliders. */
export function styleEntryExportItem(
  item: GalleryItem,
  entry: StyleEntry,
  opticalState: OpticalConsoleState,
): GalleryExportItem | null {
  const file = catalogBasenameForExport(item);
  if (!file || !entry.pathQuoted?.trim()) return null;
  const rotate = Number(item.rotate_degrees ?? 0);
  if (!entry.filmVariant) {
    return { file, rotate, alternate_jpeg_path_quoted: entry.pathQuoted };
  }
  const optical = opticalStateToApiPayload(opticalState);
  return {
    file,
    rotate,
    film_variant: entry.filmVariant,
    film_source_path_quoted: entry.pathQuoted,
    ...(entry.adjust ? { automated_adjust: entry.adjust } : {}),
    ...(optical ? { optical } : {}),
  };
}

function sameQuotedPath(a: string | null | undefined, b: string | null | undefined): boolean {
  const x = (a ?? "").trim();
  const y = (b ?? "").trim();
  if (!x && !y) return true;
  if (!x || !y) return false;
  try {
    return decodeURIComponent(x) === decodeURIComponent(y);
  } catch {
    return x === y;
  }
}

export function entryMatchesExport(entry: StyleEntry, chosen: GalleryExportItem | null | undefined): boolean {
  if (!chosen?.file) return false;
  if (chosen.film_variant) {
    return (
      entry.filmVariant === chosen.film_variant &&
      sameQuotedPath(entry.pathQuoted, chosen.film_source_path_quoted) &&
      JSON.stringify(opticalStateToApiPayload(entry.optical ?? OPTICAL_NEUTRAL)) ===
        JSON.stringify(chosen.optical ?? null)
    );
  }
  const alternate = chosen.alternate_jpeg_path_quoted;
  return Boolean(alternate?.trim()) && !entry.filmVariant && sameQuotedPath(entry.pathQuoted, alternate);
}
