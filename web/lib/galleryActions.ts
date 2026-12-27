/** Same-tab bus from the curation assistant to whichever page can show the result. */

const GALLERY_ACTION_EVENT = "luma:gallery-agent-action";
const OPEN_VIBE_PREVIEW_KEY = "luma.open_vibe_preview";

type GalleryAction = {
  /** ``search`` | ``reload_vibe`` | ``reload_curation`` | ``export_done`` */
  action: string;
  tool: string;
  metadata: Record<string, unknown>;
};

export function emitGalleryAction(action: string, tool: string, metadata: Record<string, unknown>): void {
  window.dispatchEvent(
    new CustomEvent<GalleryAction>(GALLERY_ACTION_EVENT, { detail: { action, tool, metadata } }),
  );
}

/** Subscribe; returns the unsubscribe function (use as an effect cleanup). */
export function onGalleryAction(handler: (detail: GalleryAction) => void): () => void {
  const listener = (ev: Event) => handler((ev as CustomEvent<GalleryAction>).detail);
  window.addEventListener(GALLERY_ACTION_EVENT, listener);
  return () => window.removeEventListener(GALLERY_ACTION_EVENT, listener);
}

/** Ask the next /gallery visit to open the graded vibe preview. */
export function requestVibePreviewOnGallery(): void {
  try {
    sessionStorage.setItem(OPEN_VIBE_PREVIEW_KEY, "1");
  } catch {
    /* ignore */
  }
}

export function vibePreviewRequested(): boolean {
  try {
    return sessionStorage.getItem(OPEN_VIBE_PREVIEW_KEY) === "1";
  } catch {
    return false;
  }
}

export function clearVibePreviewRequest(): void {
  try {
    sessionStorage.removeItem(OPEN_VIBE_PREVIEW_KEY);
  } catch {
    /* ignore */
  }
}
