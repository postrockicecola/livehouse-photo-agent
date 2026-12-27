"use client";

import { GALLERY_RECIPE_CHIPS } from "@/lib/productIa";

export function RecipeChipRow({
  onPick,
  disabled,
}: {
  onPick: (prompt: string) => void;
  disabled?: boolean;
}) {
  return (
    <div className="flex flex-wrap gap-1.5">
      {GALLERY_RECIPE_CHIPS.map((chip) => (
        <button
          key={chip.id}
          type="button"
          disabled={disabled}
          title={chip.prompt}
          onClick={() => onPick(chip.prompt)}
          className="rounded-[4px] border border-white/[0.08] bg-white/[0.03] px-2 py-1 text-[11px] text-white/55 transition-colors hover:border-emerald-400/30 hover:bg-emerald-400/[0.08] hover:text-white/80 disabled:opacity-35"
        >
          {chip.label}
        </button>
      ))}
    </div>
  );
}

const FOCUS_ACTION_TONES = {
  sky: "border-sky-400/25 bg-sky-400/[0.08] text-sky-100/80 hover:bg-sky-400/[0.14]",
  amber: "border-amber-400/25 bg-amber-400/[0.08] text-amber-100/80 hover:bg-amber-400/[0.14]",
  plain: "border-white/[0.08] bg-white/[0.03] text-white/55 hover:bg-white/[0.07] hover:text-white/75",
} as const;

export function FocusActionBar({
  focusFile,
  onPick,
  disabled,
}: {
  focusFile: string;
  onPick: (prompt: string) => void;
  disabled?: boolean;
}) {
  const short = focusFile.length > 28 ? `${focusFile.slice(0, 12)}…${focusFile.slice(-10)}` : focusFile;
  const actions = [
    { label: "解释这张", prompt: `解释一下这张照片（${focusFile}）`, tone: "sky" },
    { label: "推荐胶片", prompt: "最适合这张的胶片感", tone: "amber" },
    { label: "技术 vs 构图", prompt: "找出技术高但构图一般的照片", tone: "plain" },
  ] as const;
  return (
    <div className="rounded-[6px] border border-sky-400/20 bg-sky-400/[0.05] px-2.5 py-2">
      <p className="font-mono text-[9px] uppercase tracking-[0.14em] text-sky-200/45">
        焦点图 · {short}
      </p>
      <div className="mt-1.5 flex flex-wrap gap-1.5">
        {actions.map(({ label, prompt, tone }) => (
          <button
            key={label}
            type="button"
            disabled={disabled}
            onClick={() => onPick(prompt)}
            className={`rounded-[4px] border px-2 py-1 text-[11px] transition-colors disabled:opacity-35 ${FOCUS_ACTION_TONES[tone]}`}
          >
            {label}
          </button>
        ))}
      </div>
    </div>
  );
}

export function PromptChipList({
  prompts,
  onPick,
  eyebrow,
}: {
  prompts: readonly string[];
  onPick: (prompt: string) => void;
  eyebrow: string;
}) {
  return (
    <div className="space-y-1.5">
      <p className="font-mono text-[9px] uppercase tracking-[0.16em] text-white/30">{eyebrow}</p>
      <div className="flex flex-col gap-1.5">
        {prompts.map((s) => (
          <button
            key={s}
            type="button"
            onClick={() => onPick(s)}
            className="rounded-[4px] border border-white/[0.06] bg-white/[0.02] px-2.5 py-1.5 text-left text-[12px] text-white/55 transition-colors hover:border-amber-400/25 hover:bg-amber-400/[0.06] hover:text-white/80"
          >
            {s}
          </button>
        ))}
      </div>
    </div>
  );
}
