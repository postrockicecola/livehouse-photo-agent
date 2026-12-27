import type { StudioStatusResponse } from "@/lib/studioApi";
import { getApiBase } from "@/lib/apiBase";

export const PIPELINE_DISPLAY_LABELS = ["PREPARE", "STAGE1", "STAGE2", "STAGE3", "WRITE"] as const;

export const PHOTOGRAPHY_WORKFLOW_LABELS = [
  "Imported",
  "Filtered",
  "AI Scored",
  "Picked",
  "Exported",
] as const;

export type PhotographyWorkflowNode = {
  label: string;
  count: number | null;
  state: "done" | "active" | "pending" | "failed";
};

/** Photography funnel for Workbench pipeline (API `workflow_stages` or derived from dev stages). */
export function buildPhotographyWorkflowViews(
  pipeline: StudioStatusResponse["pipeline"],
  events: StudioStatusResponse["events"],
  previewCount: number,
): PhotographyWorkflowNode[] {
  const api = pipeline.workflow_stages;
  if (api?.length) {
    return api.map((s) => ({
      label: s.label,
      count: s.count ?? null,
      state: s.state,
    }));
  }

  const dev = buildPipelineStageViews(pipeline, events, previewCount);
  const counts: (number | null)[] = [
    dev[0]?.count_out ?? dev[0]?.count_in ?? (previewCount > 0 ? previewCount : null),
    dev[1]?.count_out ?? null,
    dev[3]?.count_out ?? dev[2]?.count_out ?? null,
    dev[4]?.count_in ?? dev[3]?.count_out ?? null,
    dev[4]?.count_out ?? null,
  ];

  let hi = -1;
  if (pipeline.complete) hi = 4;
  else {
    const cur = pipeline.current_index;
    if (cur === 0) hi = 0;
    else if (cur === 1) hi = 1;
    else if (cur === 2 || cur === 3) hi = 2;
    else if (cur >= 4) hi = 3;
  }

  return PHOTOGRAPHY_WORKFLOW_LABELS.map((label, i) => {
    let state: PhotographyWorkflowNode["state"] = "pending";
    if (pipeline.complete) state = "done";
    else if (pipeline.failed && hi === i) state = "failed";
    else if (hi < 0) state = "pending";
    else if (i < hi) state = "done";
    else if (i === hi) state = "active";
    return { label, count: counts[i] ?? null, state };
  });
}

/** Recent-delivery subline: prefer imported → exported funnel, not a lone zero. */
export function formatDeliveryPhotos(
  exportedOrRow: number | { photos_exported?: number | null; photos_imported?: number | null },
): string {
  const row =
    typeof exportedOrRow === "number"
      ? { photos_exported: exportedOrRow, photos_imported: undefined }
      : exportedOrRow;
  const exported = Number(row.photos_exported ?? 0);
  const importedRaw = row.photos_imported;
  const imported =
    importedRaw != null && Number.isFinite(Number(importedRaw)) ? Number(importedRaw) : null;

  if (imported != null && imported > 0) {
    if (exported > 0 && exported !== imported) {
      return `${imported.toLocaleString("en-US")} imported · ${exported.toLocaleString("en-US")} exported`;
    }
    if (exported > 0) {
      return `${imported.toLocaleString("en-US")} photos`;
    }
    return `${imported.toLocaleString("en-US")} imported`;
  }
  if (exported > 0) return `${exported.toLocaleString("en-US")} exported`;
  if (exported === 0 && (imported == null || imported <= 0)) return "—";
  return "—";
}

export function sessionDateFromKey(sessionKey: string): string {
  if (sessionKey.length >= 10 && sessionKey[4] === "-" && sessionKey[7] === "-") {
    return sessionKey.slice(0, 10);
  }
  return sessionKey;
}

/** Prefer explicit ``session_date`` (showcase catalog); else parse folder key. */
export function sessionDisplayDate(row: {
  session_key: string;
  session_date?: string | null;
}): string {
  const explicit = row.session_date?.trim();
  if (explicit && explicit.length >= 10 && explicit[4] === "-" && explicit[7] === "-") {
    return explicit.slice(0, 10);
  }
  return sessionDateFromKey(row.session_key);
}

