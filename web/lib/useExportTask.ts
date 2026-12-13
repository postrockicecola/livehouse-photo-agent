"use client";

import { useCallback } from "react";
import { formatApiErrorDetail } from "@/lib/formatApiError";
import { fetchTaskStatus, postExportImages, type ExportResult } from "@/lib/galleryApi";

/**
 * Submit `/api/export-images` and, when the server runs it in the background, poll the task until done.
 * Progress is reported through `setActionMsg`. Resolves with a successful `ExportResult`; throws otherwise.
 */
export function useExportTask(setActionMsg: (msg: string) => void) {
  return useCallback(
    async (body: string, itemCount: number): Promise<ExportResult> => {
      const res = await postExportImages(body);
      const rawText = await res.text();
      let data: ExportResult;
      try {
        data = rawText ? JSON.parse(rawText) : {};
      } catch {
        const snippet = rawText.replace(/\s+/g, " ").trim().slice(0, 200);
        const looksHtml = /^\s*</.test(rawText) || snippet.includes("<!DOCTYPE");
        throw new Error(
          looksHtml
            ? `导出请求失败（HTTP ${res.status}）：Next 代理或 gallery_server 异常。请确认 gallery_server 在 8080 运行；大批量导出可设置 web/.env.local 中 NEXT_PUBLIC_API_BASE=http://127.0.0.1:8080 直连 API。${snippet ? ` 响应片段：${snippet}` : ""}`
            : `服务器返回非 JSON（HTTP ${res.status}）。${snippet || "请确认 gallery_server 已启动且 GALLERY_API_ORIGIN 指向 8080。"}`,
        );
      }
      if (!res.ok) {
        const msg = formatApiErrorDetail(data, { httpStatus: res.status, rawBody: rawText });
        const hint =
          res.status === 422
            ? "（422 多为请求 JSON 字段与后端模型不一致，可打开浏览器开发者工具 → Network 查看响应体。）"
            : "";
        throw new Error(`[HTTP ${res.status}] ${msg}${hint}`);
      }
      if (!data?.success) {
        const errList = Array.isArray(data.errors) ? data.errors.filter(Boolean).slice(0, 5).join("；") : "";
        throw new Error(
          [data.error ?? "导出失败（未写入任何 JPEG/RAW）", errList].filter(Boolean).join(" — "),
        );
      }
      if (data.background && data.task_id) {
        const taskId = data.task_id;
        setActionMsg(`后台导出已开始：0 / ${itemCount}`);
        for (;;) {
          await new Promise((resolve) => globalThis.setTimeout(resolve, 1200));
          const statusRes = await fetchTaskStatus(taskId);
          if (!statusRes.ok) {
            throw new Error(`无法读取导出进度（HTTP ${statusRes.status}）`);
          }
          const status = (await statusRes.json()) as {
            state?: string;
            progress?: { done?: number; total?: number; file?: string; percent?: number };
            result?: ExportResult;
            error?: string;
          };
          if (status.state === "PROGRESS") {
            const done = Number(status.progress?.done ?? 0);
            const total = Number(status.progress?.total ?? itemCount);
            const file = status.progress?.file ? ` · ${status.progress.file}` : "";
            setActionMsg(`后台导出中：${done} / ${total}${file}`);
            continue;
          }
          if (status.state === "SUCCESS") {
            data = status.result ?? {};
            break;
          }
          if (status.state === "FAILURE" || status.state === "REVOKED") {
            throw new Error(status.error || `后台任务 ${status.state}`);
          }
        }
      }
      if (!data?.success) {
        const errList = Array.isArray(data.errors) ? data.errors.filter(Boolean).slice(0, 5).join("；") : "";
        throw new Error(
          [data.error ?? "后台导出失败（未写入任何 JPEG/RAW）", errList].filter(Boolean).join(" — "),
        );
      }
      return data;
    },
    [setActionMsg],
  );
}
