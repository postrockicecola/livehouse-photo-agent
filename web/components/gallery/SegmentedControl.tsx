"use client";

const TONES = {
  plain: {
    frame: "border-white/[0.08]",
    active: "bg-white/[0.12] text-white/85",
    idle: "text-white/45 hover:text-white/65",
  },
  emerald: {
    frame: "border-emerald-400/20",
    active: "bg-emerald-400/20 text-emerald-100",
    idle: "text-emerald-200/65 hover:bg-emerald-400/10 hover:text-emerald-100",
  },
} as const;

type Tone = keyof typeof TONES;

type Segment<T> = {
  value: T;
  label: React.ReactNode;
  title?: string;
  disabled?: boolean;
  tone?: Tone;
};

export function SegmentedControl<T extends string | boolean>({
  label,
  segments,
  value,
  onChange,
  tone = "plain",
}: {
  label: string;
  segments: Segment<T>[];
  value: T;
  onChange: (value: T) => void;
  tone?: Tone;
}) {
  return (
    <div className={`inline-flex rounded-[4px] border p-0.5 ${TONES[tone].frame}`} role="group" aria-label={label}>
      {segments.map((s) => (
        <button
          key={String(s.value)}
          type="button"
          aria-pressed={s.value === value}
          disabled={s.disabled}
          title={s.title}
          onClick={() => onChange(s.value)}
          className={[
            "rounded-[3px] px-2.5 py-1 text-[10px] transition-colors disabled:opacity-35",
            TONES[s.tone ?? "plain"][s.value === value ? "active" : "idle"],
          ].join(" ")}
        >
          {s.label}
        </button>
      ))}
    </div>
  );
}
