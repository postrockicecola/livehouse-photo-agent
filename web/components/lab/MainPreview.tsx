"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { isFilmPreviewWarmed, preloadFilmPreviewUrl } from "@/lib/filmPreviewPreload";

const STAGE_IMAGE_MAX_H = "min(82dvh, calc(100dvh - 11rem))";

type MainPreviewProps = {
  /** Look + rotation; when only the optical sliders move it stays the same and the old render is held. */
  variantKey: string;
  plainUrl: string | null;
  /** When set, load after plain is shown (progressive). */
  filmUrl: string | null;
};

/** 主图：先原图立即可见，胶片 LUT 后台加载后叠上（与 strip 缩略图策略一致）。 */
export function MainPreview({ variantKey, plainUrl, filmUrl }: MainPreviewProps) {
  const instantUrl = plainUrl ?? filmUrl;
  const [displaySrc, setDisplaySrc] = useState<string | null>(instantUrl);
  const [gradeReady, setGradeReady] = useState(() => !filmUrl || filmUrl === plainUrl);
  const loadGenRef = useRef(0);
  const lastVariantKeyRef = useRef("");
  const displaySrcRef = useRef(displaySrc);
  const gradeReadyRef = useRef(gradeReady);
  displaySrcRef.current = displaySrc;
  gradeReadyRef.current = gradeReady;

  useEffect(() => {
    const gen = ++loadGenRef.current;
    const noGrade = !filmUrl || filmUrl === plainUrl;
    const opticalOnlyReload = lastVariantKeyRef.current === variantKey;
    lastVariantKeyRef.current = variantKey;

    if (noGrade || !filmUrl) {
      setGradeReady(true);
      setDisplaySrc(plainUrl ?? filmUrl);
      return;
    }

    const nextIsFilmGrade = Boolean(plainUrl && filmUrl !== plainUrl);
    const holdPreviousGrade =
      nextIsFilmGrade &&
      gradeReadyRef.current &&
      Boolean(displaySrcRef.current) &&
      displaySrcRef.current !== plainUrl &&
      displaySrcRef.current !== filmUrl;

    if (!opticalOnlyReload && !holdPreviousGrade) {
      setGradeReady(false);
      setDisplaySrc(plainUrl ?? filmUrl);
    }

    if (isFilmPreviewWarmed(filmUrl)) {
      setDisplaySrc(filmUrl);
      setGradeReady(true);
      return;
    }

    const probe = new Image();
    probe.onload = () => {
      if (loadGenRef.current !== gen) return;
      setDisplaySrc(filmUrl);
      setGradeReady(true);
    };
    probe.onerror = () => {
      if (loadGenRef.current !== gen) return;
      setGradeReady(true);
    };
    probe.src = filmUrl;
    preloadFilmPreviewUrl(filmUrl);

    return () => {
      loadGenRef.current = gen + 1;
    };
  }, [variantKey, plainUrl, filmUrl]);

  const onImgError = useCallback(() => {
    if (plainUrl && displaySrc !== plainUrl) setDisplaySrc(plainUrl);
    setGradeReady(true);
  }, [plainUrl, displaySrc]);

  const pendingGrade = Boolean(filmUrl && filmUrl !== plainUrl && !gradeReady);

  return (
    <section className="relative flex min-h-0 flex-1 flex-col bg-black" aria-label="主图预览">
      <div className="flex min-h-0 flex-1 items-center justify-center px-3 py-2 sm:px-4">
        {displaySrc ? (
          <div className="relative flex max-h-full max-w-full items-center justify-center">
            <div
              className="pointer-events-none absolute inset-[-12%] rounded-lg opacity-40 blur-3xl"
              style={{
                background:
                  "radial-gradient(ellipse 70% 60% at 50% 50%, rgba(255,255,255,0.07) 0%, transparent 72%)",
              }}
              aria-hidden
            />
            <img
              src={displaySrc}
              alt=""
              className={[
                "relative max-w-full object-contain transition-[opacity,filter] duration-75 ease-out",
                pendingGrade ? "opacity-[0.92] saturate-[0.97]" : "opacity-100 saturate-100",
              ].join(" ")}
              style={{
                maxHeight: STAGE_IMAGE_MAX_H,
                width: "auto",
                height: "auto",
                filter:
                  "drop-shadow(0 0 42px rgba(255,255,255,0.06)) drop-shadow(0 24px 64px rgba(0,0,0,0.75))",
              }}
              draggable={false}
              onError={onImgError}
            />
          </div>
        ) : (
          <div className="text-[11px] font-light text-white/20">暂无预览</div>
        )}
      </div>
    </section>
  );
}
