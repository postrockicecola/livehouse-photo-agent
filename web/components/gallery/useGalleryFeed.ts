"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import type { GalleryItem } from "@/components/types";
import { buildGalleryPlainImageUrl } from "@/lib/galleryDisplayUrl";
import {
  bootstrapGallery,
  EMPTY_GALLERY,
  fetchGalleryResultsPage,
  GALLERY_PAGE_LIMIT,
  type GalleryResultsPage,
  type GallerySort,
} from "@/lib/galleryLoad";
import { useDecodeQueue } from "@/lib/useDecodeQueue";

const BURST_DEDUPE_PREF_KEY = "livehouse.galleryBurstDedupe";
/** Safety net; first lite slice should finish well under this. */
const FETCH_TIMEOUT_MS = 30_000;
const FIRST_SCREEN_DECODE = 12;
const PREFETCH_DECODE = 24;
const APPENDED_DECODE = 36;
const LOAD_MORE_MIN_INTERVAL_MS = 500;

function readBurstDedupePref(): boolean {
  if (typeof window === "undefined") return false;
  try {
    return localStorage.getItem(BURST_DEDUPE_PREF_KEY) === "1";
  } catch {
    return false;
  }
}

function appendNew(prev: GalleryItem[], more: GalleryItem[]): GalleryItem[] {
  const keyOf = (it: GalleryItem, idx: number) => it.file ?? it.path ?? `item-${idx}`;
  const seen = new Set(prev.map(keyOf));
  return prev.concat(more.filter((x, i) => !seen.has(keyOf(x, i))));
}

