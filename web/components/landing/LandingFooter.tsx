import Link from "next/link";
import { LANDING_FOOTER_LINKS } from "@/lib/productIa";

export function LandingFooter() {
  return (
    <footer className="border-t border-white/[0.08] py-10">
      <div className="mx-auto flex w-full max-w-[80rem] flex-wrap items-center justify-between gap-x-10 gap-y-5 px-5 sm:px-8">
        <p className="text-sm text-white/50">Luma，个人项目，在一台 Mac 上运行。</p>
        <nav className="flex flex-wrap gap-x-7 gap-y-3" aria-label="页脚">
          {LANDING_FOOTER_LINKS.map((link) => (
            <Link key={link.href} href={link.href} className="text-sm text-white/60 transition-colors hover:text-white">
              {link.label}
            </Link>
          ))}
        </nav>
      </div>
    </footer>
  );
}
