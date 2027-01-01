import { LANDING_FACTS, LANDING_HERO } from "@/lib/productIa";

export function LandingHero() {
  const { titleLines, subtitle, backgroundSrc, cta } = LANDING_HERO;

  return (
    <section className="relative flex min-h-[100svh] flex-col justify-end overflow-hidden" aria-label="首页首屏">
      {/* eslint-disable-next-line @next/next/no-img-element */}
      <img
        src={backgroundSrc}
        alt=""
        fetchPriority="high"
        decoding="async"
        className="pointer-events-none absolute inset-0 h-full w-full object-cover"
      />
      <div className="pointer-events-none absolute inset-0 bg-gradient-to-b from-[#0a0a0a]/85 via-[#0a0a0a]/50 to-[#0a0a0a]" />

      <div className="relative mx-auto w-full max-w-[80rem] px-5 pb-14 pt-28 sm:px-8 sm:pb-20">
        <h1 className="text-[clamp(1.5rem,8vw,4.5rem)] font-light leading-[1.15] tracking-[-0.02em] text-white/95">
          {titleLines.map((line) => (
            <span key={line} className="block">
              {line}
            </span>
          ))}
        </h1>
        <p className="mt-5 max-w-2xl text-base leading-relaxed text-white/70 sm:text-lg">{subtitle}</p>
        <a
          href={cta.href}
          className="mt-8 inline-flex rounded-[2px] bg-[rgba(247,244,240,0.94)] px-7 py-3 text-sm text-[#0a0908] transition-opacity hover:opacity-90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-white/50"
        >
          {cta.label}
        </a>

        <dl className="mt-14 flex flex-wrap gap-x-12 gap-y-5 border-t border-white/15 pt-6">
          {LANDING_FACTS.map((fact) => (
            <div key={fact.label} className="flex flex-row-reverse items-baseline gap-2">
              <dt className="text-sm text-white/60">{fact.label}</dt>
              <dd className="text-2xl font-light tabular-nums text-white/90">{fact.value}</dd>
            </div>
          ))}
        </dl>
      </div>
    </section>
  );
}
