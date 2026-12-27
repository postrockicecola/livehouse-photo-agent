"use client";

import { useCallback, useEffect, useState } from "react";
import { fetchTasteProfile, rebuildTasteProfile, tasteTopHints, type TasteProfile } from "@/lib/tasteProfile";

/** 「我的口味」: whether the personal ranking is ready, and what it has learned. */
export function useTasteProfile(apiBase: string, basePath: string | null, reloadNonce: number) {
  const [profile, setProfile] = useState<TasteProfile | null>(null);
  const [active, setActive] = useState(false);
  const [message, setMessage] = useState("");

  const refresh = useCallback(async () => {
    try {
      const t = await fetchTasteProfile(apiBase);
      setProfile(t.profile);
      setActive(t.active);
      setMessage(t.active ? "" : "勾选至少 5 张图并保存后，可生成「我的口味」排序");
    } catch {
      setProfile(null);
      setActive(false);
    }
  }, [apiBase]);

  useEffect(() => {
    if (basePath) void refresh();
  }, [basePath, reloadNonce, refresh]);

  const relearn = async () => {
    try {
      await rebuildTasteProfile(apiBase);
      await refresh();
      setMessage("口味模型已更新");
    } catch (e: unknown) {
      setMessage(e instanceof Error ? e.message : "更新失败（需≥5张已选且有 audit 维度）");
    }
  };

  return { active, hints: tasteTopHints(profile), message, refresh, relearn };
}

export type Taste = ReturnType<typeof useTasteProfile>;
