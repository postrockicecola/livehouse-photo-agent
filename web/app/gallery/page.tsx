"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";
import { writeGalleryFocusContext } from "@/components/agent/agentChat";
import { GalleryHeader } from "@/components/gallery/GalleryHeader";
import { GalleryToolsPanel } from "@/components/gallery/GalleryToolsPanel";
import { SelectionBar } from "@/components/gallery/SelectionBar";
import { useAssistantResults, type GalleryPreview } from "@/components/gallery/useAssistantResults";
import { useCuration } from "@/components/gallery/useCuration";
import { useGalleryFeed } from "@/components/gallery/useGalleryFeed";
import { useGalleryTasks } from "@/components/gallery/useGalleryTasks";
import { useQueueStatus } from "@/components/gallery/useQueueStatus";
import { useSessionVibe, type SessionVibe } from "@/components/gallery/useSessionVibe";
import { useTasteProfile } from "@/components/gallery/useTasteProfile";
import { GalleryEmptyState } from "@/components/GalleryEmptyState";
import { GalleryMasonry } from "@/components/GalleryMasonry";
import { LabCompareModal } from "@/components/LabCompareModal";
import { SelectedPreviewModal } from "@/components/SelectedPreviewModal";
import { StudioAppNav } from "@/components/studio/StudioAppNav";
import type { GalleryItem } from "@/components/types";
import { LoadingState } from "@/components/ui/states";
import { getApiBase } from "@/lib/apiBase";
import { catalogBasenameForExport } from "@/lib/defaultFilmExport";
import { isShowcaseClient } from "@/lib/showcase";

const API_BASE = getApiBase();
const SHOWCASE = isShowcaseClient();

/** Lift the global Chat FAB above the selection rail so they don't collide. */
function useChatDockLift(lifted: boolean) {
  useEffect(() => {
    if (!lifted) return;
    const root = document.documentElement;
    root.style.setProperty("--luma-chat-bottom", "5.75rem");
    return () => {
      root.style.removeProperty("--luma-chat-bottom");
    };
  }, [lifted]);
}

/** Calls ``onVisible`` when the end of the list comes close to the viewport. */
function LoadMoreSentinel({ onVisible, children }: { onVisible: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (!ref.current) return;
    const io = new IntersectionObserver(([entry]) => entry.isIntersecting && onVisible(), {
      rootMargin: "600px 0px",
    });
    io.observe(ref.current);
    return () => io.disconnect();
  }, [onVisible]);
  return (
    <div
      ref={ref}
      className="mx-auto mb-6 min-h-[1rem] w-full max-w-md text-center text-[10px] tracking-wide text-white/22"
    >
      {children}
    </div>
  );
}

/** Film look forced onto a full-screen preview: search hits stay ungraded, a vibe preview is always graded. */
function previewVibeProps(variant: GalleryPreview["variant"], sessionVibe: SessionVibe) {
  const vibe = variant === "agent" ? null : variant === "vibe" ? sessionVibe.vibe : sessionVibe.matched;
  return {
    sessionFilmVariant: vibe?.film_variant ?? null,
    sessionFilmIntensity: vibe?.intensity ?? null,
    useSessionVibe: variant === "selection" ? sessionVibe.exportWithVibe : Boolean(vibe?.film_variant),
  };
}

