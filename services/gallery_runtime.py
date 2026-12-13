"""Active gallery session resolution (shared by API routes, Celery tasks and agent skills).

Owns the startup ``BASE_DIR``, the active-Previews discovery (``latest_session.json`` pointer,
``LIVEHOUSE_GALLERY_PREVIEWS_DIR`` override), its hot-path caches, and the allowlisted roots
used to resolve ``path=`` query params. Moved out of ``api.gallery_routes`` so non-HTTP callers
do not import the route module.
"""
from __future__ import annotations

import os
import threading
import time
from functools import lru_cache
from pathlib import Path

from services.path_service import PathResolver
from utils.image_formats import SUPPORTED_IMAGE_SUFFIXES

BASE_DIR = os.getcwd()

_gallery_active_dir_cache: tuple[tuple[str, float, float, float], str] | None = None

_gallery_runtime_ttl_cache: tuple[float, str] | None = None

_gallery_runtime_cache_lock = threading.Lock()




def _mtime(path: str) -> float:
    try:
        return float(os.path.getmtime(path))
    except OSError:
        return -1.0


def analysis_results_has_entries(dir_path: str) -> bool:
    """Cheap true if ``analysis_results.json`` looks like a non-empty JSON array (first 64 KiB)."""
    p = os.path.join(dir_path, "analysis_results.json")
    if not os.path.isfile(p):
        return False
    try:
        if os.path.getsize(p) < 4:
            return False
        with open(p, "r", encoding="utf-8") as f:
            head = f.read(65536).lstrip()
    except OSError:
        return False
    if not head.startswith("["):
        return True
    inner = head[1:].lstrip()
    if not inner:
        return False
    return not inner.startswith("]")


def previews_dir_has_images(dir_path: str, *, limit: int = 32) -> bool:
    """True if Previews (or classified subfolders) contain a supported image."""
    root = Path(dir_path)
    if not root.is_dir():
        return False
    checked = 0
    try:
        for child in root.iterdir():
            if checked >= limit:
                break
            checked += 1
            if (
                child.is_file()
                and child.suffix.lower() in SUPPORTED_IMAGE_SUFFIXES
                and not child.name.startswith("._")
            ):
                return True
            if child.is_dir() and child.name.startswith(("AI_", "best", "keep", "trash")):
                try:
                    for f in child.iterdir():
                        if (
                            f.is_file()
                            and f.suffix.lower() in SUPPORTED_IMAGE_SUFFIXES
                            and not f.name.startswith("._")
                        ):
                            return True
                except OSError:
                    continue
    except OSError:
        return False
    return False


def configure_base_dir(base_dir: str) -> None:
    global BASE_DIR
    with _gallery_runtime_cache_lock:
        BASE_DIR = base_dir
        _clear_cache_unlocked()


def _clear_cache_unlocked() -> None:
    global _gallery_active_dir_cache, _gallery_runtime_ttl_cache
    _gallery_active_dir_cache = None
    _gallery_runtime_ttl_cache = None


def clear_cache() -> None:
    with _gallery_runtime_cache_lock:
        _clear_cache_unlocked()


def resolve_runtime_base_dir() -> str:
    """Resolve active Previews directory for JSON + ``/image``.

    **Override:** set env ``LIVEHOUSE_GALLERY_PREVIEWS_DIR`` to an absolute Previews path to
    force Lab/API to that folder (ignores ``latest_session.json`` logic below).

    Otherwise: prefer ``latest_session.json`` → ``previews_dir`` when that folder has
    previews on disk *or* analysis rows — including mid-job sessions that have not
    written ``analysis_results.json`` yet. Only fall back to ``BASE_DIR`` when the
    pointer session is empty/missing while ``BASE_DIR`` still has content.
    """
    global _gallery_active_dir_cache
    override = (os.environ.get("LIVEHOUSE_GALLERY_PREVIEWS_DIR") or "").strip()
    if override:
        forced = str(Path(override).expanduser().resolve())
        if os.path.isdir(forced):
            return forced

    base = str(Path(BASE_DIR).expanduser().resolve())
    try:
        from utils.runtime_session import read_newest_latest_session_pointer

        hit = read_newest_latest_session_pointer(base_dir=base)
        if hit is not None:
            refp, ref = hit
            cand = str(Path(ref.get("previews_dir", "")).expanduser().resolve())
            if cand and os.path.isdir(cand):
                cand_json = os.path.join(cand, "analysis_results.json")
                base_json = os.path.join(base, "analysis_results.json")
                # Include a cheap dir mtime so newly landed Previews mid-job invalidate cache.
                try:
                    cand_dir_mtime = float(os.path.getmtime(cand))
                except OSError:
                    cand_dir_mtime = -1.0
                cache_key = (
                    str(refp.resolve()),
                    _mtime(str(refp)),
                    _mtime(cand_json),
                    _mtime(base_json),
                    cand_dir_mtime,
                )
                if _gallery_active_dir_cache and _gallery_active_dir_cache[0] == cache_key:
                    return _gallery_active_dir_cache[1]

                cand_ok = analysis_results_has_entries(cand) or previews_dir_has_images(cand)
                base_ok = analysis_results_has_entries(base) or (
                    base != cand and previews_dir_has_images(base)
                )
                # Prefer the active/latest session whenever it has anything to show —
                # do not hide a running job behind an older BASE_DIR that already has JSON.
                if cand_ok:
                    resolved = cand
                elif base_ok:
                    resolved = base
                else:
                    resolved = cand

                _gallery_active_dir_cache = (cache_key, resolved)
                return resolved
    except Exception:
        import logging

        logging.getLogger(__name__).exception("gallery runtime base dir resolve failed; using BASE_DIR")
    return base


