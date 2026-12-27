import type { GalleryItem } from "@/components/types";
import { catalogBasenameForExport, gallerySelectionKey, joinGalleryMediaPath } from "@/lib/defaultFilmExport";

function posix(path: string): string {
  return path.trim().replace(/\\/g, "/");
}

function baseName(path: string): string {
  return path.split("/").pop() || path;
}

/** Every name a photo may be referred to by: basename, relative file, selection key, full path. */
function itemNames(item: GalleryItem): string[] {
  return [catalogBasenameForExport(item), item.file, gallerySelectionKey(item), item.path]
    .map((v) => posix(v ?? ""))
    .filter(Boolean);
}

export function itemMatchesName(item: GalleryItem, name: string): boolean {
  return itemNames(item).some((n) => n === name || baseName(n) === name);
}

/**
 * Turn the file names / paths of an assistant result into gallery items. Photos not loaded yet
 * get a minimal item pointing under ``root`` (or at the static Showcase path).
 */
export function resolveGalleryItems(
  items: GalleryItem[],
  root: string | null,
  files: string[],
  paths: string[] = [],
): GalleryItem[] {
  const byName = new Map(items.flatMap((it) => itemNames(it).map((name) => [name, it] as const)));
  return Array.from({ length: Math.max(files.length, paths.length) }, (_, i) => {
    const ref = posix(files[i] || paths[i]);
    const file = baseName(ref);
    const hit = byName.get(ref) ?? byName.get(file);
    if (hit) return hit;
    const path = paths[i]?.startsWith("/showcase/") ? paths[i] : joinGalleryMediaPath(root, ref);
    const isStatic = path.startsWith("/showcase/") || path.startsWith("/demo/");
    return { file, path, path_quoted: isStatic ? path : encodeURIComponent(path) };
  });
}
