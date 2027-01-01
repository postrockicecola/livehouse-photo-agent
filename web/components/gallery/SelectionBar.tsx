"use client";

import type { Curation } from "@/components/gallery/useCuration";
import type { GalleryTask } from "@/components/gallery/useGalleryTasks";
import type { SessionVibe } from "@/components/gallery/useSessionVibe";
import { isShowcaseClient } from "@/lib/showcase";

const SHOWCASE = isShowcaseClient();

const ACTION_CLASS =
  "rounded-[2px] border px-2 py-1 text-[11px] transition-colors duration-150 ease-out disabled:opacity-35";
const PLAIN_ACTION_CLASS = `${ACTION_CLASS} border-white/[0.05] bg-transparent text-white/55 hover:bg-white/[0.03] hover:text-white/75`;

/** Bottom rail with everything that acts on the liked photos. */
export function SelectionBar({
  count,
  saveState,
  sessionVibe,
  busy,
  message,
  onPreview,
  onExport,
  onAnalyze,
  onClear,
}: {
  count: number;
  saveState: Curation["saveState"];
  sessionVibe: SessionVibe;
  busy: GalleryTask | null;
  message: string;
  onPreview: () => void;
  onExport: () => void;
  onAnalyze: (mode: "livehouse" | "lifestyle") => void;
  onClear: () => void;
}) {
  const locked = busy !== null || SHOWCASE;
  return (
    <div className="fixed bottom-3 left-1/2 z-40 w-max max-w-[calc(100vw-48px)] -translate-x-1/2 rounded-[2px] border border-white/[0.04] bg-black/40 px-2.5 py-2 backdrop-blur-[4px]">
      <div className="flex flex-wrap items-center gap-1.5">
        <div role="status" className="mr-0.5 text-[11px] text-white/40">
          已选中 <span className="tabular-nums text-white/65">{count}</span> 张
          {saveState === "saved" ? (
            <span className="ml-1.5 text-white/22">· 已自动保存</span>
          ) : saveState === "saving" ? (
            <span className="ml-1.5 text-white/18">· 保存中</span>
          ) : null}
        </div>
        {sessionVibe.matched ? (
          <label className="flex cursor-pointer items-center gap-1.5 rounded-[2px] border border-white/[0.05] px-2 py-1 text-[10px] text-white/45">
            <input
              type="checkbox"
              checked={sessionVibe.useForExport}
              onChange={(e) => sessionVibe.setUseForExport(e.target.checked)}
              className="accent-emerald-500/80"
            />
            会话 Vibe
          </label>
        ) : null}
        <button type="button" onClick={onPreview} disabled={busy !== null} className={PLAIN_ACTION_CLASS}>
          预览选中
        </button>
        <button
          type="button"
          onClick={onExport}
          disabled={locked}
          title={SHOWCASE ? "Showcase 只读：导出不可用" : undefined}
          className={PLAIN_ACTION_CLASS}
        >
          {busy === "export" ? "导出中…" : "批量导出"}
        </button>
        <button
          type="button"
          onClick={() => onAnalyze("livehouse")}
          disabled={locked}
          title={SHOWCASE ? "Showcase 只读：AI 强化不可用" : undefined}
          className={PLAIN_ACTION_CLASS}
        >
          {busy === "enhance" ? "提交中…" : "AI 强化"}
        </button>
        <button
          type="button"
          onClick={() => onAnalyze("lifestyle")}
          disabled={locked}
          title={SHOWCASE ? "Showcase 只读：生活人物评分不可用" : "每张图片使用生活人物摄影 rubric 进行 VLM 评分"}
          className={`${ACTION_CLASS} border-emerald-300/15 bg-emerald-300/[0.04] text-emerald-100/65 hover:bg-emerald-300/[0.08] hover:text-emerald-50`}
        >
          {busy === "lifestyle" ? "提交中…" : "生活人物全量评分"}
        </button>
        <button
          type="button"
          onClick={onClear}
          className={`${ACTION_CLASS} border-white/[0.04] text-white/38 hover:border-white/[0.07] hover:text-white/52`}
        >
          清空
        </button>
        {message ? <div className="ml-auto max-w-full text-[10px] text-white/32">{message}</div> : null}
      </div>
    </div>
  );
}