def runtime_base_dir() -> str:
    """Thread-safe hot-path cache around active-session discovery.

    A Gallery page can issue dozens of image requests at once. Without this guard every
    request scans runtime pointers and opens SQLite, exhausting Uvicorn concurrency while
    SQLite serializes connection open/close.
    """
    global _gallery_runtime_ttl_cache
    now = time.monotonic()
    cached = _gallery_runtime_ttl_cache
    if cached is not None and now - cached[0] < 1.0 and os.path.isdir(cached[1]):
        return cached[1]
    with _gallery_runtime_cache_lock:
        now = time.monotonic()
        cached = _gallery_runtime_ttl_cache
        if cached is not None and now - cached[0] < 1.0 and os.path.isdir(cached[1]):
            return cached[1]
        resolved = resolve_runtime_base_dir()
        _gallery_runtime_ttl_cache = (now, resolved)
        return resolved


@lru_cache(maxsize=8)
def path_resolver(base_dir: str) -> PathResolver:
    return PathResolver(Path(base_dir))


def gallery_path_roots() -> list[Path]:
    """Allowlisted roots for ``/image`` and similar path query params."""
    roots: list[Path] = []
    seen: set[str] = set()

    def add(p: Path) -> None:
        try:
            r = p.resolve(strict=False)
        except OSError:
            return
        k = str(r)
        if k not in seen:
            seen.add(k)
            roots.append(r)

    base = Path(BASE_DIR)
    runtime = Path(runtime_base_dir())
    add(base)
    add(runtime)
    add(base.parent)
    add(runtime.parent)
    try:
        resolver = path_resolver(str(runtime))
        session_dir, raw_hint = resolver.session_and_raw_hint()
        add(session_dir)
        if raw_hint is not None:
            add(Path(raw_hint))
        add(session_dir / "film_results")
        add(base.parent / "film_results")
        add(runtime.parent / "exported_images")
        add(base.parent / "exported_images")
    except Exception:
        import logging

        logging.getLogger(__name__).debug("gallery path roots: PathResolver expand failed", exc_info=True)
    return roots


def resolve_gallery_image_path(path_query: str) -> Path | None:
    """Resolve ``path=`` to a real file **inside** gallery/session/RAW allowlisted roots."""
    from utils.http_security import path_is_under_roots

    raw = (path_query or "").strip()
    if not raw:
        return None
    try:
        first = Path(raw).expanduser()
    except OSError:
        return None

    roots = gallery_path_roots()
    trials: list[Path] = []
    if first.is_absolute():
        try:
            trials.append(first.resolve(strict=False))
        except OSError:
            pass

    for base in roots:
        try:
            trials.append((base / raw).resolve(strict=False))
            trials.append((base / raw.lstrip("./")).resolve(strict=False))
        except OSError:
            continue

    seen: set[str] = set()
    for cand in trials:
        try:
            key = str(cand)
            if key in seen:
                continue
            seen.add(key)
            if not cand.is_file():
                continue
            resolved = cand.resolve()
            if path_is_under_roots(resolved, roots):
                return resolved
        except OSError:
            continue
    return None


def base_dir() -> str:
    """Startup Previews directory configured by ``gallery_server`` (fallback when no active session)."""
    return BASE_DIR


def invalidate_active_dir_cache() -> None:
    """Drop the pointer-based active-dir cache (e.g. after writing session vibe / latest_session)."""
    global _gallery_active_dir_cache
    _gallery_active_dir_cache = None
