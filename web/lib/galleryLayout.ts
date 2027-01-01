/** Photos per row on upright screens; landscape screens pack rows by height instead. */
function uprightColumns(width: number): number {
  return width < 520 ? 1 : 2;
}

export type LayoutBox = { width: number; viewportWidth: number; viewportHeight: number };

/**
 * Split photos into rows of equal height that fill ``box.width``.
 *
 * On a landscape screen a row is about 60% of the screen height, so whole photos stay visible
 * whatever their orientation. ``fill`` is the aspect ratio the row is laid out for: larger than
 * the sum of its photos only in an unfinished last row, which then is not blown up.
 */
export function packRows(aspects: number[], box: LayoutBox): { start: number; end: number; fill: number }[] {
  const rows: { start: number; end: number; fill: number }[] = [];
  const sum = (start: number, end: number) => aspects.slice(start, end).reduce((a, b) => a + b, 0);

  if (box.viewportWidth <= box.viewportHeight || box.width <= 0) {
    const columns = uprightColumns(box.width);
    for (let start = 0; start < aspects.length; start += columns) {
      const end = Math.min(start + columns, aspects.length);
      const total = sum(start, end);
      rows.push({ start, end, fill: (total * columns) / (end - start) });
    }
    return rows;
  }

  const target = box.width / Math.max(220, box.viewportHeight * 0.6);
  let start = 0;
  let total = 0;
  for (let i = 0; i < aspects.length; i += 1) {
    const next = total + aspects[i];
    if (next < target) {
      total = next;
      continue;
    }
    // Break before or after this photo, whichever leaves the row height closer to the target.
    const breakBefore = i > start && target / total < next / target;
    const end = breakBefore ? i : i + 1;
    rows.push({ start, end, fill: breakBefore ? total : next });
    start = end;
    total = breakBefore ? aspects[i] : 0;
  }
  if (start < aspects.length) rows.push({ start, end: aspects.length, fill: Math.max(total, target) });
  return rows;
}
