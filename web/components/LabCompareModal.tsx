"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { LabInfoPanel } from "@/components/lab/LabInfoPanel";
import { MainPreview } from "@/components/lab/MainPreview";
import { StyleStrip } from "@/components/lab/StyleStrip";
import { preloadFilmPreviewUrl, preloadFilmPreviewUrls } from "@/lib/filmPreviewPreload";
import type { CurationLikeReason } from "@/lib/galleryCuration";
import {
  buildStyleEntries,
  pickDefaultStyleId,
  styleEntryEnabled,
  styleEntryExportItem,
  styleEntryFilmUrl,
  styleEntryPlainUrl,
  type StyleEntry,
} from "@/lib/labStyles";
import { OPTICAL_NEUTRAL, opticalCacheKey, type OpticalConsoleState } from "@/lib/opticalConsole";
import { useFocusTrap } from "@/lib/useFocusTrap";
import { OpticalConsolePanel } from "./OpticalConsolePanel";
import type { GalleryExportItem, GalleryItem } from "./types";

type Props = {
  item: GalleryItem;
  apiBase: string;
  onClose: () => void;
  /** When set, strip thumbnails show「选此效果」and highlight the row matching this spec. */
  chosenExport?: GalleryExportItem | null;
  onPickExportStyle?: (spec: GalleryExportItem, label: string) => void;
  /** Homepage session vibe: default strip selection when opening Lab. */
  sessionFilmVariant?: string | null;
  /** Same key as grid selection / ``gallery_curation`` feedback. */
  selectionKey?: string;
  isSelected?: boolean;
  likeReasons?: CurationLikeReason[];
  onToggleSelection?: (checked: boolean) => void;
  onToggleLikeReason?: (reason: CurationLikeReason) => void;
};

/** 左栏 + 主图 + 右侧光学控制台 */
const LAB_BODY_GRID =
  "grid min-h-0 flex-1 grid-cols-[min(18%,300px)_minmax(0,1fr)] lg:grid-cols-[min(18%,300px)_minmax(0,1fr)_260px]";
/** Fast plain JPEG for instant paint; film grade loads on top when ready. */
const MAIN_PREVIEW_PLAIN_MAX = 1100;
/** Lab main stage film-render — 896 hits server fast-JPEG path and keeps variant hops snappy. */
const MAIN_PREVIEW_FILM_MAX = 896;
const OPTICAL_PREVIEW_DEBOUNCE_MS = 90;
const STEP_BY_KEY: Record<string, 1 | -1 | undefined> = {
  ArrowRight: 1,
  ArrowDown: 1,
  j: 1,
  J: 1,
  ArrowLeft: -1,
  ArrowUp: -1,
  k: -1,
  K: -1,
};
/** How many strip neighbours on each side are warmed first. */
const NEIGHBOR_PRELOAD = 6;

type LabToolbarProps = {
  previewLabel: string;
  onClose: () => void;
};

function LabToolbar({ previewLabel, onClose }: LabToolbarProps) {
  return (
    <header className="flex shrink-0 items-center justify-between gap-3 border-b border-white/[0.05] bg-[#050505] px-3 py-1.5 sm:px-4">
      <p className="min-w-0 truncate text-[10px] font-light tracking-wide text-white/28" title={previewLabel}>
        {previewLabel}
      </p>
      <div className="flex shrink-0 items-center gap-3">
        <span className="hidden text-[9px] font-light text-white/18 sm:inline">
          <kbd className="text-white/28">←→</kbd> <kbd className="text-white/28">JK</kbd>
        </span>
        <button
          type="button"
          onClick={onClose}
          className="text-[10px] font-light text-white/40 transition-colors hover:text-white/65"
          title="关闭 (Esc)"
        >
          Esc
        </button>
      </div>
    </header>
  );
}

type LabBottomBarProps = {
  canSetFinalResult: boolean;
  onClose: () => void;
  onSetFinalResult: () => void;
};

function LabBottomBar({ canSetFinalResult, onClose, onSetFinalResult }: LabBottomBarProps) {
  return (
    <footer className="flex shrink-0 items-center justify-end gap-2 border-t border-white/[0.05] bg-[#050505] px-3 py-1.5 sm:px-4 max-lg:short:absolute max-lg:short:bottom-0 max-lg:short:right-16 max-lg:short:z-30 max-lg:short:border-0 max-lg:short:bg-transparent max-lg:short:py-0.5">
      <button
        type="button"
        onClick={onClose}
        className="px-2 py-1 text-[10px] font-light text-white/35 transition-colors hover:text-white/55"
      >
        返回
      </button>
      <button
        type="button"
        disabled={!canSetFinalResult}
        onClick={onSetFinalResult}
        className="px-2 py-1 text-[10px] font-light text-white/45 transition-colors hover:text-white/65 disabled:text-white/18"
      >
        设为导出规格
      </button>
    </footer>
  );
}

