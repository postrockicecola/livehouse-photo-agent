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
  title: "Luma — 演出照片初选",
  description:
    "一个给演出照片做初选的个人项目：用以前的交付记录筛选照片，再交给视觉大模型打分。",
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
