import type { GalleryItem } from "@/components/types";

export type PreviewOrient = "portrait" | "landscape" | "square" | "unknown";

const PORTRAIT_MAX_RATIO = 0.88;
const LANDSCAPE_MIN_RATIO = 1.12;

export function previewLayoutOrient(item: GalleryItem): PreviewOrient {
  let w = Number(item.width) || 0;
  let h = Number(item.height) || 0;
  const rot = Math.abs(Math.trunc(Number(item.rotate_degrees ?? 0)) % 360);
  if ((rot === 90 || rot === 270) && w > 0 && h > 0) {
    const t = w;
    w = h;
    h = t;
  }
  if (w > 0 && h > 0) {
    const r = w / h;
    if (r >= LANDSCAPE_MIN_RATIO) return "landscape";
    if (r <= PORTRAIT_MAX_RATIO) return "portrait";
    return "square";
  }
  const o = String(item.orientation ?? "").toLowerCase();
  if (o === "landscape" || o === "portrait" || o === "square") return o;
  return "unknown";
}
