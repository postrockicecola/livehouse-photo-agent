import type { GalleryItem } from "@/components/types";

/** Homepage masonry default look (on-demand ``/api/lab/film-render``, disk-cached server-side). */
export const GALLERY_HOME_FILM_VARIANT = "film_default" as const;

export const GALLERY_PLAIN_THUMB_MAX_SIDE = 900;

function filmPathQueryValue(pathFragment: string): string {
  const t = pathFragment.trim();
  if (!t) return t;
  try {
    return encodeURIComponent(decodeURIComponent(t));
  } catch {
    return encodeURIComponent(t);
  }
}

function rotateQuery(rotateDeg: number): string {
  const rot = Math.trunc(Number(rotateDeg) || 0);
  return rot ? `&rotate=${rot}` : "";
}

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
  const path = filmPathQueryValue(pq);
  const rot = rotateQuery(Number(item.rotate_degrees ?? 0));
  const autoOrient = item.orientation ? "&auto_orient=0" : "";
  return `${apiBase}/image?path=${path}&max_side=${maxSide}${rot}${autoOrient}&display_v=5`;
}
