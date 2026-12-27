"use client";

import {
  AssistantActionBar,
  GuardrailChip,
  SearchMissHints,
  ToolChip,
  VibePreviewFallbackButton,
} from "@/components/agent/ToolCallViews";
import { isVibePreviewCall, type OpenShowcaseFn } from "@/components/agent/toolCalls";
import type { ChatTurn } from "@/components/agent/useAgentChat";

/** Render assistant text with clickable http(s) links (web results / artifacts). */
function LinkifiedText({ text }: { text: string }) {
  const parts = text.split(/(https?:\/\/[^\s，。、）)]+)/g);
  return (
    <>
      {parts.map((part, i) =>
        /^https?:\/\//.test(part) ? (
          <a
            key={i}
            href={part}
            target="_blank"
            rel="noreferrer noopener"
            className="text-sky-300/90 underline decoration-sky-300/40 underline-offset-2 hover:text-sky-200"
          >
            {part}
          </a>
        ) : (
          <span key={i}>{part}</span>
        ),
      )}
    </>
  );
}

/** Drop model-invented Markdown image grids (![](DSC….jpg)) — UI CTA handles preview. */
function scrubAssistantText(text: string): string {
  const withoutImgs = text.replace(/!\[[^\]]*]\([^)]+\)\s*/g, "");
  return withoutImgs.replace(/\n{3,}/g, "\n\n").trim();
}

/** One message with the previews, hints and tool chips it earned. */
export function TurnBubble({
  turn: t,
  askedBy,
  apiBase,
  sending,
  onPick,
  onOpenShowcase,
}: {
  turn: ChatTurn;
  /** The user message this turn answers. */
  askedBy?: string;
  apiBase: string;
  sending: boolean;
  onPick: (prompt: string) => void;
  onOpenShowcase: OpenShowcaseFn;
}) {
  const calls = t.toolCalls ?? [];
  const settled = t.role === "assistant" && !t.streaming;
  return (
    <div className={t.role === "user" ? "flex justify-end" : "flex justify-start"}>
      <div
        className={[
          "max-w-[88%] rounded-[6px] px-2.5 py-2 text-[13px] leading-relaxed whitespace-pre-wrap break-words",
          t.role === "user"
            ? "bg-white/[0.1] text-white/85"
            : t.error
              ? "border border-rose-500/25 bg-rose-500/10 text-rose-100/85"
              : "border border-white/[0.06] bg-white/[0.03] text-white/75",
        ].join(" ")}
      >
        {t.streaming && !t.text ? (
          <div className="flex items-center gap-1 text-white/40">
            <span className="inline-block h-1.5 w-1.5 animate-pulse rounded-full bg-white/40" />
            {t.streamStatus || "思考中…"}
          </div>
        ) : (
          <div>
            {t.role === "assistant" ? (
              <LinkifiedText text={scrubAssistantText(t.text)} />
            ) : (
              t.text
            )}
            {t.streaming ? (
              <span className="ml-0.5 inline-block h-[1em] w-[2px] animate-pulse bg-white/50 align-[-0.15em]" aria-hidden />
            ) : null}
          </div>
        )}
        {calls.length ? <AssistantActionBar calls={calls} onOpenShowcase={onOpenShowcase} apiBase={apiBase} /> : null}
        {settled && calls.length ? <SearchMissHints calls={calls} onPick={onPick} disabled={sending} /> : null}
        {settled && t.text.includes("打开风格预览") && !calls.some(isVibePreviewCall) ? (
          <VibePreviewFallbackButton apiBase={apiBase} fallbackPrompt={askedBy} />
        ) : null}
        {calls.length || t.guardrails?.length ? (
          <div className="mt-1.5 flex flex-wrap gap-1">
            {calls.map((c, j) => (
              <ToolChip key={`t${j}`} call={c} onOpenShowcase={onOpenShowcase} />
            ))}
            {t.guardrails?.map((g, j) => <GuardrailChip key={`g${j}`} ev={g} />)}
          </div>
        ) : null}
      </div>
    </div>
  );
}