export function LabCompareModal({
  item,
  apiBase,
  onClose,
  chosenExport,
  onPickExportStyle,
  sessionFilmVariant,
  selectionKey = "",
  isSelected = false,
  likeReasons = [],
  onToggleSelection,
  onToggleLikeReason,
}: Props) {
  const rotateDeg = Number(item.rotate_degrees ?? 0);
  const entries = useMemo(() => buildStyleEntries(item), [item]);
  const enabledEntries = useMemo(() => entries.filter(styleEntryEnabled), [entries]);
  const isOpen = enabledEntries.length > 0;

  const [selectedId, setSelectedId] = useState("");
  const [optical, setOptical] = useState<OpticalConsoleState>(OPTICAL_NEUTRAL);
  const [debouncedOptical, setDebouncedOptical] = useState<OpticalConsoleState>(OPTICAL_NEUTRAL);
  const [opticalDrawerOpen, setOpticalDrawerOpen] = useState(false);

  useEffect(() => {
    setOptical(OPTICAL_NEUTRAL);
    setDebouncedOptical(OPTICAL_NEUTRAL);
  }, [item.path, item.file]);

  useEffect(() => {
    const timer = window.setTimeout(() => setDebouncedOptical(optical), OPTICAL_PREVIEW_DEBOUNCE_MS);
    return () => window.clearTimeout(timer);
  }, [optical]);

  useEffect(() => {
    setSelectedId((prev) =>
      enabledEntries.some((e) => e.id === prev) ? prev : pickDefaultStyleId(enabledEntries, sessionFilmVariant),
    );
  }, [enabledEntries, sessionFilmVariant]);

  useEffect(() => {
    if (!isOpen) return;
    const prev = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.body.style.overflow = prev;
    };
  }, [isOpen]);

  const selected = useMemo(() => {
    const byId = (id: string) => enabledEntries.find((e) => e.id === id);
    return byId(selectedId) ?? byId(pickDefaultStyleId(enabledEntries, sessionFilmVariant)) ?? enabledEntries[0] ?? null;
  }, [enabledEntries, selectedId, sessionFilmVariant]);

  const onStripSelect = useCallback(
    (id: string) => {
      setSelectedId(id);
      const nextOptical = entries.find((e) => e.id === id)?.optical ?? OPTICAL_NEUTRAL;
      setOptical(nextOptical);
      setDebouncedOptical(nextOptical);
    },
    [entries],
  );

  const stepStripSelection = useCallback(
    (delta: number) => {
      const n = enabledEntries.length;
      if (n === 0) return;
      const cur = Math.max(0, enabledEntries.findIndex((e) => e.id === selectedId));
      onStripSelect(enabledEntries[(cur + delta + n) % n].id);
    },
    [enabledEntries, selectedId, onStripSelect],
  );

  const plainUrl = selected ? styleEntryPlainUrl(apiBase, selected, MAIN_PREVIEW_PLAIN_MAX, rotateDeg) : null;
  const filmUrl = selected
    ? styleEntryFilmUrl(apiBase, selected, MAIN_PREVIEW_FILM_MAX, rotateDeg, debouncedOptical)
    : null;

  const mainFilmUrl = useCallback(
    (entry: StyleEntry) => styleEntryFilmUrl(apiBase, entry, MAIN_PREVIEW_FILM_MAX, rotateDeg),
    [apiBase, rotateDeg],
  );

  // Warm the looks next to the selection first, then the rest of the strip.
  useEffect(() => {
    const n = enabledEntries.length;
    if (n === 0) return;
    const idx = Math.max(0, enabledEntries.findIndex((e) => e.id === selectedId));
    const urls: (string | null)[] = [];
    for (let d = -NEIGHBOR_PRELOAD; d <= NEIGHBOR_PRELOAD; d += 1) {
      if (d !== 0) urls.push(mainFilmUrl(enabledEntries[(((idx + d) % n) + n) % n]));
    }
    preloadFilmPreviewUrls(urls);
  }, [selectedId, enabledEntries, mainFilmUrl]);

  useEffect(() => {
    preloadFilmPreviewUrls(enabledEntries.map(mainFilmUrl));
  }, [enabledEntries, mainFilmUrl]);

  useEffect(() => {
    preloadFilmPreviewUrl(filmUrl);
  }, [filmUrl]);

  useEffect(() => {
    if (!isOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        onClose();
        return;
      }
      const tag = (e.target as HTMLElement | null)?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
      const delta = STEP_BY_KEY[e.key];
      if (!delta) return;
      e.preventDefault();
      stepStripSelection(delta);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose, isOpen, stepStripSelection]);

  const exportSpec = useMemo(
    () => (selected ? styleEntryExportItem(item, selected, optical) : null),
    [item, selected, optical],
  );

  const dialogRef = useRef<HTMLDivElement>(null);
  useFocusTrap(isOpen, dialogRef);

  if (!selected) return null;

  const filmMode = Boolean(selected.filmVariant);
  const opticalPanel = (
    <OpticalConsolePanel
      value={optical}
      onChange={setOptical}
      onScrubEnd={() => setDebouncedOptical(optical)}
      filmMode={filmMode}
      pendingPreview={filmMode && opticalCacheKey(optical) !== opticalCacheKey(debouncedOptical)}
    />
  );

  return (
    <div
      ref={dialogRef}
      tabIndex={-1}
      className="luma-overlay-in fixed inset-0 z-50 flex flex-col outline-none"
      role="dialog"
      aria-modal="true"
      aria-label="风格对比"
    >
      <button
        type="button"
        className="absolute inset-0 z-0 border-0 bg-[#0a0a0a]/[0.96] backdrop-blur-[32px] backdrop-brightness-[0.45] backdrop-saturate-150 motion-reduce:backdrop-blur-sm motion-reduce:backdrop-brightness-100"
        aria-label="关闭预览，返回相册"
        onClick={onClose}
      />

      <div
        className="relative z-10 flex h-[100dvh] min-h-0 w-full flex-col pointer-events-auto overflow-hidden"
        onClick={(e) => e.stopPropagation()}
      >
        <LabToolbar previewLabel={selected.label} onClose={onClose} />

        <div className={LAB_BODY_GRID}>
          <LabInfoPanel
            item={item}
            sessionFilmVariant={sessionFilmVariant}
            selectionKey={selectionKey}
            isSelected={Boolean(selectionKey && isSelected)}
            likeReasons={likeReasons}
            onToggleSelection={selectionKey ? onToggleSelection : undefined}
            onToggleLikeReason={selectionKey ? onToggleLikeReason : undefined}
          />
          <div className="flex min-h-0 min-w-0 flex-col">
            <MainPreview
              variantKey={`${selected.id}:${selected.filmVariant ?? "plain"}:${rotateDeg}`}
              plainUrl={plainUrl}
              filmUrl={filmUrl ?? plainUrl}
            />
            <StyleStrip
              entries={entries}
              selectedId={selectedId}
              apiBase={apiBase}
              rotateDeg={rotateDeg}
              onSelect={onStripSelect}
              onWarmFilmPreview={(entry) => preloadFilmPreviewUrl(mainFilmUrl(entry))}
              chosenExport={chosenExport}
            />
          </div>
          <div className="hidden min-h-0 lg:flex">{opticalPanel}</div>
        </div>

        <div className="relative z-20 shrink-0 border-t border-white/[0.06] bg-[#0c0c0e]/95 max-lg:short:flex max-lg:short:flex-col-reverse lg:hidden">
          <button
            type="button"
            aria-expanded={opticalDrawerOpen}
            onClick={() => setOpticalDrawerOpen((v) => !v)}
            className="flex w-full items-center justify-between px-4 py-2.5 text-left text-[11px] text-white/55 short:py-1.5"
          >
            <span>光呼吸控制台</span>
            <span className="font-mono text-[10px] text-white/30">{opticalDrawerOpen ? "收起" : "展开"}</span>
          </button>
          {opticalDrawerOpen ? (
            <div className="max-h-[42dvh] overflow-y-auto border-t border-white/[0.05]">
              {opticalPanel}
            </div>
          ) : null}
        </div>

        <LabBottomBar
          canSetFinalResult={Boolean(onPickExportStyle && exportSpec)}
          onClose={onClose}
          onSetFinalResult={() => exportSpec && onPickExportStyle?.(exportSpec, selected.label)}
        />
      </div>
    </div>
  );
}