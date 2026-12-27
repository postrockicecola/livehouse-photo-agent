"use client";

import { useState } from "react";
import type { AgentGuardrailEvent, AgentToolCall } from "@/components/agent/agentChat";
import type { ShowcasePreviewItem } from "@/components/agent/ShowcasePreviewModal";
import {
  callFiles,
  isSearchCall,
  isSearchPreviewCall,
  isVibePreviewCall,
  openSearchPreview,
  openSessionVibePreview,
  openVibePreview,
  showcaseItems,
  showcasePreview,
  vibePreviewMetadata,
  type OpenShowcaseFn,
} from "@/components/agent/toolCalls";
import { emitGalleryAction } from "@/lib/galleryActions";

const CTA_CLASS = "rounded-[5px] border px-2.5 py-1.5 text-[12px] font-medium transition-colors";
const SEARCH_CTA_CLASS = `${CTA_CLASS} border-emerald-400/35 bg-emerald-400/15 text-emerald-100/95 hover:bg-emerald-400/25`;
const VIBE_CTA_CLASS = `${CTA_CLASS} border-amber-400/35 bg-amber-400/15 text-amber-100/95 hover:bg-amber-400/25 disabled:opacity-50`;

function useSessionVibePreview(apiBase: string) {
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const open = (fallbackPrompt?: string) => {
    setBusy(true);
    setErr(null);
    void openSessionVibePreview(apiBase, fallbackPrompt)
      .then(setErr)
      .finally(() => setBusy(false));
  };
  return { busy, err, open };
}

/** Shown when the reply promises a style preview but no tool call carries one. */
export function VibePreviewFallbackButton({ apiBase, fallbackPrompt }: { apiBase: string; fallbackPrompt?: string }) {
  const { busy, err, open } = useSessionVibePreview(apiBase);
  return (
    <div className="mt-2 flex flex-col gap-1">
      <div className="flex flex-wrap gap-1.5">
        <button type="button" disabled={busy} onClick={() => open(fallbackPrompt)} className={VIBE_CTA_CLASS}>
          {busy ? "应用并打开…" : "打开风格预览"}
        </button>
      </div>
      {err ? <p className="text-[11px] text-rose-300/80">{err}</p> : null}
    </div>
  );
}

/** Main call-to-action of a reply: open the search hits and / or the graded preview. */
export function AssistantActionBar({
  calls,
  onOpenShowcase,
  apiBase,
}: {
  calls: AgentToolCall[];
  onOpenShowcase: OpenShowcaseFn;
  apiBase: string;
}) {
  const { busy, err, open } = useSessionVibePreview(apiBase);
  const searchCall = calls.find(isSearchPreviewCall);
  const vibeCall = calls.find(isVibePreviewCall);
  if (!searchCall && !vibeCall) return null;

  return (
    <div className="mt-2 flex flex-col gap-1">
      <div className="flex flex-wrap gap-1.5">
        {searchCall ? (
          <button type="button" onClick={() => openSearchPreview(searchCall, onOpenShowcase)} className={SEARCH_CTA_CLASS}>
            打开预览
            <span className="ml-1 tabular-nums text-emerald-100/55">{callFiles(searchCall).length}</span>
          </button>
        ) : null}
        {vibeCall ? (
          <button
            type="button"
            disabled={busy}
            onClick={() => {
              if (!openVibePreview(vibeCall, calls, onOpenShowcase)) open(String(vibeCall.args?.prompt ?? ""));
            }}
            className={VIBE_CTA_CLASS}
          >
            {busy ? "打开中…" : "打开风格预览"}
          </button>
        ) : null}
      </div>
      {err ? <p className="text-[11px] text-rose-300/80">{err}</p> : null}
    </div>
  );
}

/** Honest next-step chips when gallery_search returned zero hits. */
export function SearchMissHints({
  calls,
  onPick,
  disabled,
}: {
  calls: AgentToolCall[];
  onPick: (prompt: string) => void;
  disabled?: boolean;
}) {
  const miss = calls.find((c) => {
    if (!c.ok || c.tool !== "gallery_search") return false;
    // Prefer explicit count=0; also treat empty files on a search ui_action as a miss.
    const files = c.metadata?.files;
    return Number(c.metadata?.count ?? NaN) === 0 || (isSearchCall(c) && Array.isArray(files) && files.length === 0);
  });
  if (!miss) return null;

  const tagStatus = String(miss.metadata?.tag_status || "");
  const styleIntent = String(miss.metadata?.style_intent || "");
  const pipelineOnly = Boolean(miss.metadata?.pipeline_tags_only);
  const sessionSize = Number(miss.metadata?.session_size ?? 0);

  let title = "这轮没有命中";
  let detail = "换个说法，或先用上方配方 chips 试高频选片。";
  let next: { label: string; prompt: string }[] = [
    { label: "交片 10 张", prompt: "选出10张交片" },
    { label: "最炸", prompt: "选出最炸的10张" },
  ];

  if (pipelineOnly || tagStatus === "not_available") {
    title = "语义标签不可用";
    detail =
      sessionSize > 0
        ? `当前场有 ${sessionSize} 张，但多为 Stage2/3 跳过标签。文本搜「吉他手」会空；可先用分数配方，或在 Studio 重跑 Stage3。`
        : "还没有可用的分析结果。";
    next = [
      { label: "交片短名单", prompt: "选出10张交片" },
      { label: "按能量排序", prompt: "选出最炸的10张" },
    ];
  } else if (styleIntent === "slow_shutter") {
    title = "没有真慢门帧";
    detail = "慢门走 RAW ExposureTime，不是 CLIP。可改试交片或气氛短名单。";
  } else if (tagStatus === "available") {
    title = "标签里没命中这句";
    detail = "试试更短的主体词，或走分数配方。";
    next = [{ label: "吉他手", prompt: "找出吉他手" }, ...next];
  }

  return (
    <div className="mt-2 rounded-[5px] border border-white/[0.08] bg-white/[0.02] px-2.5 py-2">
      <p className="text-[11px] font-medium text-white/55">{title}</p>
      <p className="mt-0.5 text-[11px] leading-relaxed text-white/35">{detail}</p>
      <div className="mt-1.5 flex flex-wrap gap-1.5">
        {next.map((n) => (
          <button
            key={n.prompt}
            type="button"
            disabled={disabled}
            onClick={() => onPick(n.prompt)}
            className="rounded-[4px] border border-white/[0.08] bg-white/[0.03] px-2 py-0.5 text-[11px] text-white/50 transition-colors hover:bg-white/[0.07] hover:text-white/75 disabled:opacity-35"
          >
            {n.label}
          </button>
        ))}
      </div>
    </div>
  );
}

