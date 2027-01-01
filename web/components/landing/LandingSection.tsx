import type { ReactNode } from "react";

type Props = { id: string; title: string; lead: string; children: ReactNode };

/** One chapter of the landing page: heading on the left, evidence on the right. */
export function LandingSection({ id, title, lead, children }: Props) {
  return (
    <section id={id} className="scroll-mt-16 border-t border-white/[0.08] py-20 sm:py-28" aria-labelledby={`${id}-title`}>
      <div className="mx-auto grid w-full max-w-[80rem] gap-10 px-5 sm:px-8 lg:grid-cols-[minmax(0,2fr)_minmax(0,3fr)] lg:gap-20">
        <header>
          <h2 id={`${id}-title`} className="text-3xl font-light tracking-tight text-white/90 sm:text-4xl">
            {title}
          </h2>
          <p className="mt-4 max-w-md text-base leading-relaxed text-white/60">{lead}</p>
        </header>
        <div>{children}</div>
      </div>
    </section>
  );
}