export default function GalleryPage() {
  const [actionMsg, setActionMsg] = useState("");
  /** Photo open in the Lab. */
  const [labItem, setLabItem] = useState<GalleryItem | null>(null);

  const feed = useGalleryFeed(API_BASE, setActionMsg);
  const { items, basePath, reloadNonce, reload } = feed;
  const queue = useQueueStatus(API_BASE);
  const taste = useTasteProfile(API_BASE, basePath, reloadNonce);
  const sessionVibe = useSessionVibe(API_BASE, reloadNonce, setActionMsg);
  const tasks = useGalleryTasks(sessionVibe.exportWithVibe, setActionMsg);
  const curation = useCuration({
    apiBase: API_BASE,
    items,
    basePath,
    reloadNonce,
    onSaved: taste.refresh,
    onExportSpec: tasks.prewarmExport,
  });
  const { selectedItems, exportByFile } = curation;
  const assistant = useAssistantResults({
    apiBase: API_BASE,
    items,
    basePath,
    selectedItems,
    sessionVibe,
    reload,
    setActionMsg,
  });
  const { preview, setPreview, showOnlyResults } = assistant;
  const previewItems = preview?.variant === "selection" ? selectedItems : (preview?.items ?? []);

  useChatDockLift(selectedItems.length > 0);

  // Share Gallery focus with ChatDock (per-photo film recommend).
  useEffect(() => {
    writeGalleryFocusContext({
      focusFile: labItem && catalogBasenameForExport(labItem),
      selectedFiles: selectedItems.map((it) => catalogBasenameForExport(it) ?? ""),
    });
  }, [labItem, selectedItems]);

  /** Both dialogs listen for Esc; it closes the preview first when that is on top of the Lab. */
  const closeLab = () => {
    if (previewItems.length === 0) setLabItem(null);
  };

  const labKey = labItem ? curation.keyOf(labItem) : "";
  const labFeedback = curation.feedbackByKey[labKey];

  return (
    <div className="studio-grain relative flex min-h-screen flex-col bg-[var(--luma-bg)] text-[var(--luma-text)]">
      <StudioAppNav />
      {SHOWCASE ? (
        <div
          role="status"
          className="border-b border-amber-400/20 bg-amber-400/[0.07] px-[clamp(14px,3.5vw,44px)] py-2.5 text-center text-[11px] leading-relaxed text-amber-100/80"
        >
          Showcase · 只读演示（2026-04-16 keepers）· 可选片 / 预览 / 对话；导出与光学 Lab 请本地{" "}
          <span className="font-mono text-amber-100/55">./start_all.sh</span>
        </div>
      ) : null}
      <main className="flex flex-1 flex-col pb-8">
        {selectedItems.length > 0 ? (
          <div
            role="status"
            aria-live="polite"
            aria-atomic="true"
            className="fixed left-1/2 top-2 z-50 flex max-w-[min(18rem,calc(100vw-2rem))] -translate-x-1/2 items-center gap-1.5 rounded-[2px] border border-[var(--luma-stroke)] bg-black/45 px-2.5 py-1 font-mono text-[11px] text-white/50 backdrop-blur-[2px]"
          >
            <span className="text-white/35" aria-hidden>
              ✔
            </span>
            <span className="tabular-nums tracking-tight">
              已选 <span className="text-white/70">{selectedItems.length}</span> 张
            </span>
          </div>
        ) : null}

        <GalleryHeader
          feed={feed}
          tasteReady={taste.active}
          assistant={assistant}
          tools={
            <GalleryToolsPanel
              feed={feed}
              taste={taste}
              sessionVibe={sessionVibe}
              queue={queue}
              onPreviewVibe={assistant.previewVibe}
            />
          }
        />

        {feed.failure ? (
          <div className="mx-4 mb-3 rounded-[2px] border border-white/[0.04] px-3 py-2 text-[12px] text-white/40">
            {feed.failure}
          </div>
        ) : null}

        <div className="flex w-full min-w-0 flex-1 flex-col pt-2">
          {feed.loading && items.length === 0 ? (
            <div className="flex min-h-[70svh] items-center justify-center">
              <LoadingState label="加载相册…" />
            </div>
          ) : feed.empty ? (
            <GalleryEmptyState activeDir={basePath} loadSource={feed.loadSource} apiError={feed.error} onRetry={reload} />
          ) : (
            <div className="w-full min-w-0 flex-1">
              <div className="min-h-[min(88svh,100svh)] w-full pb-6">
                <GalleryMasonry
                  items={showOnlyResults ? assistant.results : items}
                  apiBase={API_BASE}
                  preserveOrder={showOnlyResults || feed.sort !== "overall"}
                  onOpenLab={setLabItem}
                  selectedKeys={curation.selectedKeys}
                  agentHighlightedKeys={assistant.highlightedKeys}
                  onToggleSelect={curation.toggle}
                />
              </div>
            </div>
          )}

          {!showOnlyResults && !feed.loading && !feed.empty && feed.paginated ? (
            <LoadMoreSentinel onVisible={feed.loadMore}>
              {feed.loadingMore ? (
                <span aria-live="polite">加载更多…</span>
              ) : !feed.hasMore ? (
                <span className="text-white/18">已全部加载</span>
              ) : null}
            </LoadMoreSentinel>
          ) : null}
        </div>

        {selectedItems.length > 0 ? (
          <SelectionBar
            count={selectedItems.length}
            saveState={curation.saveState}
            sessionVibe={sessionVibe}
            busy={tasks.busy}
            message={actionMsg}
            onPreview={() => setPreview({ variant: "selection" })}
            onExport={() => void tasks.exportItems(selectedItems, exportByFile)}
            onAnalyze={(mode) => void tasks.analyze(mode, basePath)}
            onClear={curation.clear}
          />
        ) : null}

        {preview && previewItems.length > 0 ? (
          <SelectedPreviewModal
            key={preview.variant}
            items={previewItems}
            exportByFile={exportByFile}
            apiBase={API_BASE}
            variant={preview.variant}
            onClose={() => setPreview(null)}
            {...previewVibeProps(preview.variant, sessionVibe)}
          />
        ) : null}

        {labItem ? (
          <LabCompareModal
            item={labItem}
            apiBase={API_BASE}
            onClose={closeLab}
            sessionFilmVariant={sessionVibe.matched?.film_variant ?? null}
            chosenExport={exportByFile[labKey] ?? null}
            selectionKey={labKey}
            isSelected={curation.selectedKeys.has(labKey)}
            likeReasons={labFeedback?.verdict === "liked" ? labFeedback.like_reasons : undefined}
            onToggleSelection={(checked) => curation.toggle(labItem, checked)}
            onToggleLikeReason={(reason) => curation.toggleLikeReason(labItem, reason)}
            onPickExportStyle={(spec, label) => {
              const file = curation.pickExportSpec(labItem, spec);
              if (file) setActionMsg(`已选导出效果「${label}」· ${file}（可关闭窗口后在底部栏批量导出）`);
            }}
          />
        ) : null}
      </main>
    </div>
  );
}
