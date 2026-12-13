"use client";

import { useCallback, useRef } from "react";

/**
 * Background image decode queue (max 3 in flight). Each URL is decoded at most once per mount.
 * Returns a stable `enqueueDecode(urls)` callback.
 */
export function useDecodeQueue() {
  const decodeQueueRef = useRef<string[]>([]);
  const decodingSetRef = useRef<Set<string>>(new Set());
  const decodePumpingRef = useRef(false);

  const enqueueDecode = useCallback((urls: string[]) => {
    for (const u of urls) {
      if (!u) continue;
      if (decodingSetRef.current.has(u)) continue;
      decodingSetRef.current.add(u);
      decodeQueueRef.current.push(u);
    }
    if (decodePumpingRef.current) return;
    decodePumpingRef.current = true;
    const maxParallel = 3;
    let active = 0;
    const runNext = () => {
      while (active < maxParallel && decodeQueueRef.current.length > 0) {
        const url = decodeQueueRef.current.shift()!;
        active += 1;
        const img = new window.Image();
        img.decoding = "async";
        img.src = url;
        const done = () => {
          active -= 1;
          if (decodeQueueRef.current.length === 0 && active === 0) {
            decodePumpingRef.current = false;
            return;
          }
          runNext();
        };
        void img.decode().then(done).catch(done);
      }
      if (decodeQueueRef.current.length === 0 && active === 0) {
        decodePumpingRef.current = false;
      }
    };
    runNext();
  }, []);

  return enqueueDecode;
}
