"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import type { GalleryExportItem } from "@/components/types";
import {
  entryMatchesExport,
  styleEntryEnabled,
  styleEntryFilmUrl,
  styleEntryPlainUrl,
  type StyleEntry,
} from "@/lib/labStyles";

const STRIP_THUMB_MAX = 360;

/** Pick the strip thumb whose center is closest to the scroll container midpoint. */
function pickCenteredLutId(container: HTMLElement): string | null {
  const rect = container.getBoundingClientRect();
  const centerX = rect.left + rect.width / 2;
  const nodes = container.querySelectorAll<HTMLElement>("[data-lut-id]");
  let best: string | null = null;
  let bestDist = Infinity;
  nodes.forEach((node) => {
    const id = node.dataset.lutId?.trim();
    if (!id) return;
    const r = node.getBoundingClientRect();
    const dist = Math.abs(r.left + r.width / 2 - centerX);
    if (dist < bestDist) {
      bestDist = dist;
      best = id;
    }
  });
  return best;
}

type StyleStripProps = {
  entries: StyleEntry[];
  selectedId: string;
  apiBase: string;
  rotateDeg: number;
  onSelect: (id: string) => void;
  onWarmFilmPreview: (entry: StyleEntry) => void;
  chosenExport?: GalleryExportItem | null;
};

type LutStripThumbProps = {
  entry: StyleEntry;
  apiBase: string;
  rotateDeg: number;
  selected: boolean;
  exportPicked: boolean;
  onSelect: () => void;
  onWarmFilmPreview: () => void;
};

/** 先原图立即可见，进视口再换 film-render；失败回退原图。 */
function LutStripThumb({
  entry,
  apiBase,
  rotateDeg,
  selected,
  exportPicked,
  onSelect,
  onWarmFilmPreview,
}: LutStripThumbProps) {
  const plainUrl = styleEntryPlainUrl(apiBase, entry, STRIP_THUMB_MAX, rotateDeg);
  const filmUrl = styleEntryFilmUrl(apiBase, entry, STRIP_THUMB_MAX, rotateDeg);
  const disabled = !plainUrl && !filmUrl;
  const initial = plainUrl ?? filmUrl ?? "";

  const rootRef = useRef<HTMLButtonElement>(null);
  const upgradedRef = useRef(false);
  const [src, setSrc] = useState(initial);

  useEffect(() => {
    upgradedRef.current = false;
    setSrc(plainUrl ?? filmUrl ?? "");
  }, [plainUrl, filmUrl, entry.id]);

  useEffect(() => {
    if (!filmUrl || !plainUrl || filmUrl === plainUrl) return;
    const root = rootRef.current;
    if (!root) return;

    const observer = new IntersectionObserver(
      (hits) => {
        if (!hits.some((e) => e.isIntersecting) || upgradedRef.current) return;
        upgradedRef.current = true;
        observer.disconnect();
        const probe = new Image();
        probe.onload = () => setSrc(filmUrl);
        probe.onerror = () => {
          /* 保持原图 */
        };
        probe.src = filmUrl;
      },
      { root: null, rootMargin: "0px 180px", threshold: 0.01 },
    );
    observer.observe(root);
    return () => observer.disconnect();
  }, [filmUrl, plainUrl, entry.id]);

  const onImgError = useCallback(() => {
    if (plainUrl && src !== plainUrl) setSrc(plainUrl);
  }, [plainUrl, src]);

  const edgeLabel = entry.label.replace(/^Film\s*·\s*/i, "").trim() || entry.label;

  return (
    <div className="flex w-12 shrink-0 flex-col items-stretch gap-1 sm:w-[3.25rem]">
      <button
        ref={rootRef}
        type="button"
        data-lut-id={entry.id}
        disabled={disabled}
        title={entry.label}
        onClick={() => !disabled && onSelect()}
        onMouseEnter={() => onWarmFilmPreview()}
        onFocus={() => onWarmFilmPreview()}
        className={[
          "group/lut relative h-[4.5rem] short:!h-11 w-full overflow-hidden rounded-[1px] outline-none transition-[box-shadow,filter] duration-200 sm:h-20",
          disabled ? "cursor-not-allowed" : "",
          selected
            ? "shadow-[inset_0_0_0_1.5px_rgba(255,244,230,0.42)]"
            : "shadow-[inset_0_0_0_1px_rgba(255,244,230,0.1)] hover:shadow-[inset_0_0_0_1px_rgba(255,244,230,0.28)]",
          exportPicked && !selected ? "shadow-[inset_0_0_0_1px_rgba(255,244,230,0.3)]" : "",
        ].join(" ")}
      >
        <div className="relative h-full w-full bg-[var(--luma-bg)]">
          {src ? (
            <img
              src={src}
              alt=""
              className={[
                "h-full w-full object-cover transition-[filter,opacity] duration-200",
                selected
                  ? "opacity-100 brightness-100 saturate-100"
                  : "opacity-[0.72] brightness-[0.82] saturate-[0.9] group-hover/lut:opacity-95 group-hover/lut:brightness-95",
              ].join(" ")}
              loading="lazy"
              decoding="async"
              onError={onImgError}
            />
          ) : (
            <div className="flex h-full items-center justify-center text-[8px] text-white/20">—</div>
          )}
        </div>
      </button>
      <span
        className={[
          "truncate text-center font-mono text-[7px] uppercase tracking-[0.08em]",
          selected ? "text-[rgba(255,244,230,0.55)]" : "text-white/22",
        ].join(" ")}
        title={entry.label}
      >
        {edgeLabel}
      </span>
    </div>
  );
}

