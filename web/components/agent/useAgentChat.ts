"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import {
  fetchAgentHistory,
  persistentSessionId,
  readGalleryFocusContext,
  rotateSessionId,
  sendAgentChat,
  streamAgentChat,
  type AgentGuardrailEvent,
  type AgentHistoryTurn,
  type AgentToolCall,
} from "@/components/agent/agentChat";
import { emitToolCallActions } from "@/components/agent/toolCalls";

export type ChatTurn = {
  role: "user" | "assistant";
  text: string;
  toolCalls?: AgentToolCall[];
  guardrails?: AgentGuardrailEvent[];
  error?: boolean;
  streaming?: boolean;
  streamStatus?: string;
};

const MODE = "gallery";
const EMPTY_REPLY = "(空回复)";

/** Merge carefully: a naive replace drops toolCalls and removes 「打开风格预览」 CTAs. */
function mergeHistoryTurns(prev: ChatTurn[], hist: AgentHistoryTurn[]): ChatTurn[] {
  // Never clobber an in-flight stream with a text-only hydrate.
  if (prev.some((t) => t.streaming)) return prev;
  const next = hist.map((turn): ChatTurn => {
    if (turn.role !== "assistant" || turn.toolCalls?.length) return turn;
    // Preserve richer local toolCalls when the history row is text-only (race / old rows).
    const local = prev.find(
      (p) => p.role === "assistant" && p.text.trim() === turn.text.trim() && p.toolCalls?.length,
    );
    return local ? { ...turn, toolCalls: local.toolCalls, guardrails: local.guardrails } : turn;
  });
  // Keep trailing local turns not yet visible in persisted history.
  return [...next, ...prev.slice(next.length)];
}

/** Emits each write action of one turn once, although stream and final summary both report it. */
function turnActionEmitter(focusFile?: string) {
  const emitted = new Set<string>();
  return (calls: AgentToolCall[], turnCalls: AgentToolCall[]) => {
    const fresh = calls.filter((c) => {
      if (!c.ok || !c.metadata?.ui_action) return false;
      const key = `${c.tool}:${String(c.metadata.ui_action)}:${JSON.stringify(c.args ?? {})}`;
      if (emitted.has(key)) return false;
      emitted.add(key);
      return true;
    });
    emitToolCallActions(fresh, turnCalls, focusFile);
  };
}