/** Hover line: ``Imported 2,357 · Filtered 1,820 · Scored 940 · Picked 120``. */
export function formatSessionFunnelLine(row: {
  funnel?: {
    imported?: number | null;
    filtered?: number | null;
    scored?: number | null;
    picked?: number | null;
    exported?: number | null;
  } | null;
  photos_ingested?: number | null;
  preview_count?: number | null;
}): string | null {
  const f = row.funnel;
  const imported =
    f?.imported ??
    (row.photos_ingested && row.photos_ingested > 0 ? row.photos_ingested : null) ??
    (row.preview_count && row.preview_count > 0 ? row.preview_count : null);
  if (imported == null || imported < 0) return null;

  const parts: string[] = [`Imported ${imported.toLocaleString("en-US")}`];
  const stages: Array<[string, number | null | undefined]> = [
    ["Filtered", f?.filtered],
    ["Scored", f?.scored],
    ["Picked", f?.picked],
    ["Exported", f?.exported],
  ];
  // Only append stages that actually diverge (audit present); otherwise one Imported is enough.
  const diverged = stages.some(([, n]) => n != null && n !== imported);
  if (diverged) {
    for (const [label, n] of stages) {
      if (n == null || n < 0) continue;
      parts.push(`${label} ${n.toLocaleString("en-US")}`);
    }
  }
  return parts.join(" · ");
}

export function formatElapsed(sec: number | null | undefined): string {
  if (sec == null || sec < 0) return "—";
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  if (m > 0) return `${m}m${s.toString().padStart(2, "0")}s`;
  return `${s}s`;
}

export function formatPhotosStat(n: number): string {
  if (n >= 1000) {
    const rounded = Math.floor(n / 1000) * 1000;
    return `${rounded.toLocaleString("en-US")}+`;
  }
  if (n >= 100) return `${Math.floor(n / 100) * 100}+`;
  return String(n);
}

/** Studio stats headline: exact count or rounded thousands with +. */
export function formatScaleStat(n: number, loading = false): string {
  if (loading) return "…";
  if (n <= 0) return "0";
  return formatPhotosStat(n);
}

export function formatStatSessions(n: number, loading = false): string {
  if (loading) return "…";
  return n.toLocaleString("en-US");
}

/** Showcase hero: rounded tens with + for session scale (e.g. 52 → 50+). */
export function formatShowcaseSessions(n: number, loading = false): string {
  if (loading) return "…";
  if (n <= 0) return "0";
  if (n >= 1000) return formatPhotosStat(n);
  if (n >= 50) return `${Math.floor(n / 10) * 10}+`;
  if (n >= 10) return `${Math.floor(n / 5) * 5}+`;
  return String(n);
}

/** True when the cover is a bundled static asset under ``public/`` (Vercel showcase). */
export function isStaticStudioCoverPath(path: string): boolean {
  return path.startsWith("/showcase/") || path.startsWith("/demo/");
}

/**
 * Cover URL for studio list / hero.
 * - Showcase covers: ``/showcase/covers/session-NN.jpg`` (static, EXIF-stripped).
 * - Local archive: proxied via ``/image?path=…`` (FastAPI / Next route).
 */
export function buildStudioCoverUrl(coverPathQuoted: string | undefined, maxSide = 160): string | null {
  const pq = coverPathQuoted?.trim();
  if (!pq) return null;
  // Bundled public assets — skip the image proxy so Vercel does not hash them to /demo/.
  if (isStaticStudioCoverPath(pq)) return pq;
  const base = getApiBase();
  return `${base}/image?path=${pq}&max_side=${maxSide}`;
}

type StageStat = {
  label: string;
  state: "done" | "active" | "pending" | "failed";
  count_in?: number | null;
  count_out?: number | null;
  duration_sec?: number | null;
};

export function buildPipelineStageViews(
  pipeline: StudioStatusResponse["pipeline"],
  events: StudioStatusResponse["events"],
  previewCount: number,
): StageStat[] {
  const apiStages = pipeline.stages;
  if (apiStages?.length) {
    return apiStages.map((s) => ({
      label: s.label,
      state: s.state,
      count_in: s.count_in,
      count_out: s.count_out,
      duration_sec: s.duration_sec,
    }));
  }
  return buildPipelineStageStatsFallback(pipeline, events, previewCount);
}

