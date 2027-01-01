import { LANDING_BUDGET_RESULT } from "@/lib/productIa";

const TASTE = "bg-[rgb(var(--luma-accent-rgb))]";
const HEURISTIC = "bg-white/45";

function Bar({ label, value, tone }: { label: string; value: number; tone: string }) {
  return (
    <div>
      <div className="flex items-baseline justify-between gap-4">
        <span className="text-sm text-white/70">{label}</span>
        <span className="text-3xl font-light tabular-nums text-white/95">{value}%</span>
      </div>
      <div className="mt-2 h-2 bg-white/[0.07]">
        <div className={`h-full ${tone}`} style={{ width: `${value}%` }} />
      </div>
    </div>
  );
}

/** Overall result as two bars, then the same comparison for each holdout show. */
export function LandingBudgetChart() {
  const { heuristic, taste, shows } = LANDING_BUDGET_RESULT;

  return (
    <div>
      <p className="text-sm text-white/60">最后交付的画面里，有多少送给了大模型（连拍里送了任意一张就算）</p>
      <div className="mt-5 space-y-6">
        <Bar label="按规则筛选" value={heuristic} tone={HEURISTIC} />
        <Bar label="按交付记录训练的模型" value={taste} tone={TASTE} />
      </div>

      <p className="mt-12 text-sm text-white/60">每场演出（灰点是规则，黄点是模型）</p>
      <ul className="mt-3">
        {shows.map((s, i) => (
          <li
            key={`${s.show}-${i}`}
            className="grid grid-cols-[3.25rem_1fr] items-center gap-3 py-[5px]"
            title={`${s.show}：规则 ${s.heuristic}%，模型 ${s.taste}%`}
          >
            <span className="text-xs tabular-nums text-white/50">{s.show.slice(5)}</span>
            <span className="relative mx-1 h-2.5">
              <span className="absolute inset-x-0 top-1/2 h-px bg-white/[0.07]" />
              <span
                className="absolute top-1/2 h-px bg-white/40"
                style={{
                  left: `${Math.min(s.heuristic, s.taste)}%`,
                  width: `${Math.abs(s.taste - s.heuristic)}%`,
                }}
              />
              <span
                className="absolute top-1/2 h-2 w-2 -translate-x-1/2 -translate-y-1/2 rounded-full bg-[#8a8886]"
                style={{ left: `${s.heuristic}%` }}
              />
              <span
                className={`absolute top-1/2 h-2.5 w-2.5 -translate-x-1/2 -translate-y-1/2 rounded-full ${TASTE}`}
                style={{ left: `${s.taste}%` }}
              />
              <span className="sr-only">{`规则 ${s.heuristic}%，模型 ${s.taste}%`}</span>
            </span>
          </li>
        ))}
      </ul>
      <div className="ml-[4.25rem] mt-1 flex justify-between text-xs tabular-nums text-white/45" aria-hidden>
        <span>0%</span>
        <span>50%</span>
        <span>100%</span>
      </div>

      <p className="mt-8 text-sm leading-relaxed text-white/55">
        两种方法送给大模型的照片数量一样，都是 5,394 张。14 场里 11 场有提高，平均提高 4.8 个百分点（95% 区间 1.6 到 8.0）。
        数据只来自一位摄影师，是用以前的演出回放算出来的，还没在新演出上验证。如果要求送去的正好是最后交付的那一张，两种方法差别不明显。
      </p>
    </div>
  );
}
