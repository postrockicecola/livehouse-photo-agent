/** Pure readers for assistant tool calls, plus the actions their buttons trigger. */
import type { AgentToolCall } from "@/components/agent/agentChat";
import type { ShowcasePreviewItem } from "@/components/agent/ShowcasePreviewModal";
import { emitGalleryAction } from "@/lib/galleryActions";
import { fetchSessionVibe, saveSessionVibe, type SessionVibeState } from "@/lib/sessionVibe";

export type ShowcasePreview = {
  items: ShowcasePreviewItem[];
  variant: "agent" | "vibe";
  filmLabel?: string;
  gradeClass?: string;
};

export type OpenShowcaseFn = (preview: ShowcasePreview) => void;

type Metadata = Record<string, unknown>;
type CallVibe = Partial<SessionVibeState> & { grade_class?: string };

export function stringList(value: unknown): string[] {
  return Array.isArray(value) ? value.map((v) => String(v || "").trim()).filter(Boolean) : [];
}

function baseName(path: string): string {
  return path.split("/").pop() || path;
}

function uiAction(call: AgentToolCall): string {
  return String(call.metadata?.ui_action || "");
}

export function callFiles(call: AgentToolCall): string[] {
  return stringList(call.metadata?.files);
}

function callScores(call: AgentToolCall): Record<string, number> {
  const scores = call.metadata?.scores;
  return scores && typeof scores === "object" ? (scores as Record<string, number>) : {};
}

function callVibe(call: AgentToolCall): CallVibe | null {
  const sv = call.metadata?.session_vibe;
  return sv && typeof sv === "object" ? (sv as CallVibe) : null;
}

export function isSearchCall(call: AgentToolCall): boolean {
  return call.ok && call.tool === "gallery_search" && uiAction(call) === "search";
}

/** A search that returned photos, so 「打开预览」 has something to show. */
export function isSearchPreviewCall(call: AgentToolCall): boolean {
  return isSearchCall(call) && callFiles(call).length > 0;
}

export function appliedFilmVibe(call: AgentToolCall): boolean {
  return call.ok && uiAction(call) === "reload_vibe" && Boolean(callVibe(call)?.film_variant);
}

/** A film look was applied, so 「打开风格预览」 has something to show. */
export function isVibePreviewCall(call: AgentToolCall): boolean {
  if (!call.ok) return false;
  const reloads = uiAction(call) === "reload_vibe";
  // Cleared vibe — no preview CTA.
  if (reloads && call.metadata?.session_vibe == null) return false;
  const filmTool = call.tool === "apply_film_vibe" || call.tool === "recommend_film_for_photo";
  // Without a film variant the skill still ran: the session vibe is fetched on click.
  return callVibe(call)?.film_variant ? reloads || filmTool : reloads && filmTool;
}

/** Unique basenames from search/select results (the preview pool a vibe can inherit). */
function filesFromToolCalls(calls: AgentToolCall[]): string[] {
  const names = calls
    .filter((c) => c.ok)
    .flatMap((c) => stringList(c.metadata?.files ?? c.metadata?.selected_keys));
  return Array.from(new Set(names));
}

/** Metadata narrowed to the one photo the call was about, when it was about one. */
export function vibePreviewMetadata(call: AgentToolCall): Metadata {
  const meta: Metadata = { ...call.metadata };
  const focus = String(call.args?.focus_file || call.args?.file || meta.focus_file || "").trim();
  if (!focus) return meta;
  meta.files = [focus];
  meta.focus_file = focus;
  if (Array.isArray(meta.paths)) {
    meta.paths = stringList(meta.paths).filter((path) => baseName(path) === focus);
  }
  return meta;
}

function inheritTurnFiles(meta: Metadata, turnCalls: AgentToolCall[]): void {
  if (Array.isArray(meta.files) && meta.files.length > 0) return;
  const turnFiles = filesFromToolCalls(turnCalls);
  if (turnFiles.length > 0) meta.files = turnFiles;
}