function buildPipelineStageStatsFallback(
  pipeline: StudioStatusResponse["pipeline"],
  events: StudioStatusResponse["events"],
  previewCount: number,
): StageStat[] {
  const labels = pipeline.labels?.length ? pipeline.labels : [...PIPELINE_DISPLAY_LABELS];
  const cur = pipeline.current_index;
  const legacy = buildPipelineStageStatsLegacy(events, previewCount);

  return labels.map((label, i) => {
    let state: StageStat["state"] = "pending";
    if (pipeline.complete) state = "done";
    else if (pipeline.failed && cur === i) state = "failed";
    else if (cur >= 0 && i < cur) state = "done";
    else if (cur === i) state = "active";

    const leg = legacy[i];
    let count_in: number | null = null;
    let count_out: number | null = null;
    if (i === 0) {
      count_out = previewCount > 0 ? previewCount : leg?.images ?? null;
      count_in = count_out;
    } else if (i === 4) {
      count_out = leg?.images ?? null;
    } else {
      count_out = leg?.images ?? null;
    }

    return {
      label,
      state,
      count_in,
      count_out,
      duration_sec: leg?.durationSec ?? null,
    };
  });
}

type LegacyStageStat = { images?: number; durationSec?: number };

function parseEventPayload(raw: unknown): Record<string, unknown> {
  if (!raw) return {};
  if (typeof raw === "object" && !Array.isArray(raw)) return raw as Record<string, unknown>;
  if (typeof raw === "string") {
    try {
      const v = JSON.parse(raw) as unknown;
      return typeof v === "object" && v && !Array.isArray(v) ? (v as Record<string, unknown>) : {};
    } catch {
      return {};
    }
  }
  return {};
}

const STAGE_NAME_TO_INDEX: Record<string, number> = {
  PREPARE_INPUT: 0,
  STAGE1_FILTER: 1,
  STAGE2_FAST_SCORE: 2,
  STAGE3_VLM: 3,
  WRITE_ARTIFACT: 4,
};

function buildPipelineStageStatsLegacy(
  events: StudioStatusResponse["events"],
  previewCount: number,
): LegacyStageStat[] {
  const stats: LegacyStageStat[] = PIPELINE_DISPLAY_LABELS.map(() => ({}));
  if (previewCount > 0) stats[0].images = previewCount;

  let stageStart: Record<number, number> = {};
  for (const ev of events) {
    const ts = ev.created_at ?? null;
    const payload = parseEventPayload(ev.payload_json);
    const stageName = String(payload.stage_name ?? "").trim();
    const idx = STAGE_NAME_TO_INDEX[stageName];
    if (idx != null && ts != null) {
      if (stageStart[idx] == null) stageStart[idx] = ts;
      const images =
        num(payload.images_processed) ??
        num(payload.image_count) ??
        num(payload.images_entering_stage3) ??
        num(payload.after);
      if (images != null) stats[idx].images = images;
    }
    const msg = String(ev.message ?? "");
    for (const [name, i] of Object.entries(STAGE_NAME_TO_INDEX)) {
      if (msg.includes(name) && ts != null) {
        if (stageStart[i] == null) stageStart[i] = ts;
      }
    }
  }

  const ordered = events
    .filter((e) => e.created_at != null)
    .slice()
    .sort((a, b) => (a.created_at ?? 0) - (b.created_at ?? 0));

  for (let i = 0; i < PIPELINE_DISPLAY_LABELS.length; i++) {
    const start = stageStart[i];
    if (start == null) continue;
    const nextStart = Object.entries(stageStart)
      .map(([k, v]) => ({ idx: Number(k), ts: v }))
      .filter((x) => x.idx > i && x.ts > start)
      .sort((a, b) => a.ts - b.ts)[0]?.ts;
    const end =
      nextStart ??
      ordered.filter((e) => (e.created_at ?? 0) > start).slice(-1)[0]?.created_at ??
      start;
    if (end > start) stats[i].durationSec = end - start;
  }

  return stats;
}

function num(v: unknown): number | undefined {
  if (typeof v === "number" && Number.isFinite(v)) return v;
  if (typeof v === "string" && v.trim()) {
    const n = Number(v);
    if (Number.isFinite(n)) return n;
  }
  return undefined;
}

export function jobStatusLabel(status: string | undefined, running: boolean): string {
  if (running) return "RUNNING";
  const s = String(status ?? "").trim();
  if (!s) return "IDLE";
  return s;
}
