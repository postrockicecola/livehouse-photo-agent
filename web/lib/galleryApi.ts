import { getApiBase } from "@/lib/apiBase";

const API_BASE = getApiBase();

export type ExportResult = {
  success?: boolean;
  error?: string;
  errors?: string[];
  detail?: string;
  task_id?: string;
  background?: boolean;
  export_path?: string;
  count_jpeg?: number;
  count?: number;
  count_raw?: number;
  count_graded_from_raw?: number;
  graded_from_raw_folder?: string;
  export_film_from_raw?: boolean;
};

/** POST `/api/export-images` with a pre-serialized JSON body. Caller parses / handles errors. */
export function postExportImages(body: string): Promise<Response> {
  return fetch(`${API_BASE}/api/export-images`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body,
  });
}

/** POST `/api/export-images/prewarm`: render exports into the server cache ahead of time (same body as export). */
export function prewarmExportImages(body: string): Promise<Response> {
  return fetch(`${API_BASE}/api/export-images/prewarm`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body,
  });
}

/** GET `/api/tasks/{taskId}` (Celery / background task status), uncached. */
export function fetchTaskStatus(taskId: string): Promise<Response> {
  return fetch(`${API_BASE}/api/tasks/${encodeURIComponent(taskId)}`, {
    cache: "no-store",
  });
}

/** POST `/api/tasks/analyze`; `qs` is the full query string including the leading `?`. */
export function postAnalyzeTask(qs: string): Promise<Response> {
  return fetch(`${API_BASE}/api/tasks/analyze${qs}`, { method: "POST" });
}
