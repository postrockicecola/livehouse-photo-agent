"use client";

import { useEffect, useState } from "react";
import { usePathname, useRouter } from "next/navigation";
import { ChatDock } from "@/components/agent/ChatDock";
import { getApiBase } from "@/lib/apiBase";
import { onGalleryAction, requestVibePreviewOnGallery } from "@/lib/galleryActions";
import {
  STUDIO_FIND_PROMPTS,
  STUDIO_SELECT_PROMPTS,
  STUDIO_STYLE_PROMPTS,
} from "@/lib/productIa";
import { isShowcaseClient } from "@/lib/showcase";

const API_BASE = getApiBase();

/** Off by default; set NEXT_PUBLIC_CHAT_DOCK=1 to bring the assistant back. */
const CHAT_ENABLED = process.env.NEXT_PUBLIC_CHAT_DOCK === "1";

const SHOWCASE_PROMPT_STAGES = {
  select: STUDIO_SELECT_PROMPTS,
  style: STUDIO_STYLE_PROMPTS,
  find: STUDIO_FIND_PROMPTS,
} as const;

/** Surfaces where the curation assistant is in-context. */
function showChatOnPath(pathname: string | null): boolean {
  if (!pathname) return false;
  if (pathname === "/" || pathname.startsWith("/gallery") || pathname.startsWith("/studio")) return true;
  return false;
}

/**
 * Site-wide curation assistant FAB.
 * Reads landing hero `?q=` once to open + auto-send.
 * Showcase Studio/Gallery: three-step ladder only (select → style → guitar).
 * Film-vibe tools applied off-/gallery navigate to Gallery for graded preview.
 */
export function GlobalChatDock() {
  const [initialPrompt, setInitialPrompt] = useState<string | null>(null);
  const [previewsDir, setPreviewsDir] = useState<string | null>(null);
  const pathname = usePathname();
  const router = useRouter();
  const onStudio = Boolean(pathname?.startsWith("/studio"));
  const onGallery = Boolean(pathname?.startsWith("/gallery"));
  const showcase = isShowcaseClient();
  /** Studio always; Gallery only in read-only Showcase (local Gallery keeps freeform). */
  const useLadder = onStudio || (showcase && onGallery);

  useEffect(() => {
    try {
      setInitialPrompt(new URLSearchParams(window.location.search).get("q"));
    } catch {
      setInitialPrompt(null);
    }
  }, []);

  useEffect(() => {
    const read = () => {
      try {
        const v = sessionStorage.getItem("luma.active_previews_dir");
        setPreviewsDir(v && v.trim() ? v.trim() : null);
      } catch {
        setPreviewsDir(null);
      }
    };
    read();
    window.addEventListener("focus", read);
    return () => window.removeEventListener("focus", read);
  }, [pathname]);

  useEffect(
    () =>
      onGalleryAction(({ action, metadata }) => {
        if (action !== "reload_vibe") return;
        // Showcase Studio opens CSS grade locally — don't bounce to /gallery.
        if (metadata.showcase || !metadata.session_vibe || onGallery) return;
        requestVibePreviewOnGallery();
        router.push("/gallery");
      }),
    [onGallery, router],
  );

  if (!CHAT_ENABLED || !showChatOnPath(pathname)) return null;

  return (
    <ChatDock
      key={onStudio ? "studio" : onGallery ? "gallery" : "landing"}
      apiBase={API_BASE}
      previewsDir={previewsDir}
      context={onStudio ? "studio" : "gallery"}
      initialPrompt={initialPrompt}
      defaultOpen={onStudio || Boolean(initialPrompt?.trim())}
      promptStages={useLadder ? SHOWCASE_PROMPT_STAGES : undefined}
    />
  );
}
