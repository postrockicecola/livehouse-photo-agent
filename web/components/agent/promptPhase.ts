/** Guided three-step prompts (select → style → find); each step unlocks when the assistant's tools succeed. */
import { useCallback, useState } from "react";
import type { AgentToolCall } from "@/components/agent/agentChat";
import { appliedFilmVibe, isSearchCall } from "@/components/agent/toolCalls";

type PromptPhase = "select" | "style" | "find";
export type PromptStages = Record<PromptPhase, readonly string[]>;

const STORAGE_KEY = "luma.studio_agent_prompt_phase";

export const PHASE_COPY: Record<PromptPhase, { step: string; eyebrow: string; followUp: string }> = {
  select: { step: "Step 1 · 选出得分最高的 10 张", eyebrow: "试试这样问", followUp: "试试这样问" },
  style: { step: "Step 2 · 试试修成一种风格", eyebrow: "下一步", followUp: "选好了？试试修成一种风格" },
  find: { step: "Step 3 · 找出吉他手", eyebrow: "下一步", followUp: "风格好了？再找吉他手" },
};

function readStoredPhase(): PromptPhase {
  try {
    const v = sessionStorage.getItem(STORAGE_KEY);
    return v === "style" || v === "find" ? v : "select";
  } catch {
    return "select";
  }
}

/** Current step, persisted per tab. ``enabled`` is false where the dock is free-form. */
export function usePromptPhase(enabled: boolean) {
  const [phase, setPhase] = useState<PromptPhase>(() => (enabled ? readStoredPhase() : "select"));

  const goTo = useCallback(
    (next: PromptPhase) => {
      if (!enabled) return;
      setPhase(next);
      try {
        sessionStorage.setItem(STORAGE_KEY, next);
      } catch {
        /* ignore */
      }
    },
    [enabled],
  );

  const advance = useCallback(
    (calls: AgentToolCall[]) => {
      let next = phase;
      // Cascade so a single style turn (search + vibe) can skip select → find.
      if (next === "select" && calls.some(isSearchCall)) next = "style";
      if (next === "style" && calls.some(appliedFilmVibe)) next = "find";
      if (next !== phase) goTo(next);
    },
    [phase, goTo],
  );

  const restart = useCallback(() => goTo("select"), [goTo]);

  return { phase, advance, restart };
}
