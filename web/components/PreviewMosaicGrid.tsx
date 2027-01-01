"use client";

import { useCallback, useState, type SyntheticEvent } from "react";
import { JustifiedRows } from "@/components/JustifiedRows";
import type { GalleryItem } from "@/components/types";
import { previewLayoutOrient } from "@/lib/previewMosaicLayout";

type MosaicRow = {
  key: string;
  item: GalleryItem;
  label: string;
  url: string | null;
  index: number;
};

type Props = {
  rows: MosaicRow[];
  indexPad: number;
};

type IntrinsicSize = { w: number; h: number };

function layoutSizeHint(item: GalleryItem): IntrinsicSize | null {
  let w = Number(item.width) || 0;
  let h = Number(item.height) || 0;
  const rot = Math.abs(Math.trunc(Number(item.rotate_degrees ?? 0)) % 360);
  if ((rot === 90 || rot === 270) && w > 0 && h > 0) {
    const t = w;
    w = h;
    h = t;
  }
  if (w > 0 && h > 0) return { w, h };
  return null;
}

function aspectRatio(item: GalleryItem, measured: IntrinsicSize | undefined): number {
  const m = measured ?? layoutSizeHint(item);
  if (m) return m.w / m.h;
  const o = previewLayoutOrient(item);
  if (o === "portrait") return 2 / 3;
  if (o === "landscape") return 3 / 2;
  return 1;
}

export function PreviewMosaicGrid({ rows, indexPad }: Props) {
  const [measuredByKey, setMeasuredByKey] = useState<Map<string, IntrinsicSize>>(() => new Map());

  const onTileMeasure = useCallback((key: string, size: IntrinsicSize) => {
    setMeasuredByKey((prev) => {
      const cur = prev.get(key);
      if (cur && cur.w === size.w && cur.h === size.h) return prev;
      const next = new Map(prev);
      next.set(key, size);
      return next;
    });
  }, []);

  return (
    <div role="list" aria-label="选中预览">
      <JustifiedRows
        items={rows}
        keyOf={(row) => row.key}
        aspectOf={(row) => aspectRatio(row.item, measuredByKey.get(row.key))}
        renderItem={(row) => (
          <MosaicTile
            key={row.key}
            row={row}
            aspect={aspectRatio(row.item, measuredByKey.get(row.key))}
            indexPad={indexPad}
            onMeasure={onTileMeasure}
          />
        )}
      />
    </div>
  );
}

function MosaicTile({
  row,
  aspect,
  indexPad,
  onMeasure,
}: {
  row: MosaicRow;
  /** Reserves the place while the film render is loading. */
  aspect: number;
  indexPad: number;
  onMeasure: (key: string, size: IntrinsicSize) => void;
}) {
  const { item } = row;
  const num = String(row.index).padStart(indexPad, "0");
  const orient = previewLayoutOrient(item);

  const onImgLoad = useCallback(
    (e: SyntheticEvent<HTMLImageElement>) => {
      const img = e.currentTarget;
      if (img.naturalWidth > 0 && img.naturalHeight > 0) {
        onMeasure(row.key, { w: img.naturalWidth, h: img.naturalHeight });
      }
    },
    [onMeasure, row.key],
  );

  return (
    <article
      className="group/tile relative block w-full min-w-0 overflow-hidden rounded-[2px] leading-none"
      data-orientation={orient}
      role="listitem"
    >
      {row.url ? (
        <img
          src={row.url}
          alt={row.label}
          onLoad={onImgLoad}
          style={{ aspectRatio: aspect }}
          className="block h-auto w-full align-bottom transition-[filter,transform] duration-500 ease-[cubic-bezier(0.16,1,0.3,1)] motion-safe:group-hover/tile:brightness-[1.03] motion-safe:group-hover/tile:scale-[1.008]"
          loading="lazy"
          decoding="async"
          draggable={false}
        />
      ) : (
        <div className="flex min-h-[100px] w-full items-center justify-center bg-white/[0.03] text-center text-[11px] font-light text-white/35">
          无法生成预览
        </div>
      )}
      <span className="pointer-events-none absolute left-2 top-2 z-10 rounded-[4px] bg-black/45 px-1.5 py-0.5 text-[9px] font-light tabular-nums tracking-[0.12em] text-white/70 backdrop-blur-[2px]">
        {num}
      </span>
      <div className="pointer-events-none absolute inset-x-0 bottom-0 z-10 bg-gradient-to-t from-black/70 via-black/25 to-transparent px-2.5 pb-2 pt-8 opacity-0 transition-opacity duration-300 group-hover/tile:opacity-100 group-focus-within/tile:opacity-100">
        <p className="truncate text-[11px] font-light text-white/90">{item.file ?? "Untitled"}</p>
        <p className="mt-0.5 truncate text-[9px] font-light text-white/50">{row.label}</p>
      </div>
    </article>
  );
}
