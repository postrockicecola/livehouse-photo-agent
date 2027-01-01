import Link from "next/link";
import { LANDING_OBSERVABILITY, LANDING_RELIABILITY } from "@/lib/productIa";
import { LandingBudgetChart } from "./LandingBudgetChart";
import { LandingFooter } from "./LandingFooter";
import { LandingHero } from "./LandingHero";
import { LandingNav } from "./LandingNav";
import { LandingPhotoStrip } from "./LandingPhotoStrip";
import { LandingSection } from "./LandingSection";

/** What it is, whether the photo selection works, how jobs run, where to check. */
export function LandingPage() {
  return (
    <div className="landing-shell studio-grain relative min-h-screen bg-[var(--luma-bg)] text-[var(--luma-text)]">
      <LandingNav />
      <main>
        <LandingHero />

        <LandingSection
          id="budget"
          title="先挑哪些给大模型看"
          lead="一场演出最后交付的照片大约占 3.5%。每张都让大模型看太慢，所以先筛一遍。我用自己以前交付过的照片训练了一个小模型来做这件事，下面是它和原来按规则筛选的对比。"
        >
          <LandingBudgetChart />
        </LandingSection>

        <LandingPhotoStrip />

        <LandingSection
          id="reliability"
          title="任务怎么跑"
          lead="处理一场演出要几分钟到几小时，中间可能会崩溃或者超时，所以做了这几件事。"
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

        <LandingSection id="observability" title="记录和评测" lead="用来查问题，也用来判断改动有没有用。">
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
