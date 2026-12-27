/** URL builders for the two image endpoints: ``GET /image`` and ``GET /api/lab/film-render``. */

/** Normalize ``path`` query segment: single encode layer for FastAPI (works with urllib-quoted + raw paths). */
function pathQueryValue(pathFragment: string): string {
  const t = pathFragment.trim();
  if (!t) return t;
  try {
    return encodeURIComponent(decodeURIComponent(t));
  } catch {
    return encodeURIComponent(t);
  }
}

function rotateQuery(rotateDeg: number): string {
  return rotateDeg ? `&rotate=${rotateDeg}` : "";
}

function jsonQuery(name: string, payload: Record<string, number> | null | undefined): string {
  return payload && Object.keys(payload).length > 0
    ? `&${name}=${encodeURIComponent(JSON.stringify(payload))}`
    : "";
}

/** Plain preview JPEG. */
export function plainImageUrl(apiBase: string, pathQuoted: string, maxSide: number, rotateDeg = 0): string {
  return `${apiBase}/image?path=${pathQueryValue(pathQuoted)}&max_side=${maxSide}${rotateQuery(rotateDeg)}`;
}

/** Film look rendered on demand; ``intensity`` 1.0 = full preset. */
export function filmRenderUrl(
  apiBase: string,
  sourcePathQuoted: string,
  variant: string,
  maxSide: number,
  options: {
    rotateDeg?: number;
    adjust?: Record<string, number> | null;
    optical?: Record<string, number> | null;
    intensity?: number | null;
  } = {},
): string {
  const intensity = Number(options.intensity ?? 1);
  const intensityQuery =
    Number.isFinite(intensity) && Math.abs(intensity - 1) > 1e-3
      ? `&intensity=${encodeURIComponent(String(Math.min(1.75, Math.max(0, intensity))))}`
      : "";
  return [
    `${apiBase}/api/lab/film-render?path=${pathQueryValue(sourcePathQuoted)}`,
    `&variant=${encodeURIComponent(variant)}&max_side=${maxSide}`,
    rotateQuery(options.rotateDeg ?? 0),
    jsonQuery("adjust", options.adjust),
    jsonQuery("optical", options.optical),
    intensityQuery,
  ].join("");
}
