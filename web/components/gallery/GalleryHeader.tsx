"use client";

import { useState, type ReactNode } from "react";
import { SegmentedControl } from "@/components/gallery/SegmentedControl";
import type { AssistantResults } from "@/components/gallery/useAssistantResults";
import type { GalleryFeed } from "@/components/gallery/useGalleryFeed";
import { GALLERY_MASONRY_MAX_CLASS } from "@/lib/galleryLayout";
import { isShowcaseClient } from "@/lib/showcase";

const SHOWCASE = isShowcaseClient();

function photoCountLabel({ loading, items, count, totalRaw, burstDedupe, sort }: GalleryFeed): string {
  if (loading && items.length === 0) return "…";
  const shown = count > 0 ? count : items.length;
  const folded = (burstDedupe || sort === "diverse") && totalRaw != null && shown > 0 && totalRaw > shown;
  return `${shown} photos${folded ? ` · 原 ${totalRaw}` : ""}`;
}

function dataSourceLabel(loadSource: GalleryFeed["loadSource"]): string {
  if (SHOWCASE) return "Showcase fixture（agent-demo）";
  return loadSource === "results_api" ? "API（分页）" : "analysis_results.json（客户端回退）";
}

/** Title, sort order and assistant filter; ``tools`` is the panel behind 「更多工具」. */
export function GalleryHeader({
  feed,
  tasteReady,
  assistant,
  tools,
}: {
  feed: GalleryFeed;
  tasteReady: boolean;
  assistant: AssistantResults;
  tools: ReactNode;
}) {
  const [toolsOpen, setToolsOpen] = useState(false);
  const { basePath, analysisRunning } = feed;
  return (
    <header className="shrink-0 border-b border-white/[0.04] px-[clamp(14px,3.5vw,44px)] pb-4 pt-5">
      <div className={`mx-auto flex w-full ${GALLERY_MASONRY_MAX_CLASS} flex-col gap-4 lg:flex-row lg:items-start lg:justify-between`}>
        <div className="min-w-0">
          <p className="text-[10px] font-medium uppercase tracking-[0.22em] text-white/40">Gallery</p>
          <h1 className="mt-1.5 text-[clamp(1.35rem,4vw,2rem)] font-light leading-tight tracking-tight text-white">
            Luma Lab{" "}
            <span className="text-white/30" aria-hidden>
              ·
            </span>{" "}
            <span className="tabular-nums text-white/45">{photoCountLabel(feed)}</span>
          </h1>
          {basePath ? (
            <p className="mt-2 truncate font-mono text-[11px] leading-snug text-white/28" title={basePath}>
              {basePath}
            </p>
          ) : null}
          {!feed.loading && feed.loadSource !== "none" ? (
            <p className="mt-1.5 text-[10px] text-white/25">数据源: {dataSourceLabel(feed.loadSource)}</p>
          ) : null}
          <div className="mt-3 flex flex-wrap items-center gap-2">
            <span className="text-[10px] text-white/30">{analysisRunning ? "处理中 · 评分实时更新" : "排序"}</span>
            <SegmentedControl
              label="相册排序"
              value={feed.sort}
              onChange={feed.setSort}
              segments={[
                { value: "overall", label: "AI 综合分", disabled: analysisRunning },
                {
                  value: "diverse",
                  label: "多样性",
                  disabled: analysisRunning,
                  title: "按画面相似度聚类，每组只展示一张代表帧，可展开同款",
                },
                {
                  value: "personalized",
                  label: "我的口味",
                  disabled: analysisRunning || !tasteReady,
                  title: tasteReady ? undefined : "运行 python -m taste.rank 从历史交付学习，或勾选≥5张并保存",
                },
              ]}
            />
            {assistant.results.length > 0 ? (
              <SegmentedControl
                label="Agent 结果筛选"
                tone="emerald"
                value={assistant.showOnlyResults}
                onChange={assistant.setShowOnlyResults}
                segments={[
                  { value: false, label: "全部" },
                  {
                    value: true,
                    tone: "emerald",
                    label: (
                      <>
                        Agent 选择
                        <span className="ml-1 tabular-nums opacity-65">{assistant.results.length}</span>
                      </>
                    ),
                  },
                ]}
              />
            ) : null}
            <button
              type="button"
              aria-expanded={toolsOpen}
              onClick={() => setToolsOpen((v) => !v)}
              className="rounded-[3px] border border-white/[0.08] px-2.5 py-1 text-[10px] text-white/45 transition-colors hover:text-white/70 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-white/35"
            >
              {toolsOpen ? "收起工具" : "更多工具"}
            </button>
          </div>
          {toolsOpen ? tools : null}
        </div>
      </div>
    </header>
  );
}
