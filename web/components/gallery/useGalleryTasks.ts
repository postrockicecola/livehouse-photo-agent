"use client";

import { useCallback, useRef, useState } from "react";
import type { GalleryExportItem, GalleryItem } from "@/components/types";
import { catalogBasenameForExport, gallerySelectionKey } from "@/lib/defaultFilmExport";
import { serializeExportRequestBody } from "@/lib/exportPayload";
import { postAnalyzeTask, prewarmExportImages } from "@/lib/galleryApi";
import { isShowcaseClient } from "@/lib/showcase";
import { useExportTask } from "@/lib/useExportTask";

const SHOWCASE = isShowcaseClient();

export type GalleryTask = "export" | "enhance" | "lifestyle";

function errorText(e: unknown): string {
  return e instanceof Error ? e.message : "unknown";
}

/** Batch export and re-scoring jobs started from the selection bar. */
export function useGalleryTasks(exportWithVibe: boolean, setActionMsg: (msg: string) => void) {
  const [busy, setBusy] = useState<GalleryTask | null>(null);
  const prewarmedRef = useRef<Set<string>>(new Set());
  const runExportTask = useExportTask(setActionMsg);

  /** Ask the server to render one export ahead of time (once per spec, retried after a failure). */
  const prewarmExport = useCallback(
    (spec: GalleryExportItem) => {
      const body = serializeExportRequestBody([spec], "best", { useSessionVibe: exportWithVibe });
      const seen = prewarmedRef.current;
      if (seen.has(body)) return;
      seen.add(body);
      void prewarmExportImages(body)
        .then((res) => {
          if (!res.ok) seen.delete(body);
        })
        .catch(() => seen.delete(body));
    },
    [exportWithVibe],
  );

  const exportItems = async (items: GalleryItem[], exportByFile: Record<string, GalleryExportItem>) => {
    if (SHOWCASE) {
      setActionMsg("Showcase 只读：导出请本地 ./start_all.sh 后使用完整 Gallery。");
      return;
    }
    const rows = items.flatMap((it): GalleryExportItem[] => {
      const file = catalogBasenameForExport(it);
      return file ? [{ ...exportByFile[gallerySelectionKey(it)], file, rotate: Number(it.rotate_degrees ?? 0) }] : [];
    });
    if (!rows.length) {
      setActionMsg(
        "无法导出：选中的条目缺少 catalog 文件名（无 file 且无法从 path 解析出文件名）。请确认数据或改用带 file 字段的接口结果。",
      );
      return;
    }
    setBusy("export");
    setActionMsg("");
    try {
      const body = serializeExportRequestBody(rows, "best", { useSessionVibe: exportWithVibe, background: true });
      const data = await runExportTask(body, rows.length);
      const jpegs = data.count_jpeg ?? data.count ?? 0;
      const raws = data.count_raw ?? 0;
      const graded = data.count_graded_from_raw ?? 0;
      const dirs = graded > 0 || data.export_film_from_raw ? "jpeg/、raw/、graded_from_raw/" : "jpeg/ 与 raw/";
      const gradedNote = graded > 0 ? `、RAW 显影+胶片 ${graded} 张` : "";
      setActionMsg(`已导出 Preview 胶片 ${jpegs} 张、RAW 拷贝 ${raws} 张${gradedNote} → ${data.export_path}（${dirs}）`);
    } catch (e: unknown) {
      setActionMsg(`导出失败: ${errorText(e)}`);
    } finally {
      setBusy(null);
    }
  };

  /** Re-score every image of the session with the livehouse or the lifestyle rubric. */
  const analyze = async (mode: "livehouse" | "lifestyle", sourceDir: string | null) => {
    if (SHOWCASE) {
      setActionMsg("Showcase 只读：AI 强化需本地 gallery_server。");
      return;
    }
    const lifestyle = mode === "lifestyle";
    setBusy(lifestyle ? "lifestyle" : "enhance");
    setActionMsg("");
    try {
      const qs = new URLSearchParams({
        ...(sourceDir?.trim() ? { source_dir: sourceDir.trim() } : {}),
        score_all_images: "true",
        analysis_mode: mode,
      });
      const res = await postAnalyzeTask(`?${qs}`);
      const data = await res.json();
      if (!res.ok) throw new Error(data?.detail ?? "任务提交失败");
      const id = data.job_id ?? data.run_task_id ?? data.task_id;
      setActionMsg(
        data.status === "already_running"
          ? `分析已在进行: job ${id}`
          : `${lifestyle ? "生活人物" : "演出"}全量评分已提交: job ${id}`,
      );
    } catch (e: unknown) {
      setActionMsg(`任务提交失败: ${errorText(e)}`);
    } finally {
      setBusy(null);
    }
  };

  return { busy, prewarmExport, exportItems, analyze };
}
