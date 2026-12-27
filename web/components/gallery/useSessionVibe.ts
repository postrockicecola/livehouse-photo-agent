"use client";

import { useCallback, useEffect, useState } from "react";
import {
  clearSessionVibeApi,
  fetchSessionVibe,
  saveSessionVibe,
  sessionVibeMatched,
  type SessionVibeState,
} from "@/lib/sessionVibe";

function errorText(e: unknown): string {
  return e instanceof Error ? e.message : "unknown";
}

/** The film look described in words for the whole session. */
export function useSessionVibe(apiBase: string, reloadNonce: number, setActionMsg: (msg: string) => void) {
  const [vibe, setVibe] = useState<SessionVibeState | null>(null);
  const [prompt, setPrompt] = useState("");
  const [useForExport, setUseForExport] = useState(false);
  const [busy, setBusy] = useState(false);

  /** Take over a vibe that was saved elsewhere (server or assistant). */
  const adopt = useCallback((sv: SessionVibeState) => {
    setVibe(sv);
    setPrompt(sv.prompt ?? "");
    setUseForExport(sessionVibeMatched(sv));
  }, []);

  const drop = useCallback(() => {
    setVibe(null);
    setUseForExport(false);
  }, []);

  useEffect(() => {
    let cancelled = false;
    void fetchSessionVibe(apiBase)
      .then((data) => data.session_vibe)
      .catch(() => null)
      .then((sv) => {
        if (cancelled) return;
        if (sv?.film_variant) adopt(sv);
        else setVibe(null);
      });
    return () => {
      cancelled = true;
    };
  }, [apiBase, reloadNonce, adopt]);

  const apply = async () => {
    const text = prompt.trim();
    if (!text) {
      setActionMsg("请输入风格描述，例如：浪漫复古、理光街拍、电影感");
      return;
    }
    setBusy(true);
    setActionMsg("");
    try {
      const sv = (await saveSessionVibe(apiBase, text)).session_vibe;
      if (!sv?.film_variant) throw new Error("服务端未返回有效胶片型号");
      setVibe(sv);
      const matched = sessionVibeMatched(sv);
      setUseForExport(matched);
      setActionMsg(
        matched
          ? `已应用会话风格：${sv.label_zh}（${sv.film_variant}）`
          : `未能识别「${text.slice(0, 24)}」对应的胶片风格；请换关键词或打开 Lab 手动选胶片。${sv.reason_zh ? ` ${sv.reason_zh}` : ""}`,
      );
    } catch (e: unknown) {
      setActionMsg(`风格应用失败: ${errorText(e)}`);
    } finally {
      setBusy(false);
    }
  };

  const clear = async () => {
    setBusy(true);
    try {
      await clearSessionVibeApi(apiBase);
      drop();
      setPrompt("");
      setActionMsg("已清除会话 Vibe 风格");
    } catch (e: unknown) {
      setActionMsg(`清除失败: ${errorText(e)}`);
    } finally {
      setBusy(false);
    }
  };

  const matched = sessionVibeMatched(vibe) ? vibe : null;
  return {
    vibe,
    /** The vibe when the words really matched a film look; null otherwise. */
    matched,
    prompt,
    setPrompt,
    busy,
    useForExport,
    setUseForExport,
    exportWithVibe: useForExport && matched != null,
    adopt,
    drop,
    apply,
    clear,
  };
}

export type SessionVibe = ReturnType<typeof useSessionVibe>;
