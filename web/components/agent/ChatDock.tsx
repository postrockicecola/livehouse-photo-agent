"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { FocusActionBar, PromptChipList, RecipeChipRow } from "@/components/agent/PromptViews";
import { ShowcasePreviewModal } from "@/components/agent/ShowcasePreviewModal";
import { TurnBubble } from "@/components/agent/TurnBubble";
import { GALLERY_FOCUS_EVENT, readGalleryFocusContext } from "@/components/agent/agentChat";
import { PHASE_COPY, usePromptPhase, type PromptStages } from "@/components/agent/promptPhase";
import { showcasePreview, type ShowcasePreview } from "@/components/agent/toolCalls";
import { useAgentChat } from "@/components/agent/useAgentChat";
import { emitGalleryAction, onGalleryAction } from "@/lib/galleryActions";
import { GALLERY_SEMANTIC_SUGGESTIONS } from "@/lib/productIa";
import { clearSessionVibeApi } from "@/lib/sessionVibe";

const MODE_HINT =
  "当前场次策展：点配方可直接短名单（交片 / 朋友圈 / 最炸…）；也可搜主体、定胶片、导出。打开一张图后会出现「解释这张 / 推荐胶片」。";

/** Basename of the photo open on the Gallery page, if any. */
function useGalleryFocusFile(): string {
  const [focusFile, setFocusFile] = useState("");
  useEffect(() => {
    const sync = () => setFocusFile(readGalleryFocusContext().focus_file ?? "");
    sync();
    window.addEventListener(GALLERY_FOCUS_EVENT, sync);
    window.addEventListener("focus", sync);
    return () => {
      window.removeEventListener(GALLERY_FOCUS_EVENT, sync);
      window.removeEventListener("focus", sync);
    };
  }, []);
  return focusFile;
}

