import type { GalleryExportItem, GalleryItem } from "@/components/types";
import {
  catalogBasenameForExport,
  DEFAULT_FILM_VARIANT,
  defaultFilmExportItem,
  filmSourcePathQuotedForItem,
} from "@/lib/defaultFilmExport";
import { AUTOMATED_FILM_VARIANT, FILM_VARIANT_LABELS } from "@/lib/filmVariants";
import { filmRenderUrl, plainImageUrl } from "@/lib/imageUrls";

/** 与批量导出一致的有效规格（含默认胶片 / 会话 Vibe 覆盖默认 livehouse）。 */
export function resolvePreviewExportSpec(
  item: GalleryItem,
  stored: GalleryExportItem | undefined,
  options?: {
    sessionFilmVariant?: string | null;
    useSessionVibe?: boolean;
    /** When true (style-preview modal), always prefer session film over stored export picks. */
    forceSessionVibe?: boolean;
  },
): GalleryExportItem | null {
  const file = catalogBasenameForExport(item);
  if (!file) return null;
  const rotate = Number(item.rotate_degrees ?? 0);
  const def = defaultFilmExportItem(item);

  let spec: GalleryExportItem = stored
    ? { ...stored, file, rotate }
    : def ?? { file, rotate };

  const alt = (spec.alternate_jpeg_path_quoted ?? "").trim();
  const fv = (spec.film_variant ?? "").trim();
  if (!fv && !alt && def) spec = { ...def, file, rotate };

  if (
    (options?.forceSessionVibe || options?.useSessionVibe) &&
    options.sessionFilmVariant?.trim() &&
    !alt
  ) {
    const sv = options.sessionFilmVariant.trim();
    const currentFv = (spec.film_variant ?? "").trim();
    if (options.forceSessionVibe || !currentFv || currentFv === DEFAULT_FILM_VARIANT) {
      const pq = filmSourcePathQuotedForItem(item);
      if (pq) {
        spec = { file, rotate, film_variant: sv, film_source_path_quoted: pq };
      }
    }
  }

  if (!(spec.film_variant ?? "").trim() && !(spec.alternate_jpeg_path_quoted ?? "").trim() && def) {
    return { ...def, file, rotate };
  }
  return spec;
}

export function exportPreviewLabel(spec: GalleryExportItem): string {
  const fv = (spec.film_variant ?? "").trim();
  if (fv) return FILM_VARIANT_LABELS[fv] ?? fv;
  if ((spec.alternate_jpeg_path_quoted ?? "").trim()) return "Alternate JPEG";
  return "默认预览";
}

export function buildExportPreviewUrl(
  apiBase: string,
  spec: GalleryExportItem,
  maxSide: number,
  options?: { intensity?: number | null },
): string | null {
  const rotateDeg = Number(spec.rotate ?? 0);
  const fv = (spec.film_variant ?? "").trim();
  if (fv) {
    const pq = (spec.film_source_path_quoted ?? "").trim();
    if (!pq) return null;
    return filmRenderUrl(apiBase, pq, fv, maxSide, {
      rotateDeg,
      adjust: fv === AUTOMATED_FILM_VARIANT ? spec.automated_adjust : null,
      optical: spec.optical,
      intensity: options?.intensity,
    });
  }
  const alt = (spec.alternate_jpeg_path_quoted ?? "").trim();
  return alt ? plainImageUrl(apiBase, alt, maxSide, rotateDeg) : null;
}