/** Static Showcase photos of a call (empty for a real session). */
export function showcaseItems(call: AgentToolCall): ShowcasePreviewItem[] {
  const metadata = isVibePreviewCall(call) ? vibePreviewMetadata(call) : (call.metadata ?? {});
  const files = Array.isArray(metadata.files) ? metadata.files.map((f) => String(f || "").trim()) : [];
  const scores = callScores(call);
  return stringList(metadata.paths)
    .filter((p) => p.startsWith("/showcase/") || p.startsWith("/demo/"))
    .map((path, i) => {
      const file = files[i] || baseName(path);
      return { path, file, score: scores[file] };
    });
}

export function showcasePreview(call: AgentToolCall, items = showcaseItems(call)): ShowcasePreview {
  if (!isVibePreviewCall(call)) return { items, variant: "agent" };
  const sv = callVibe(call);
  return { items, variant: "vibe", filmLabel: sv?.label_zh, gradeClass: sv?.grade_class };
}

export function openSearchPreview(call: AgentToolCall, openShowcase: OpenShowcaseFn): void {
  const preview = showcasePreview(call);
  if (preview.items.length) openShowcase(preview);
  else emitGalleryAction("search", call.tool, call.metadata ?? {});
}

/**
 * Open the graded preview of a vibe call, borrowing photos from the rest of its turn.
 * False when the call does not say which film was applied (see ``openSessionVibePreview``).
 */
export function openVibePreview(
  call: AgentToolCall,
  turnCalls: AgentToolCall[],
  openShowcase: OpenShowcaseFn,
): boolean {
  const searchCall = turnCalls.find(isSearchPreviewCall);
  const ownItems = showcaseItems(call);
  const items = ownItems.length || !searchCall ? ownItems : showcaseItems(searchCall);
  if (items.length) {
    openShowcase(showcasePreview(call, items));
    return true;
  }
  if (!callVibe(call)?.film_variant) return false;
  const meta = vibePreviewMetadata(call);
  inheritTurnFiles(meta, turnCalls);
  emitGalleryAction("reload_vibe", call.tool, meta);
  return true;
}

/** Tell the Gallery page to refresh or preview after the assistant's write skills. */
export function emitToolCallActions(
  calls: AgentToolCall[],
  turnCalls: AgentToolCall[],
  focusFile?: string,
): void {
  for (const call of calls) {
    const action = uiAction(call);
    if (!call.ok || !action) continue;
    const meta: Metadata = { ...call.metadata };
    if (action === "reload_vibe") {
      if (focusFile) {
        // The photo open when this message was sent is the strongest preview scope.
        // Do not let stale curation/tool metadata expand a focused edit to many photos.
        meta.files = [focusFile];
        meta.focus_file = focusFile;
      } else {
        inheritTurnFiles(meta, turnCalls);
      }
    }
    emitGalleryAction(action, call.tool, meta);
  }
}

/**
 * Preview the vibe saved for the session. The model often claims success without calling
 * ``apply_film_vibe``, so with nothing saved yet the user's own words are applied first.
 * Resolves to an error message, or null when the preview was opened.
 */
export async function openSessionVibePreview(apiBase: string, fallbackPrompt?: string): Promise<string | null> {
  try {
    let sv = (await fetchSessionVibe(apiBase)).session_vibe;
    const prompt = fallbackPrompt?.trim();
    if (!sv?.film_variant && prompt) sv = (await saveSessionVibe(apiBase, prompt)).session_vibe;
    if (!sv?.film_variant) return "未能解析风格，请换个说法再试（如：复古胶片 / 黑白纪实）";
    emitGalleryAction("reload_vibe", "apply_film_vibe", { ui_action: "reload_vibe", session_vibe: sv, files: [] });
    return null;
  } catch {
    return "打开失败，请稍后重试";
  }
}
