import Link from "next/link";
import { LANDING_OBSERVABILITY, LANDING_RELIABILITY } from "@/lib/productIa";
import { LandingBudgetChart } from "./LandingBudgetChart";
import { LandingFooter } from "./LandingFooter";
import { LandingHero } from "./LandingHero";
import { LandingNav } from "./LandingNav";
import { LandingPhotoStrip } from "./LandingPhotoStrip";
import { LandingSection } from "./LandingSection";

/** One claim, three proofs: spends the budget well → keeps running → shows its work. */
export function LandingPage() {
  return (
    <div className="landing-shell studio-grain relative min-h-screen bg-[var(--luma-bg)] text-[var(--luma-text)]">
      <LandingNav />
      <main>
        <LandingHero />

        <LandingSection
          id="budget"
          title="花得对"
          lead="一晚上千张照片，最后只交付大约 3.5%，不可能每张都让大模型看。系统从过去真正交付过的照片里学习口味，再决定哪些值得送去分析。"
        >
          <LandingBudgetChart />
        </LandingSection>

        <LandingPhotoStrip />

        <LandingSection
          id="reliability"
          title="跑得稳"
          lead="处理一场演出要几分钟到几小时，中途进程会崩，模型会变慢。系统要能自己撑过去。"
        >
          <dl className="divide-y divide-white/[0.08]">
            {LANDING_RELIABILITY.map((item) => (
              <div key={item.title} className="grid gap-2 py-6 first:pt-0 last:pb-0 sm:grid-cols-[9rem_1fr] sm:gap-8">
                <dt className="text-lg text-white/90">{item.title}</dt>
                <dd className="text-base leading-relaxed text-white/60">{item.body}</dd>
              </div>
            ))}
          </dl>
        </LandingSection>

        <LandingSection id="observability" title="看得清" lead="出了问题能查到是哪一步，改了策略能说清有没有变好。">
          <div className="grid gap-10 sm:grid-cols-2">
            {LANDING_OBSERVABILITY.map((item) => (
              <div key={item.title}>
                <h3 className="text-lg text-white/90">{item.title}</h3>
                <p className="mt-2 text-base leading-relaxed text-white/60">{item.body}</p>
                <Link
                  href={item.href}
                  className="mt-5 inline-block border-b border-white/30 pb-0.5 text-sm text-white/85 transition-colors hover:border-white hover:text-white"
                >
                  {item.link}
                </Link>
              </div>
            ))}
          </div>
        </LandingSection>
      </main>
      <LandingFooter />
    </div>
  );
}