/** The photo list: first slice, sort / burst options, infinite scroll, and refresh while a job is running. */
export function useGalleryFeed(apiBase: string, onProgress: (message: string) => void) {
  const [feed, setFeed] = useState(EMPTY_GALLERY);
  const [basePath, setBasePath] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [timedOut, setTimedOut] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [reloadNonce, setReloadNonce] = useState(0);
  const [sort, setSortState] = useState<GallerySort>("overall");
  const [burstDedupe, setBurstDedupeState] = useState(readBurstDedupePref);
  const prefetchedRef = useRef<{ offset: number; page: GalleryResultsPage } | null>(null);
  const lastLoadTsRef = useRef(0);
  /** Last observed totals, to notice progress of a running job. */
  const seenRef = useRef<{ raw: number | null; count: number; revision: number; running: boolean } | null>(null);

  const { items, nextOffset, hasMore, analysisRunning } = feed;
  const paginated = feed.loadSource === "results_api";

  const enqueueDecode = useDecodeQueue();
  const decodeAhead = useCallback(
    (list: GalleryItem[], limit: number) =>
      enqueueDecode(list.slice(0, limit).map((it) => buildGalleryPlainImageUrl(apiBase, it) ?? "")),
    [apiBase, enqueueDecode],
  );

  const fetchPage = useCallback(
    (offset: number, limit: number) => fetchGalleryResultsPage(apiBase, offset, limit, undefined, burstDedupe, sort),
    [apiBase, burstDedupe, sort],
  );

  const reload = useCallback(() => setReloadNonce((n) => n + 1), []);

  const setSort = useCallback(
    (next: GallerySort) => {
      setSortState(next);
      reload();
    },
    [reload],
  );

  const setBurstDedupe = useCallback(
    (on: boolean) => {
      setBurstDedupeState(on);
      try {
        localStorage.setItem(BURST_DEDUPE_PREF_KEY, on ? "1" : "0");
      } catch {
        /* ignore */
      }
      reload();
    },
    [reload],
  );

  useEffect(() => {
    let dead = false;
    const ctrl = new AbortController();
    const timer = setTimeout(() => {
      setTimedOut(true);
      ctrl.abort();
    }, FETCH_TIMEOUT_MS);

    setTimedOut(false);
    setLoading(true);
    void bootstrapGallery(ctrl.signal, { dedupe: burstDedupe, sort }).then((boot) => {
      clearTimeout(timer);
      if (dead) return;
      setFeed(boot);
      setLoading(false);
      seenRef.current = {
        raw: boot.totalRaw,
        count: boot.count,
        revision: boot.resultsRevision,
        running: boot.analysisRunning,
      };
      if (boot.activeBaseDir) {
        setBasePath(boot.activeBaseDir);
        try {
          sessionStorage.setItem("luma.active_previews_dir", boot.activeBaseDir);
        } catch {
          /* ignore */
        }
      }
      decodeAhead(boot.items, FIRST_SCREEN_DECODE);
    });
    return () => {
      dead = true;
      clearTimeout(timer);
      ctrl.abort();
    };
  }, [reloadNonce, decodeAhead, burstDedupe, sort]);

  // Mid-job: poll gallery totals and soft-reload when new Previews / scored rows appear.
  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      const data = await fetchPage(0, 1);
      if (cancelled || !data) return;
      const raw = Number(data.total_raw ?? data.count ?? 0);
      const count = Number(data.count ?? 0);
      const revision = Number(data.results_revision ?? 0);
      const running = Boolean(data.analysis_running);
      const prev = seenRef.current;
      seenRef.current = { raw, count, revision, running };
      setFeed((f) => (f.analysisRunning === running ? f : { ...f, analysisRunning: running }));

      const grew = prev ? raw > (prev.raw ?? 0) || count > prev.count : raw > 0;
      const rescored = prev != null && revision > 0 && revision !== prev.revision;
      const runStateChanged = prev != null && prev.running !== running;
      // Avoid reload loops when totals are unchanged after bootstrap.
      if (!grew && !rescored && !runStateChanged) return;
      onProgress(
        running ? `会话进行中：已发现 ${raw} 张预览，正在刷新画廊…` : "分析完成：正在按最终分数重新排序…",
      );
      reload();
    };
    const schedule = (delay: number) => {
      timer = setTimeout(async () => {
        await tick().catch(() => {
          /* ignore transient poll errors */
        });
        if (!cancelled) schedule(analysisRunning ? 2_000 : 30_000);
      }, delay);
    };
    schedule(analysisRunning ? 2_500 : 15_000);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [analysisRunning, fetchPage, onProgress, reload]);

  const loadMore = useCallback(async () => {
    if (!paginated || !hasMore || loadingMore || loading || nextOffset == null) return;
    const now = Date.now();
    if (now - lastLoadTsRef.current < LOAD_MORE_MIN_INTERVAL_MS) return;
    lastLoadTsRef.current = now;
    setLoadingMore(true);
    try {
      const prefetched = prefetchedRef.current?.offset === nextOffset ? prefetchedRef.current.page : null;
      if (prefetched) prefetchedRef.current = null;
      const data = prefetched ?? (await fetchPage(nextOffset, GALLERY_PAGE_LIMIT));
      const more = data.items ?? [];
      setFeed((f) => ({
        ...f,
        items: appendNew(f.items, more),
        nextOffset: data.next_offset ?? null,
        hasMore: Boolean(data.has_more),
      }));
      decodeAhead(more, APPENDED_DECODE);
    } catch {
      /* keep hasMore */
    } finally {
      setLoadingMore(false);
    }
  }, [paginated, hasMore, loadingMore, loading, nextOffset, fetchPage, decodeAhead]);

  // Fetch the next page while the browser is idle, so scrolling finds it ready.
  useEffect(() => {
    if (!paginated || !hasMore || nextOffset == null) return;
    let cancelled = false;
    const prefetch = async () => {
      if (cancelled || prefetchedRef.current?.offset === nextOffset) return;
      try {
        const page = await fetchPage(nextOffset, GALLERY_PAGE_LIMIT);
        if (cancelled) return;
        prefetchedRef.current = { offset: nextOffset, page };
        decodeAhead(page.items ?? [], PREFETCH_DECODE);
      } catch {
        /* ignore */
      }
    };
    // Safari has no requestIdleCallback.
    const idle = typeof window.requestIdleCallback === "function";
    const id = idle ? window.requestIdleCallback(prefetch, { timeout: 1500 }) : window.setTimeout(prefetch, 700);
    return () => {
      cancelled = true;
      if (idle) window.cancelIdleCallback(id);
      else window.clearTimeout(id);
    };
  }, [hasMore, nextOffset, loading, loadingMore, paginated, fetchPage, decodeAhead]);

  const empty = !loading && items.length === 0;
  return {
    ...feed,
    basePath,
    loading,
    loadingMore,
    paginated,
    empty,
    /** Banner text; only when nothing could be shown. */
    failure:
      empty && feed.error
        ? timedOut
          ? `连接超时（>${FETCH_TIMEOUT_MS / 1000}s）或 API 无数据。请确认 gallery_server 已启动；可检查 GALLERY_API_ORIGIN。`
          : feed.error
        : null,
    sort,
    setSort,
    burstDedupe,
    setBurstDedupe,
    loadMore,
    reload,
    reloadNonce,
  };
}

export type GalleryFeed = ReturnType<typeof useGalleryFeed>;
