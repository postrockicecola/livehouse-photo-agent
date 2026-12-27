"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { GalleryExportItem, GalleryItem } from "@/components/types";
import { catalogBasenameForExport, defaultFilmExportItem, gallerySelectionKey } from "@/lib/defaultFilmExport";
import {
  buildCurationSavePayload,
  fetchGalleryCuration,
  hydrateFeedbackFromCuration,
  likedKeysFromFeedback,
  saveGalleryCuration,
  setFeedbackVerdict,
  toggleFeedbackLikeReason,
  type CurationFeedbackEntry,
  type CurationLikeReason,
  type GalleryCurationState,
} from "@/lib/galleryCuration";

const AUTOSAVE_DEBOUNCE_MS = 700;

/** Liked photos, like reasons and per-photo export looks; loaded from and auto-saved to the session. */
export function useCuration({
  apiBase,
  items,
  basePath,
  reloadNonce,
  onSaved,
  onExportSpec,
}: {
  apiBase: string;
  items: GalleryItem[];
  basePath: string | null;
  reloadNonce: number;
  onSaved: () => void;
  /** A photo got an export look: chance to render it ahead of time. */
  onExportSpec: (spec: GalleryExportItem) => void;
}) {
  const [feedbackByKey, setFeedbackByKey] = useState<Record<string, CurationFeedbackEntry>>({});
  /** Per-file JPEG export intent from Lab strip（未设置时服务端仍对预览走默认胶片导出）. */
  const [exportByFile, setExportByFile] = useState<Record<string, GalleryExportItem>>({});
  /** ``undefined`` = not loaded; ``null`` = no file; object = apply when ``items`` ready. */
  const [pending, setPending] = useState<GalleryCurationState | null | undefined>(undefined);
  const [saveState, setSaveState] = useState<"idle" | "saving" | "saved" | "err">("idle");
  const hydratedRef = useRef(false);

  const selectedKeys = useMemo(() => new Set(likedKeysFromFeedback(feedbackByKey)), [feedbackByKey]);
  const selectedItems = useMemo(
    () => items.filter((it, idx) => selectedKeys.has(gallerySelectionKey(it, idx))),
    [items, selectedKeys],
  );

  useEffect(() => {
    if (!basePath) return;
    let cancelled = false;
    hydratedRef.current = false;
    void fetchGalleryCuration(apiBase)
      .then((data) => data.curation)
      .catch(() => null)
      .then((curation) => {
        if (!cancelled) setPending(curation);
      });
    return () => {
      cancelled = true;
    };
  }, [apiBase, basePath, reloadNonce]);

  useEffect(() => {
    if (pending === undefined) return;
    if (pending === null) {
      if (!hydratedRef.current) setFeedbackByKey({});
      hydratedRef.current = true;
      return;
    }
    setFeedbackByKey(hydrateFeedbackFromCuration(pending, items));
    if (Object.keys(pending.export_by_file ?? {}).length > 0) setExportByFile(pending.export_by_file);
    hydratedRef.current = true;
    setPending(undefined);
  }, [pending, items]);

  useEffect(() => {
    if (!hydratedRef.current || !basePath) return;
    const timer = setTimeout(() => {
      setSaveState("saving");
      void saveGalleryCuration(apiBase, buildCurationSavePayload(feedbackByKey, exportByFile))
        .then(() => {
          setSaveState("saved");
          onSaved();
        })
        .catch(() => setSaveState("err"));
    }, AUTOSAVE_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [apiBase, basePath, feedbackByKey, exportByFile, onSaved]);

  const keyOf = useCallback(
    (item: GalleryItem): string => {
      const idx = items.indexOf(item);
      return gallerySelectionKey(item, idx >= 0 ? idx : undefined);
    },
    [items],
  );

  const toggle = (item: GalleryItem, checked: boolean) => {
    const key = keyOf(item);
    if (!key) return;
    setFeedbackByKey((prev) => setFeedbackVerdict(prev, key, checked ? "liked" : null));
    if (!checked) {
      setExportByFile(({ [key]: _removed, ...rest }) => rest);
      return;
    }
    const spec = exportByFile[key] ?? defaultFilmExportItem(item);
    const file = catalogBasenameForExport(item);
    if (!spec || !file) return;
    onExportSpec({ ...spec, file });
    setExportByFile((prev) => (prev[key] ? prev : { ...prev, [key]: spec }));
  };

  const toggleLikeReason = (item: GalleryItem, reason: CurationLikeReason) => {
    const key = keyOf(item);
    if (key) setFeedbackByKey((prev) => toggleFeedbackLikeReason(prev, key, reason));
  };

  /** Like the photo and export it with ``spec``; returns the file name, or null when it has none. */
  const pickExportSpec = (item: GalleryItem, spec: GalleryExportItem): string | null => {
    const key = keyOf(item);
    const file = catalogBasenameForExport(item) ?? spec.file?.trim();
    if (!key || !file) return null;
    onExportSpec({ ...spec, file });
    setExportByFile((prev) => ({ ...prev, [key]: { ...spec, file } }));
    setFeedbackByKey((prev) => setFeedbackVerdict(prev, key, "liked"));
    return file;
  };

  const clear = () => {
    setFeedbackByKey({});
    setExportByFile({});
    if (hydratedRef.current) {
      void saveGalleryCuration(apiBase, buildCurationSavePayload({}, {})).catch(() => {});
    }
  };

  return {
    selectedKeys,
    selectedItems,
    feedbackByKey,
    exportByFile,
    saveState,
    keyOf,
    toggle,
    toggleLikeReason,
    pickExportSpec,
    clear,
  };
}

export type Curation = ReturnType<typeof useCuration>;
