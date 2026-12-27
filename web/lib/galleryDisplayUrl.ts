import type { GalleryItem } from "@/components/types";
import { plainImageUrl } from "@/lib/imageUrls";

export const GALLERY_PLAIN_THUMB_MAX_SIDE = 900;

/** Static public assets (Showcase) — skip the image proxy. */
function staticPublicPath(pathOrQuoted: string): string | null {
  const raw = pathOrQuoted.trim();
  if (!raw) return null;
  let decoded = raw;
  try {
    decoded = decodeURIComponent(raw);
  } catch {
    /* keep raw */
  }
  if (
    decoded.startsWith("/showcase/") ||
    decoded.startsWith("/demo/") ||
    decoded.startsWith("/brand/")
  ) {
    return decoded;
  }
  return null;
}

/** Original preview JPEG. Analysis salvage EV must not alter the displayed original. */
export function buildGalleryPlainImageUrl(
  apiBase: string,
  item: GalleryItem,
  maxSide: number = GALLERY_PLAIN_THUMB_MAX_SIDE,
): string | null {
  const pq = item.path_quoted?.trim() || item.path?.trim() || "";
  if (!pq) return null;
  const staticPath = staticPublicPath(pq);
  if (staticPath) return staticPath;
  const rotateDeg = Math.trunc(Number(item.rotate_degrees) || 0);
  const autoOrient = item.orientation ? "&auto_orient=0" : "";
  return `${plainImageUrl(apiBase, pq, maxSide, rotateDeg)}${autoOrient}&display_v=5`;
}