/** Conversation state: persisted transcript, streaming send with a non-streaming fallback, reset. */
export function useAgentChat({
  apiBase,
  context,
  previewsDir,
  open,
  initialPrompt,
  onTurnDone,
}: {
  apiBase: string;
  context: string;
  previewsDir?: string | null;
  /** The transcript is (re)loaded each time the dock opens. */
  open: boolean;
  /** Sent once as a real turn after the transcript is loaded. */
  initialPrompt?: string | null;
  onTurnDone: (calls: AgentToolCall[]) => void;
}) {
  const [turns, setTurns] = useState<ChatTurn[]>([]);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const sessionIdRef = useRef("");
  const consumedInitialPrompt = useRef(false);
  const pendingAutoSend = useRef<string | null>(null);

  /** Mutate the trailing assistant turn (the one currently streaming) in place. */
  const patchLastAssistant = useCallback((patch: (t: ChatTurn) => Partial<ChatTurn>) => {
    setTurns((prev) => {
      const last = prev[prev.length - 1];
      return last?.role === "assistant" ? [...prev.slice(0, -1), { ...last, ...patch(last) }] : prev;
    });
  }, []);

  const send = useCallback(
    async (raw: string) => {
      const message = raw.trim();
      if (!message || sending) return;
      setInput("");
      setTurns((prev) => [
        ...prev,
        { role: "user", text: message },
        { role: "assistant", text: "", toolCalls: [], streaming: true, streamStatus: "正在连接 Agent…" },
      ]);
      setSending(true);

      const focus = readGalleryFocusContext();
      const body = {
        session_id: sessionIdRef.current,
        message,
        mode: MODE,
        previews_dir: previewsDir ?? undefined,
        ...focus,
      } as const;
      const settle = (patch: (t: ChatTurn) => Partial<ChatTurn>) =>
        patchLastAssistant((t) => ({ ...patch(t), streaming: false, streamStatus: undefined }));

      const streamTurn = async (): Promise<boolean> => {
        let turnCalls: AgentToolCall[] = [];
        const emitOnce = turnActionEmitter(focus.focus_file);
        const { receivedToken } = await streamAgentChat(apiBase, body, {
          onStatus: (status) => patchLastAssistant((t) => ({ streamStatus: status.message || t.streamStatus })),
          onToken: (text) => patchLastAssistant((t) => ({ text: t.text + text, streamStatus: undefined })),
          onToolCall: (call) => {
            turnCalls = [...turnCalls, call];
            patchLastAssistant((t) => ({
              toolCalls: [...(t.toolCalls ?? []), call],
              streamStatus: "工具执行完成，正在整理结果…",
            }));
            // Open Gallery preview as soon as the write skill returns — don't wait for the
            // model's final prose (which often claims success without a CTA).
            emitOnce([call], turnCalls);
          },
          onDone: (info) => {
            if (info.tool_calls.length) turnCalls = info.tool_calls;
            settle((t) => ({
              text: (t.text || info.reply || EMPTY_REPLY).trim(),
              toolCalls: info.tool_calls.length ? info.tool_calls : t.toolCalls,
              guardrails: info.guardrail_events,
            }));
            emitOnce(turnCalls, turnCalls);
            onTurnDone(turnCalls);
          },
          onError: (msg) => settle(() => ({ text: msg, error: true })),
        });
        return receivedToken;
      };

      const plainTurn = async () => {
        const data = await sendAgentChat(apiBase, body);
        const calls = data.tool_calls ?? [];
        settle(() => ({
          text: data.error || data.reply || EMPTY_REPLY,
          toolCalls: calls,
          guardrails: data.guardrail_events,
          error: Boolean(data.error),
        }));
        emitToolCallActions(calls, calls, focus.focus_file);
        if (!data.error) onTurnDone(calls);
      };

      try {
        // Stream failed, or opened but yielded no content (e.g. proxy buffering) → ask once more without SSE.
        if (!(await streamTurn().catch(() => false))) await plainTurn();
      } catch (e: unknown) {
        settle(() => ({ text: e instanceof Error ? e.message : "请求失败", error: true }));
      } finally {
        setSending(false);
      }
    },
    [apiBase, previewsDir, sending, patchLastAssistant, onTurnDone],
  );

  const sendRef = useRef(send);
  sendRef.current = send;

  useEffect(() => {
    const prompt = initialPrompt?.trim();
    if (!prompt || consumedInitialPrompt.current) return;
    consumedInitialPrompt.current = true;
    pendingAutoSend.current = prompt;
    setInput(prompt);
  }, [initialPrompt]);

  // Restore the persisted transcript when opening or switching context.
  useEffect(() => {
    if (!open) return;
    const sid = persistentSessionId(context, MODE);
    sessionIdRef.current = sid;
    let cancelled = false;
    void fetchAgentHistory(apiBase, sid, MODE).then((hist) => {
      if (cancelled) return;
      setTurns((prev) => mergeHistoryTurns(prev, hist));
      const pending = pendingAutoSend.current;
      if (!pending) return;
      pendingAutoSend.current = null;
      window.setTimeout(() => void sendRef.current(pending), 50);
    });
    return () => {
      cancelled = true;
    };
  }, [open, apiBase, context]);

  /** Drop the transcript and start a brand-new persisted conversation. */
  const reset = useCallback(() => {
    setTurns([]);
    sessionIdRef.current = rotateSessionId(context, MODE);
  }, [context]);

  return { turns, input, setInput, sending, send, reset };
}
