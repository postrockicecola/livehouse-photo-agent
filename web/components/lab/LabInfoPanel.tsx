"use client";

import { useState } from "react";
import type { GalleryItem } from "@/components/types";
import {
  CURATION_LIKE_REASON_LABELS,
  CURATION_LIKE_REASONS,
  type CurationLikeReason,
} from "@/lib/galleryCuration";
import { galleryScoreLabel } from "@/lib/galleryScoreLabel";

function formatAiReason(item: GalleryItem): string | null {
  const rb = item.reason_bilingual;
  if (rb && typeof rb === "object") {
    const zh = rb.zh?.trim();
    const en = rb.en?.trim();
    return zh || en || null;
  }
  return item.reason?.trim() || null;
}

function scoreText(v: number | undefined): string {
  if (v == null || !Number.isFinite(v)) return "—";
  return v.toFixed(1);
}

function aiOneLiner(item: GalleryItem): string | null {
  const raw = formatAiReason(item);
  if (!raw) return null;
  const one = raw.replace(/\s+/g, " ").trim();
  if (one.length <= 120) return one;
  return `${one.slice(0, 119)}…`;
}

function MetaRow({
  label,
  value,
  className,
  title,
}: {
  label: string;
  value?: string | null;
  className?: string;
  title?: string;
}) {
  return (
    <div className="flex justify-between gap-2">
      <dt className="text-white/22">{label}</dt>
      <dd className={className} title={title}>
        {value || "—"}
      </dd>
    </div>
  );
}

type LabInfoPanelProps = {
  item: GalleryItem;
  sessionFilmVariant?: string | null;
  selectionKey: string;
  isSelected: boolean;
  likeReasons: CurationLikeReason[];
  onToggleSelection?: (checked: boolean) => void;
  onToggleLikeReason?: (reason: CurationLikeReason) => void;
};

export function LabInfoPanel({
  item,
  sessionFilmVariant,
  selectionKey,
  isSelected,
  likeReasons,
  onToggleSelection,
  onToggleLikeReason,
}: LabInfoPanelProps) {
  const [metaOpen, setMetaOpen] = useState(false);
  const aiLine = aiOneLiner(item);
  const dims = item.width && item.height ? `${item.width} × ${item.height}` : null;
  const rot = Number(item.rotate_degrees ?? 0);
  const activeReasons = new Set(likeReasons);

  return (
    <aside
      className="flex h-full min-h-0 flex-col border-r border-white/[0.05] bg-[#080808]"
      aria-label="照片信息"
    >
      <div className="flex min-h-0 flex-1 flex-col overflow-y-auto px-2.5 py-3 sm:px-3 [scrollbar-width:thin] [scrollbar-color:rgba(255,255,255,0.1)_transparent]">
        <p
          className="break-all font-mono text-[10px] font-light leading-snug text-white/50"
          title={item.file ?? undefined}
        >
          {item.file ?? "—"}
        </p>

        <div className="mt-3">
          <p className="text-[22px] font-extralight tabular-nums leading-none tracking-tight text-white/88">
            {galleryScoreLabel(item)}
          </p>
          <p className="mt-1 text-[9px] font-light tabular-nums tracking-wide text-white/32">
            E {scoreText(item.energy)} · T {scoreText(item.technical)} · C {scoreText(item.composition)}
          </p>
        </div>

        {item.tags && item.tags.length > 0 ? (
          <ul className="mt-3 flex flex-wrap gap-1">
            {item.tags.map((t) => (
              <li key={t} className="text-[9px] font-light text-white/35">
                #{t}
              </li>
            ))}
          </ul>
        ) : null}

        <p className="mt-3 text-[10px] font-light leading-relaxed text-white/42 line-clamp-4">
          {aiLine ?? <span className="text-white/20">暂无 AI 点评</span>}
        </p>

        {selectionKey && onToggleSelection ? (
          <div className="mt-4 space-y-2">
            <button
              type="button"
              aria-pressed={isSelected}
              onClick={() => onToggleSelection(!isSelected)}
              className={[
                "w-full rounded-[2px] py-2 font-mono text-[10px] font-normal uppercase tracking-[0.14em] transition-colors",
                isSelected
                  ? "bg-[rgba(255,244,230,0.12)] text-[rgba(255,244,230,0.92)] shadow-[inset_0_0_0_1px_rgba(255,244,230,0.28)]"
                  : "bg-white/[0.05] text-white/55 hover:bg-white/[0.08] hover:text-white/75",
              ].join(" ")}
            >
              {isSelected ? "Picked" : "Pick"}
            </button>
            {isSelected && onToggleLikeReason ? (
              <div className="flex flex-wrap gap-1" role="group" aria-label="喜欢的原因">
                {CURATION_LIKE_REASONS.map((id) => {
                  const on = activeReasons.has(id);
                  return (
                    <button
                      key={id}
                      type="button"
                      aria-pressed={on}
                      onClick={() => onToggleLikeReason(id)}
                      className={[
                        "rounded-[3px] px-1.5 py-0.5 text-[8px] transition-colors",
                        on ? "bg-white/10 text-white/65" : "text-white/28 hover:text-white/45",
                      ].join(" ")}
                    >
                      {CURATION_LIKE_REASON_LABELS[id]}
                    </button>
                  );
                })}
              </div>
            ) : null}
          </div>
        ) : null}

        <div className="mt-4 border-t border-white/[0.05] pt-2">
          <button
            type="button"
            aria-expanded={metaOpen}
            onClick={() => setMetaOpen((o) => !o)}
            className="flex w-full items-center gap-1.5 text-left text-[9px] font-light tracking-wide text-white/30 transition-colors hover:text-white/45"
          >
            <span className="inline-block w-3 text-center text-[10px] text-white/40" aria-hidden>
              {metaOpen ? "⌃" : "⌄"}
            </span>
            Metadata
          </button>
          {metaOpen ? (
            <dl className="mt-2 space-y-1 text-[9px] font-light text-white/38">
              <MetaRow label="尺寸" value={dims} className="tabular-nums" />
              <MetaRow label="方向" value={item.orientation} />
              <MetaRow label="旋转" value={rot ? `${rot}°` : null} className="tabular-nums" />
              <MetaRow label="分类" value={item.category} />
              {sessionFilmVariant ? (
                <MetaRow label="Vibe" value={sessionFilmVariant} className="truncate text-right" title={sessionFilmVariant} />
              ) : null}
            </dl>
          ) : null}
        </div>
      </div>
    </aside>
  );
}
