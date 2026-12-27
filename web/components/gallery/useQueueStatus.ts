"use client";

import { useEffect, useState } from "react";

const FIRST_LOAD_DELAY_MS = 2_500;
const REFRESH_MS = 15_000;

type QueueBacklogLite = {
  workers?: Array<{ worker: string }>;
  totals?: { active?: number; reserved?: number; scheduled?: number };
  redis_error?: string | null;
  celery_unavailable?: boolean;
};

/** Worker / queue / Redis health for the tools panel; starts after first paint. */
export function useQueueStatus(apiBase: string) {
  const [backlog, setBacklog] = useState<QueueBacklogLite | null>(null);

  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    const load = async () => {
      try {
        const res = await fetch(`${apiBase}/api/tasks/queue-backlog`, { cache: "no-store" });
        const data = res.ok ? await res.json() : null;
        if (!cancelled && data) setBacklog(data);
      } catch {
        if (!cancelled) setBacklog(null);
      }
      if (!cancelled) timer = setTimeout(load, REFRESH_MS);
    };
    timer = setTimeout(load, FIRST_LOAD_DELAY_MS);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [apiBase]);

  const { active = 0, reserved = 0, scheduled = 0 } = backlog?.totals ?? {};
  const jobs = active + reserved + scheduled;
  return {
    workers: backlog?.workers?.length ?? 0,
    queue: backlog?.celery_unavailable ? "n/a" : jobs === 0 ? "idle" : `${jobs} jobs`,
    redisOk: !backlog?.redis_error,
  };
}

export type QueueStatus = ReturnType<typeof useQueueStatus>;
