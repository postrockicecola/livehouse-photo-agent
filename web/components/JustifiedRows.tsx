"use client";

import { useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { packRows, type LayoutBox } from "@/lib/galleryLayout";

/** Mobile browsers resize the viewport while their toolbar slides; that must not reshuffle the photos. */
const TOOLBAR_HEIGHT = 120;

/** Photos in order, packed into rows that fit the screen (see ``packRows``). */
export function JustifiedRows<T>({
  items,
  keyOf,
  aspectOf,
  renderItem,
}: {
  items: T[];
  keyOf: (item: T, index: number) => string;
  /** Width / height. */
  aspectOf: (item: T, index: number) => number;
  renderItem: (item: T, index: number) => ReactNode;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const [box, setBox] = useState<LayoutBox>({ width: 0, viewportWidth: 0, viewportHeight: 0 });

  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const sync = () => {
      const next = { width: el.clientWidth, viewportWidth: window.innerWidth, viewportHeight: window.innerHeight };
      setBox((prev) =>
        prev.width === next.width &&
        prev.viewportWidth === next.viewportWidth &&
        Math.abs(prev.viewportHeight - next.viewportHeight) < TOOLBAR_HEIGHT
          ? prev
          : next,
      );
    };
    sync();
    const ro = new ResizeObserver(sync);
    ro.observe(el);
    window.addEventListener("resize", sync);
    return () => {
      ro.disconnect();
      window.removeEventListener("resize", sync);
    };
  }, []);

  const aspects = items.map(aspectOf);
  const signature = aspects.join();
  // eslint-disable-next-line react-hooks/exhaustive-deps -- ``signature`` stands for ``aspects``
  const rows = useMemo(() => packRows(aspects, box), [signature, box]);

  return (
    <div ref={ref} role="presentation" className="flex w-full min-w-0 flex-col gap-[6px] sm:gap-2">
      {rows.map(({ start, end, fill }) => {
        const own = aspects.slice(start, end);
        const spare = fill - own.reduce((a, b) => a + b, 0);
        const columns = spare > 1e-3 ? [...own, spare] : own;
        return (
          <div
            key={keyOf(items[start], start)}
            role="presentation"
            className="grid min-w-0 items-start gap-[6px] sm:gap-2"
            style={{ gridTemplateColumns: columns.map((a) => `minmax(0, ${a}fr)`).join(" ") }}
          >
            {items.slice(start, end).map((item, offset) => renderItem(item, start + offset))}
          </div>
        );
      })}
    </div>
  );
}
