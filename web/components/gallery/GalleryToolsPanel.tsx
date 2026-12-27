"use client";

import { SegmentedControl } from "@/components/gallery/SegmentedControl";
import type { GalleryFeed } from "@/components/gallery/useGalleryFeed";
import type { QueueStatus } from "@/components/gallery/useQueueStatus";
import type { SessionVibe } from "@/components/gallery/useSessionVibe";
import type { Taste } from "@/components/gallery/useTasteProfile";

function VibeEditor({
  sessionVibe,
  canPreview,
  onPreview,
}: {
  sessionVibe: SessionVibe;
  canPreview: boolean;
  onPreview: () => void;
}) {
  const { vibe, matched, busy } = sessionVibe;
  return (
    <div className="w-full max-w-xl">
      <p className="text-[10px] font-medium uppercase tracking-[0.18em] text-white/35">Vibe 修图</p>
      <div className="mt-2 flex flex-col gap-2 sm:flex-row sm:items-center">
        <input
          type="text"
          value={sessionVibe.prompt}
          onChange={(e) => sessionVibe.setPrompt(e.target.value)}
          placeholder="例如：浪漫复古、理光街拍、电影感"
          className="min-w-0 flex-1 rounded-[4px] border border-white/[0.08] bg-white/[0.04] px-3 py-2 text-[12px] text-white/80 placeholder:text-white/28 focus:border-white/[0.14] focus:outline-none"
          onKeyDown={(e) => {
            if (e.key === "Enter") void sessionVibe.apply();
          }}
        />
        <button
          type="button"
          disabled={busy}
          onClick={() => void sessionVibe.apply()}
          className="shrink-0 rounded-[4px] border border-white/[0.1] bg-white/[0.06] px-3 py-2 text-[11px] text-white/70 transition-colors hover:bg-white/[0.1] disabled:opacity-40"
        >
          {busy ? "应用中…" : "应用风格"}
        </button>
        {matched ? (
          <button
            type="button"
            disabled={busy || !canPreview}
            onClick={onPreview}
            className="shrink-0 rounded-[4px] border border-emerald-400/25 bg-emerald-400/[0.08] px-3 py-2 text-[11px] text-emerald-100/85 transition-colors hover:bg-emerald-400/[0.14] disabled:opacity-40"
          >
            预览风格
          </button>
        ) : null}
        {vibe ? (
          <button
            type="button"
            disabled={busy}
            onClick={() => void sessionVibe.clear()}
            className="shrink-0 rounded-[4px] border border-white/[0.06] px-3 py-2 text-[11px] text-white/40 hover:text-white/55 disabled:opacity-40"
          >
            清除
          </button>
        ) : null}
      </div>
      {vibe ? (
        <div className="mt-2 space-y-1.5">
          {matched ? (
            <p className="text-[11px] text-white/40">
              当前会话：<span className="text-white/65">{vibe.label_zh}</span>
              <span className="text-white/25"> · {vibe.film_variant}</span>
              {vibe.reason_zh ? (
                <span className="block text-[10px] text-white/28">{vibe.reason_zh}</span>
              ) : null}
            </p>
          ) : (
            <p className="rounded-[4px] border border-amber-500/25 bg-amber-500/10 px-2.5 py-2 text-[11px] leading-relaxed text-amber-100/85">
              未能匹配胶片风格，批量导出不会自动套用会话 Vibe。请修改描述后重新「应用风格」，或在 Lab
              里手动选胶片。
              {vibe.reason_zh ? (
                <span className="mt-1 block text-[10px] text-amber-100/60">{vibe.reason_zh}</span>
              ) : null}
            </p>
          )}
        </div>
      ) : (
        <p className="mt-2 text-[10px] text-white/25">
          输入描述后应用；Lab 打开时会默认选中对应胶片预览。
        </p>
      )}
    </div>
  );
}

function StatusPill({ label, value, className = "text-white/75" }: { label: string; value: string | number; className?: string }) {
  return (
    <span className="inline-flex items-center gap-1.5 rounded-full border border-white/[0.06] bg-white/[0.03] px-3 py-1.5 text-[11px] font-normal tabular-nums text-white/55">
      {label}: <span className={className}>{value}</span>
    </span>
  );
}

/** Less-used controls behind 「更多工具」. */
export function GalleryToolsPanel({
  feed,
  taste,
  sessionVibe,
  queue,
  onPreviewVibe,
}: {
  feed: GalleryFeed;
  taste: Taste;
  sessionVibe: SessionVibe;
  queue: QueueStatus;
  onPreviewVibe: () => void;
}) {
  return (
    <div className="mt-4 space-y-4 border-t border-white/[0.05] pt-4">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-[10px] text-white/30">连拍</span>
        <SegmentedControl
          label="连拍折叠"
          value={feed.burstDedupe}
          onChange={feed.setBurstDedupe}
          segments={[
            { value: true, label: "精简（每簇 1 张）" },
            { value: false, label: "显示全部" },
          ]}
        />
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          onClick={() => void taste.relearn()}
          className="rounded-[3px] border border-white/[0.06] px-2 py-1 text-[10px] text-white/40 hover:text-white/60"
        >
          重新学习口味
        </button>
        {taste.hints.length > 0 ? (
          <span className="text-[10px] text-white/28">{taste.hints.join(" · ")}</span>
        ) : taste.message ? (
          <span className="text-[10px] text-white/22">{taste.message}</span>
        ) : null}
      </div>

      <VibeEditor sessionVibe={sessionVibe} canPreview={feed.items.length > 0} onPreview={onPreviewVibe} />

      <div className="flex flex-wrap items-center gap-2">
        <StatusPill label="Workers" value={queue.workers} />
        <StatusPill label="Queue" value={queue.queue} />
        <StatusPill
          label="Redis"
          value={queue.redisOk ? "OK" : "err"}
          className={queue.redisOk ? "text-emerald-300/90" : "text-rose-300/90"}
        />
      </div>
    </div>
  );
}