function ShowcaseThumbStrip({ items, onOpen }: { items: ShowcasePreviewItem[]; onOpen: () => void }) {
  return (
    <div className="mt-2 grid grid-cols-3 gap-1.5 sm:grid-cols-4">
      {items.map(({ path, score }) => (
        <button
          key={path}
          type="button"
          onClick={onOpen}
          className="group relative block overflow-hidden rounded-[4px] border border-white/[0.08] bg-black/40 text-left"
        >
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img src={path} alt="" className="aspect-[4/3] h-full w-full object-cover transition-opacity group-hover:opacity-90" />
          {score != null ? (
            <span className="absolute bottom-1 right-1 rounded-[2px] bg-black/65 px-1 py-0.5 font-mono text-[9px] tabular-nums text-white/80">
              {Number(score).toFixed(1)}
            </span>
          ) : null}
        </button>
      ))}
    </div>
  );
}

export function ToolChip({ call, onOpenShowcase }: { call: AgentToolCall; onOpenShowcase: OpenShowcaseFn }) {
  const args = JSON.stringify(call.args ?? {});
  const files = callFiles(call);
  const thumbs = showcaseItems(call);

  const openVibe = () => {
    // Without a film variant the Gallery page looks the session vibe up itself.
    if (!openVibePreview(call, [call], onOpenShowcase)) {
      emitGalleryAction("reload_vibe", call.tool, vibePreviewMetadata(call));
    }
  };

  return (
    <span className="flex w-full min-w-[12rem] flex-col gap-1.5">
      <span className="inline-flex flex-wrap items-center gap-1">
        <span
          title={args === "{}" ? undefined : `args: ${args}`}
          className="inline-flex items-center gap-1 rounded-[3px] border border-white/[0.08] bg-white/[0.04] px-1.5 py-0.5 text-[11px] text-white/55"
        >
          <span
            className={`h-1.5 w-1.5 rounded-full ${call.ok ? "bg-emerald-400/90" : "bg-rose-400/90"}`}
            aria-hidden
          />
          <span className="font-mono">{call.tool}</span>
          {files.length > 0 ? (
            <span className="tabular-nums text-white/35">{files.length}</span>
          ) : null}
        </span>
        {isSearchPreviewCall(call) ? (
          <button
            type="button"
            onClick={() => openSearchPreview(call, onOpenShowcase)}
            className="rounded-[3px] border border-emerald-400/25 bg-emerald-400/[0.08] px-1.5 py-0.5 text-[11px] text-emerald-200/85 transition-colors hover:bg-emerald-400/[0.14]"
          >
            打开预览
          </button>
        ) : null}
        {isVibePreviewCall(call) ? (
          <button
            type="button"
            onClick={openVibe}
            className="rounded-[3px] border border-amber-400/25 bg-amber-400/[0.08] px-1.5 py-0.5 text-[11px] text-amber-200/85 transition-colors hover:bg-amber-400/[0.14]"
          >
            打开风格预览
          </button>
        ) : null}
      </span>
      {thumbs.length ? <ShowcaseThumbStrip items={thumbs} onOpen={() => onOpenShowcase(showcasePreview(call))} /> : null}
    </span>
  );
}

export function GuardrailChip({ ev }: { ev: AgentGuardrailEvent }) {
  return (
    <span
      title={ev.matches?.length ? ev.matches.join(", ") : ev.kind}
      className="inline-flex items-center gap-1 rounded-[3px] border border-amber-500/25 bg-amber-500/10 px-1.5 py-0.5 text-[11px] text-amber-100/80"
    >
      <span aria-hidden className="font-mono text-[10px] text-amber-300/80">
        !
      </span>
      <span className="font-mono">{ev.kind}</span>
    </span>
  );
}