export function StyleStrip({
  entries,
  selectedId,
  apiBase,
  rotateDeg,
  onSelect,
  onWarmFilmPreview,
  chosenExport,
}: StyleStripProps) {
  const scrollRef = useRef<HTMLDivElement>(null);

  /** The strip is being scrolled by hand, so the centered look becomes the selection. */
  const userScrollingRef = useRef(false);
  /** Selection that came from scrolling; the strip is already there and must not be moved again. */
  const scrolledToRef = useRef("");

  // Click, keyboard or default selection: bring it to the center. The strip animates past other
  // looks on the way, so this scroll must not select anything.
  useEffect(() => {
    if (scrolledToRef.current === selectedId) return;
    scrolledToRef.current = "";
    userScrollingRef.current = false;
    scrollRef.current
      ?.querySelector(`[data-lut-id="${CSS.escape(selectedId)}"]`)
      ?.scrollIntoView({ behavior: "auto", inline: "center", block: "nearest" });
  }, [selectedId, entries]);

  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    let raf = 0;
    const markUser = () => {
      userScrollingRef.current = true;
    };
    const onWheel = (e: WheelEvent) => {
      if (e.deltaX !== 0 || e.shiftKey) markUser();
    };
    const onPointerDown = (e: PointerEvent) => {
      // The container itself is only hit on its scrollbar.
      if (e.target === el) markUser();
    };
    const syncSelection = () => {
      raf = 0;
      if (!userScrollingRef.current) return;
      const id = pickCenteredLutId(el);
      if (!id || id === selectedId) return;
      scrolledToRef.current = id;
      onSelect(id);
    };
    const onScroll = () => {
      if (!raf) raf = window.requestAnimationFrame(syncSelection);
    };
    el.addEventListener("wheel", onWheel, { passive: true });
    el.addEventListener("touchmove", markUser, { passive: true });
    el.addEventListener("pointerdown", onPointerDown);
    el.addEventListener("scroll", onScroll, { passive: true });
    return () => {
      if (raf) window.cancelAnimationFrame(raf);
      el.removeEventListener("wheel", onWheel);
      el.removeEventListener("touchmove", markUser);
      el.removeEventListener("pointerdown", onPointerDown);
      el.removeEventListener("scroll", onScroll);
    };
  }, [onSelect, selectedId]);

  return (
    <div
      className="lab-film-strip shrink-0 border-t border-[var(--luma-stroke)]"
      data-lut-rail
      aria-label="Film strip"
    >
      <span className="lab-film-strip-edge" aria-hidden>
        Luma · Emulsion
      </span>
      <div ref={scrollRef} className="lab-lut-scroll px-8 sm:px-10">
        {entries.map((entry, index) => {
          const enabled = styleEntryEnabled(entry);
          const selected = entry.id === selectedId && enabled;
          const exportPicked = entryMatchesExport(entry, chosenExport);
          const previousGroup = index > 0 ? entries[index - 1]?.group : undefined;
          const showGroup = Boolean(entry.group && entry.group !== previousGroup);
          return (
            <div key={entry.id} className="flex shrink-0 items-end gap-1.5">
              {showGroup ? (
                <span className="mb-5 [writing-mode:vertical-rl] font-mono text-[7px] tracking-[0.16em] text-white/25">
                  {entry.group}
                </span>
              ) : null}
              <LutStripThumb
                entry={entry}
                apiBase={apiBase}
                rotateDeg={rotateDeg}
                selected={selected}
                exportPicked={exportPicked}
                onSelect={() => onSelect(entry.id)}
                onWarmFilmPreview={() => onWarmFilmPreview(entry)}
              />
            </div>
          );
        })}
      </div>
    </div>
  );
}
