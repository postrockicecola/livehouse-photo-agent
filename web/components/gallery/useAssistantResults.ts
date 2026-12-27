"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { stringList } from "@/components/agent/toolCalls";
import type { SessionVibe } from "@/components/gallery/useSessionVibe";
import type { GalleryItem } from "@/components/types";
import { gallerySelectionKey } from "@/lib/defaultFilmExport";
import { clearVibePreviewRequest, onGalleryAction, vibePreviewRequested } from "@/lib/galleryActions";
import { itemMatchesName, resolveGalleryItems } from "@/lib/galleryItems";
import { fetchSessionVibe, sessionVibeMatched, type SessionVibeState } from "@/lib/sessionVibe";

const VIBE_PREVIEW_MAX = 40;

/** What the full-screen preview shows; ``selection`` follows the liked photos live. */
export type GalleryPreview =
  | { variant: "selection" }
  | { variant: "agent" | "vibe"; items: GalleryItem[] };

/** Shows what the chat assistant did (search, film look, picks, export) on the Gallery page. */
export function useAssistantResults({
  apiBase,
  items,
  basePath,
  selectedItems,
  sessionVibe,
  reload,
  setActionMsg,
}: {
  apiBase: string;
  items: GalleryItem[];
  basePath: string | null;
  selectedItems: GalleryItem[];
  sessionVibe: SessionVibe;
  reload: () => void;
  setActionMsg: (msg: string) => void;
}) {
  const [preview, setPreview] = useState<GalleryPreview | null>(null);
  /** Last search hits; shown without touching the liked selection. */
  const [results, setResults] = useState<GalleryItem[]>([]);
  const [showOnlyResults, setShowOnlyResults] = useState(false);
  const pendingVibeRef = useRef(false);
  /** Single-photo scope attached to the current Agent vibe turn. */
  const vibeFocusRef = useRef("");
  const { vibe, adopt, drop } = sessionVibe;

  const highlightedKeys = useMemo(
    () => new Set(results.map((it) => gallerySelectionKey(it)).filter(Boolean)),
    [results],
  );

  // Best guess at which photos to grade: last assistant shortlist → liked → all.
  const vibePool = useMemo(() => {
    if (preview && preview.variant !== "selection" && preview.items.length > 0) return preview.items;
    return selectedItems.length > 0 ? selectedItems : items;
  }, [preview, selectedItems, items]);

  const openVibePreview = useCallback(
    (sv: SessionVibeState, pool: GalleryItem[]) => {
      // Always surface the modal when we have a variant — matched=false used to
      // return early and looked like the ChatDock CTA did nothing.
      adopt(sv);
      if (pool.length === 0) {
        pendingVibeRef.current = true;
        setActionMsg(`助手已应用「${sv.label_zh}」，照片加载后将打开风格预览…`);
        return;
      }
      // A focused Agent conversation must never widen back to shortlist/all photos,
      // including delayed loads and repeated clicks from older chat turns.
      const focus = vibeFocusRef.current;
      const shown = focus
        ? pool.filter((it) => itemMatchesName(it, focus)).slice(0, 1)
        : pool.slice(0, VIBE_PREVIEW_MAX);
      if (shown.length === 0) {
        pendingVibeRef.current = true;
        setActionMsg(`正在加载当前照片 ${focus} 的风格预览…`);
        return;
      }
      pendingVibeRef.current = false;
      // Remount modal even if the previous vibe preview was still "open" in state.
      setPreview(null);
      window.setTimeout(() => setPreview({ variant: "vibe", items: shown }), 0);
      setActionMsg(
        sessionVibeMatched(sv)
          ? `助手已应用「${sv.label_zh}」，已打开风格预览`
          : `已写入「${sv.label_zh}」（匹配较弱），仍已打开风格预览`,
      );
    },
    [adopt, setActionMsg],
  );

  const showSearch = useCallback(
    (files: string[], paths: string[]) => {
      const hits = resolveGalleryItems(items, basePath, files, paths);
      setResults(hits);
      if (files.length === 0 && paths.length === 0) {
        setShowOnlyResults(false);
        setActionMsg("助手未找到匹配照片");
        return;
      }
      setPreview({ variant: "agent", items: hits });
      setActionMsg(`助手筛选 ${hits.length} 张，已打开预览`);
    },
    [items, basePath, setActionMsg],
  );

  const showVibe = useCallback(
    async (metadata: Record<string, unknown>) => {
      vibeFocusRef.current = String(metadata.focus_file || "").trim();
      reload();
      // Explicit clear only when skill sent session_vibe: null (not when metadata omitted).
      if (metadata.session_vibe === null) {
        drop();
        pendingVibeRef.current = false;
        vibeFocusRef.current = "";
        setActionMsg("助手已清除胶片风格");
        return;
      }
      let sv = metadata.session_vibe as SessionVibeState | null | undefined;
      if (!sv?.film_variant) {
        // CTA fallback / partial tool metadata — fetch persisted vibe then open.
        pendingVibeRef.current = true;
        setActionMsg("正在打开风格预览…");
        try {
          sv = (await fetchSessionVibe(apiBase)).session_vibe;
        } catch {
          pendingVibeRef.current = false;
          setActionMsg("打开风格预览失败，请稍后重试。");
          return;
        }
        if (!sv?.film_variant) {
          pendingVibeRef.current = false;
          setActionMsg("未找到已应用的胶片风格，请再让助手应用一次。");
          return;
        }
      }
      const named = resolveGalleryItems(items, basePath, stringList(metadata.files));
      openVibePreview(sv, named.length > 0 ? named : vibePool);
    },
    [apiBase, items, basePath, vibePool, drop, openVibePreview, reload, setActionMsg],
  );

  // ChatDock skills (search preview / select / vibe / export) → Gallery UI.
  useEffect(
    () =>
      onGalleryAction(({ action, metadata }) => {
        if (action === "search") {
          showSearch(stringList(metadata.files), stringList(metadata.paths));
        } else if (action === "reload_vibe") {
          void showVibe(metadata);
        } else if (action === "reload_curation") {
          reload();
          setActionMsg("助手已更新选片，正在刷新…");
        } else if (action === "export_done") {
          reload();
          setActionMsg("助手已触发导出（预览 + RAW）");
        }
      }),
    [showSearch, showVibe, reload, setActionMsg],
  );

  // A preview asked for on another page, or before photos + vibe were ready, opens once they are.
  useEffect(() => {
    if (vibePreviewRequested()) pendingVibeRef.current = true;
    if (!pendingVibeRef.current || !vibe?.film_variant || items.length === 0) return;
    clearVibePreviewRequest();
    openVibePreview(vibe, items);
  }, [vibe, items, openVibePreview]);

  return {
    preview,
    setPreview,
    results,
    showOnlyResults,
    setShowOnlyResults,
    highlightedKeys,
    /** Grade the shortlist, liked photos or everything with the current vibe. */
    previewVibe: () => {
      if (vibe) openVibePreview(vibe, vibePool);
    },
  };
}

export type AssistantResults = ReturnType<typeof useAssistantResults>;
