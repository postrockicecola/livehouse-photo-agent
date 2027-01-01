import "./globals.css";
import type { Metadata } from "next";
import { IBM_Plex_Mono, Outfit } from "next/font/google";
import { GlobalChatDock } from "@/components/agent/GlobalChatDock";
import { ScrollToTop } from "@/components/ScrollToTop";

const sans = Outfit({
  subsets: ["latin"],
  variable: "--font-luma-sans",
  display: "swap",
});

const mono = IBM_Plex_Mono({
  subsets: ["latin"],
  weight: ["400", "500"],
  variable: "--font-luma-mono",
  display: "swap",
});

export const metadata: Metadata = {
  title: "Luma — 视觉推理平台",
  description:
    "跑在真实演出摄影上的视觉推理平台：把有限的模型预算花在对的照片上，任务可恢复、调用可追踪、效果可评估。",
  icons: {
    icon: [{ url: "/brand/luma-icon.png", type: "image/png", sizes: "any" }],
    apple: [{ url: "/brand/luma-icon.png", type: "image/png" }],
  },
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="zh-CN" className={`${sans.variable} ${mono.variable}`}>
      <body>
        {children}
        <GlobalChatDock />
        <ScrollToTop />
      </body>
    </html>
  );
}