export function ChatDock({
  apiBase,
  previewsDir,
  context,
  initialPrompt,
  defaultOpen = false,
  promptStages,
}: {
  apiBase: string;
  previewsDir?: string | null;
  context: string;
  /** Prefill + open dock once (e.g. landing hero `?q=`), then auto-send. */
  initialPrompt?: string | null;
  /** Open the panel on mount (Studio entry). */
  defaultOpen?: boolean;
  /** Guided steps instead of the free-form recipes; the step advances on tool success. */
  promptStages?: PromptStages;
}) {
  const [open, setOpen] = useState(defaultOpen);
  const [preview, setPreview] = useState<ShowcasePreview | null>(null);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const focusFile = useGalleryFocusFile();
  const { phase, advance, restart } = usePromptPhase(Boolean(promptStages));
  const { turns, input, setInput, sending, send, reset } = useAgentChat({
    apiBase,
    context,
    previewsDir,
    open,
    initialPrompt,
    onTurnDone: advance,
  });
  const onPick = (prompt: string) => void send(prompt);

  const openShowcase = useCallback((next: ShowcasePreview) => {
    if (!next.items.length) return;
    // Keep the curator dock on top of the preview so the user can keep chatting.
    setOpen(true);
    setPreview(next);
  }, []);

  // Studio / Showcase: Gallery page is not mounted, so auto-open the static preview
  // when Agent emits the same gallery UI actions with /showcase paths.
  useEffect(
    () =>
      onGalleryAction(({ action, tool, metadata }) => {
        const next = showcasePreview({ tool, args: {}, ok: true, metadata: { ...metadata, ui_action: action } });
        if (action === "search" || next.variant === "vibe") openShowcase(next);
      }),
    [openShowcase],
  );

  useEffect(() => {
    if (initialPrompt?.trim()) setOpen(true);
  }, [initialPrompt]);

  useEffect(() => {
    const node = scrollRef.current;
    if (node) node.scrollTop = node.scrollHeight;
  }, [turns, open, sending]);

  const resetChat = useCallback(() => {
    reset();
    restart();
    // Chat transcript ≠ session vibe on disk; clearing chat should drop the sticky
    // grade so the next search preview is not still B&W / Cinestill from last turn.
    void clearSessionVibeApi(apiBase)
      .then(() => emitGalleryAction("reload_vibe", "apply_film_vibe", { ui_action: "reload_vibe", session_vibe: null }))
      .catch(() => {
        /* ignore — search preview no longer reads session vibe anyway */
      });
  }, [apiBase, reset, restart]);

  return (
    <>
    {preview ? <ShowcasePreviewModal {...preview} onClose={() => setPreview(null)} /> : null}

    {/* z-70: above ShowcasePreviewModal (60) / SelectedPreviewModal (55). */}
    <div
      data-chat-dock
      className="fixed right-4 z-[70] flex flex-col items-end gap-2 transition-[bottom] duration-200"
      style={{ bottom: "var(--luma-chat-bottom, 1rem)" }}
    >
      {open ? (
        <div className="relative flex h-[min(560px,calc(100vh-5.5rem-var(--luma-chat-bottom,1rem)))] w-[min(380px,calc(100vw-2rem))]">
          {/* Left-edge collapse tab — retracts the dock toward the right edge. */}
          <button
            type="button"
            onClick={() => setOpen(false)}
            aria-label="收起策展助手"
            title="收起"
            className="group absolute -left-3.5 top-1/2 z-10 flex h-14 w-3.5 -translate-y-1/2 items-center justify-center rounded-l-[8px] border border-r-0 border-white/[0.1] bg-[#121212]/95 text-white/40 shadow-[-2px_0_12px_rgba(0,0,0,0.35)] backdrop-blur-md transition-colors hover:bg-white/[0.07] hover:text-white/75"
          >
            <svg
              className="h-3 w-3 shrink-0 transition-transform duration-200 group-hover:translate-x-px"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2.5"
              strokeLinecap="round"
              strokeLinejoin="round"
              aria-hidden
            >
              <path d="M9 6l6 6-6 6" />
            </svg>
          </button>

          <div className="flex min-w-0 flex-1 flex-col overflow-hidden rounded-[8px] border border-white/[0.1] bg-[#0d0d0d]/95 shadow-2xl backdrop-blur-md">
            <div className="flex shrink-0 items-center justify-between border-b border-white/[0.06] px-3 py-2.5">
              <div className="flex items-center gap-2">
                <span className="h-2 w-2 rounded-full bg-emerald-400/90 shadow-[0_0_10px_rgba(52,211,153,0.5)]" aria-hidden />
                <span className="text-[12px] text-white/70">策展助手</span>
              </div>
              <button
                type="button"
                onClick={resetChat}
                title="清空对话"
                className="rounded-[3px] px-1.5 py-0.5 text-[12px] text-white/35 hover:text-white/60"
              >
                清空
              </button>
            </div>

            <div ref={scrollRef} className="flex-1 space-y-3 overflow-y-auto px-3 py-3">
              {turns.length === 0 ? (
                <div className="space-y-3 pt-2">
                  <p className="text-[12px] leading-relaxed text-white/35">{MODE_HINT}</p>
                  {promptStages ? (
                    <>
                      <p className="font-mono text-[9px] uppercase tracking-[0.16em] text-white/28">
                        {PHASE_COPY[phase].step}
                      </p>
                      <PromptChipList
                        prompts={promptStages[phase]}
                        onPick={onPick}
                        eyebrow={PHASE_COPY[phase].eyebrow}
                      />
                    </>
                  ) : (
                    <>
                      <div className="space-y-1.5">
                        <p className="font-mono text-[9px] uppercase tracking-[0.16em] text-white/30">
                          配方 · 点一下就短名单
                        </p>
                        <RecipeChipRow onPick={onPick} disabled={sending} />
                      </div>
                      <div className="flex flex-col gap-1.5">
                        <p className="font-mono text-[9px] uppercase tracking-[0.16em] text-white/30">
                          也可以这样问
                        </p>
                        {GALLERY_SEMANTIC_SUGGESTIONS.map((s) => (
                          <button
                            key={s}
                            type="button"
                            disabled={sending}
                            onClick={() => onPick(s)}
                            className="rounded-[4px] border border-white/[0.06] bg-white/[0.02] px-2.5 py-1.5 text-left text-[12px] text-white/55 transition-colors hover:bg-white/[0.05] hover:text-white/75 disabled:opacity-35"
                          >
                            {s}
                          </button>
                        ))}
                      </div>
                      {focusFile ? (
                        <FocusActionBar focusFile={focusFile} onPick={onPick} disabled={sending} />
                      ) : null}
                    </>
                  )}
                </div>
              ) : (
                <>
                {turns.map((t, i) => (
                  <TurnBubble
                    key={i}
                    turn={t}
                    askedBy={turns[i - 1]?.role === "user" ? turns[i - 1].text : undefined}
                    apiBase={apiBase}
                    sending={sending}
                    onPick={onPick}
                    onOpenShowcase={openShowcase}
                  />
                ))}
                {promptStages && phase !== "select" && !sending ? (
                  <div className="rounded-[6px] border border-amber-400/20 bg-amber-400/[0.04] px-2.5 py-2.5">
                    <PromptChipList
                      prompts={promptStages[phase]}
                      onPick={onPick}
                      eyebrow={PHASE_COPY[phase].followUp}
                    />
                  </div>
                ) : null}
                {!promptStages && focusFile && !sending ? (
                  <FocusActionBar focusFile={focusFile} onPick={onPick} disabled={sending} />
                ) : null}
                </>
              )}
            </div>

            <div className="shrink-0 border-t border-white/[0.06] p-2.5">
              {!promptStages ? (
                <div className="mb-2">
                  <RecipeChipRow onPick={onPick} disabled={sending} />
                </div>
              ) : null}
              <div className="flex items-end gap-2">
                <textarea
                  value={input}
                  onChange={(e) => setInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && !e.shiftKey) {
                      e.preventDefault();
                      void send(input);
                    }
                  }}
                  rows={1}
                  placeholder="例如：选出10张交片 / 有孤独感的吉他手"
                  className="max-h-28 min-h-[38px] flex-1 resize-none rounded-[5px] border border-white/[0.08] bg-white/[0.04] px-2.5 py-2 text-[13px] text-white/80 placeholder:text-white/28 focus:border-white/[0.14] focus:outline-none"
                />
                <button
                  type="button"
                  disabled={sending || !input.trim()}
                  onClick={() => void send(input)}
                  className="h-[38px] shrink-0 rounded-[5px] border border-white/[0.1] bg-white/[0.08] px-3 text-[13px] text-white/75 transition-colors hover:bg-white/[0.14] disabled:opacity-35"
                >
                  发送
                </button>
              </div>
            </div>
          </div>
        </div>
      ) : (
        <button
          type="button"
          onClick={() => setOpen(true)}
          aria-label="打开策展助手"
          aria-expanded={false}
          title="策展助手"
          className="flex h-12 w-12 items-center justify-center rounded-[14px] border border-white/[0.1] bg-white/[0.08] text-white/80 shadow-lg backdrop-blur-md transition-colors hover:bg-white/[0.14]"
        >
          <img
            src="/brand/luma-icon.png"
            alt=""
            width={32}
            height={32}
            className="h-8 w-8 rounded-[10px] object-cover"
            draggable={false}
          />
        </button>
      )}
    </div>
    </>
  );
}
