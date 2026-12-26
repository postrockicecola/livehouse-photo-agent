"""Gallery API routes and related service glue code.

**Main path:** REST for ``analysis_results.json``, ``/image``, export, ``/api/gallery/results``,
``POST /api/tasks/analyze`` (creates ``jobs`` row + ``tasks.run_job``), ``POST /api/ingest/check_new_images``
(SD hook → ``tasks.process_brain_ingested``).

Prefer ``/api/tasks/analyze`` or ``create_analyze_path_job`` + ``send_task("tasks.run_job", ...)``.
"""
from __future__ import annotations

import os
import threading
from functools import lru_cache
from pathlib import Path
from typing import Any

from celery_app import BROKER_URL as _CELERY_BROKER
from celery_app import RESULT_BACKEND as _CELERY_BACKEND
from celery_app import celery_app as celery_client
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from services.gallery_film_prewarm import (
    enqueue_gallery_cinestill_prewarm,
    try_enqueue_gallery_cinestill_prewarm,
)
from services.film_render_service import (
    AUTOMATED_VARIANT_ID,
    FILM_VARIANT_IDS,
    path_allowed_for_film_render,
    render_film_to_cache,
)
from services.edit_adjustments import EditAdjustments, parse_edit_adjustments_response
from services.image_service import ImageService
from services.jpeg_exif_orientation import rotation_needed_for_pixels
from services import gallery_runtime
from services.gallery_runtime import configure_base_dir as configure_gallery_routes
from services.gallery_runtime import gallery_path_roots as _gallery_path_roots
from services.gallery_runtime import path_resolver as _path_resolver
from services.gallery_runtime import resolve_gallery_image_path as _resolve_gallery_image_path
from services.gallery_runtime import runtime_base_dir as _runtime_base_dir
from services.export_service import ExportImageSpec, ExportRequest
from services.export_service import _export_specs_list
from services.export_service import export_images_impl as _export_images_impl
from services.result_service import (
    gallery_results_revision,
    load_gallery_page,
    read_orientation_degrees_from_raw,
)
from utils.http_security import require_ops_auth
from utils.luma_brain import brain_connect

router = APIRouter()

SERVER_BUILD = "orientation-debug-v2"
_FILM_RENDER_SLOTS = threading.BoundedSemaphore(
    max(1, int(os.getenv("LIVEHOUSE_API_FILM_RENDER_SLOTS", "2")))
)
_EMBEDDING_SLOTS = threading.BoundedSemaphore(
    max(1, int(os.getenv("LIVEHOUSE_API_EMBEDDING_SLOTS", "1")))
)

# ``_runtime_base_dir`` is hot; cache until session ref or results JSON mtimes change.
def _activate_analysis_directory(base_dir: str) -> None:
    from utils.runtime_session import write_latest_session_pointer

    if write_latest_session_pointer(base_dir) is None:
        raise HTTPException(status_code=500, detail="failed to activate analysis directory")
    configure_gallery_routes(base_dir)


def _embedding_capacity():
    if not _EMBEDDING_SLOTS.acquire(blocking=False):
        raise HTTPException(
            status_code=429,
            detail="embedding capacity exhausted",
            headers={"Retry-After": "5"},
        )
    try:
        yield
    finally:
        _EMBEDDING_SLOTS.release()


class VibeResolveRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    prompt: str = ""


class VibeSessionPutRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    prompt: str = ""
    clear: bool = False


class CurationFeedbackEntryModel(BaseModel):
    model_config = ConfigDict(extra="ignore")

    verdict: str
    like_reasons: list[str] = Field(default_factory=list)
    reject_reasons: list[str] = Field(default_factory=list)
    note: str = ""


class GalleryCurationPutRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    selected_keys: list[str] = Field(default_factory=list)
    feedback_by_key: dict[str, CurationFeedbackEntryModel] | dict[str, dict] = Field(default_factory=dict)
    export_by_file: dict[str, ExportImageSpec] | dict[str, dict] = Field(default_factory=dict)
    clear: bool = False


class PairwisePreferenceEntryModel(BaseModel):
    model_config = ConfigDict(extra="ignore")

    winner_key: str
    loser_key: str
    group_id: str | None = None
    reason_tags: list[str] = Field(default_factory=list)
    created_unix: int | None = None
    source: str = "unknown"


class PairwisePreferencesPostRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    entries: list[PairwisePreferenceEntryModel] = Field(default_factory=list)
    replace_same_pair_in_group: bool = False
    clear: bool = False


def _curation_api_payload(data: dict[str, Any] | None) -> dict[str, Any] | None:
    from utils.gallery_curation import normalize_gallery_curation

    if not data:
        return None
    norm = normalize_gallery_curation(data)
    return {
        "version": norm.get("version"),
        "selected_keys": list(norm.get("selected_keys") or []),
        "feedback_by_key": dict(norm.get("feedback_by_key") or {}),
        "export_by_file": dict(norm.get("export_by_file") or {}),
        "updated_unix": norm.get("updated_unix"),
    }


def _gallery_analysis_state(previews_dir: str) -> tuple[bool, int | None, str | None]:
    """Report executing work separately from jobs still waiting for a worker."""
    from utils.studio_sessions import (
        RUNNABLE_ANALYZE_STATUSES,
        find_brain_session_id,
        find_runnable_analyze_job_id,
    )

    conn = None
    waiting_job = (False, None, None)
    executing = {"CLAIMED", "PREPROCESSING", "INFERENCING", "POSTPROCESSING"}
    try:
        conn = brain_connect()
        session_id = find_brain_session_id(conn, previews_dir)
        job_id = find_runnable_analyze_job_id(
            conn,
            previews_dir=previews_dir,
            brain_session_id=session_id,
        )
        if job_id is not None:
            row = conn.execute("SELECT status FROM jobs WHERE id = ?", (job_id,)).fetchone()
            status = str(row["status"]) if row is not None else None
            if status in executing:
                return True, job_id, status
            waiting_job = (False, job_id, status)

        # Staged pipelines use one PIPELINE_STAGE row per step. Prefer an
        # executing stage over its queued successors.
        if session_id is not None:
            placeholders = ",".join("?" * len(RUNNABLE_ANALYZE_STATUSES))
            row = conn.execute(
                f"""
                SELECT id, status
                FROM jobs
                WHERE session_id = ?
                  AND job_type = 'PIPELINE_STAGE'
                  AND status IN ({placeholders})
                ORDER BY CASE WHEN status IN ('QUEUED', 'FAILED_RETRYABLE') THEN 1 ELSE 0 END,
                         COALESCE(stage_order, 0) ASC, id ASC
                LIMIT 1
                """,
                (session_id, *RUNNABLE_ANALYZE_STATUSES),
            ).fetchone()
            if row is not None:
                status = str(row["status"])
                return status in executing, int(row["id"]), status
    except Exception:
        import logging

        logging.getLogger(__name__).debug(
            "gallery analysis state lookup failed previews_dir=%s",
            previews_dir,
            exc_info=True,
        )
    finally:
        if conn is not None:
            conn.close()
    return waiting_job


_lab_url = os.getenv("LIVEHOUSE_LAB_URL", "http://127.0.0.1:3000").rstrip("/")


@router.get("/analysis_results.json")
def serve_analysis_results_json():
    """Expose ``analysis_results.json`` for static poll-based clients (same dir as runtime gallery)."""
    path = os.path.join(_runtime_base_dir(), "analysis_results.json")
    if not os.path.isfile(path):
        return JSONResponse(content=[])
    headers = {"Cache-Control": "no-store"}
    return FileResponse(path, media_type="application/json", headers=headers)


@router.get("/", response_class=HTMLResponse)
def index() -> str:
    """Minimal landing page; browse UI lives on Next Lab (override with LIVEHOUSE_LAB_URL)."""
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Livehouse Gallery API</title>
  <style>
    body {{ font-family: system-ui,sans-serif; background:#111; color:#e5e5e5; padding:2rem; max-width:36rem; line-height:1.5; }}
    a {{ color:#6ee7b7; }}
    .muted {{ color:#a3a3a3; font-size:.9rem; margin-top:1.25rem; }}
  </style>
</head>
<body>
  <p>相册浏览请使用 Next <strong>Live Lab</strong>：<a href="{_lab_url}/">{_lab_url}/</a></p>
  <p class="muted">本端口提供 REST API 与图片服务 · <a href="/docs">OpenAPI /docs</a> · <a href="/healthz">healthz</a></p>
  <p class="muted">分类静态页仍可通过 <code>/best/gallery.html</code> 等路径访问（若已生成）。</p>
</body>
</html>
"""


@lru_cache(maxsize=8192)
def _auto_capture_rotation(path_abs: str) -> int:
    """Capture rotation (deg) for an EXIF-stripped preview, cached per absolute path.

    Orientation is immutable per file, so caching is safe and keeps ``/image`` cheap even
    on cache hits. Returns 0 for EXIF-carrying JPEGs (``exif_transpose`` handles those).
    """
    from services.jpeg_exif_orientation import resolve_capture_rotation_degrees

    try:
        return int(resolve_capture_rotation_degrees(path_abs))
    except Exception:  # noqa: BLE001 - orientation is best-effort; never block image serving
        return 0


@router.get("/image")
def get_image(
    path: str = Query(...),
    rotate: int = Query(0),
    max_side: int = Query(1200, ge=256, le=4096),
    ev: float = Query(
        0.0,
        ge=0.0,
        le=8.0,
        description="Optional display EV lift (2**ev). Used for underexposure-salvage "
        "normalized gallery thumbs; 0 = original pixels.",
    ),
    auto_orient: int = Query(
        1,
        description="When 1 and no explicit rotate is given, auto-upright EXIF-stripped previews "
        "from the RAW sibling's orientation. Pass 0 to serve as-is.",
    ),
):
    img_path_resolved = _resolve_gallery_image_path(path)
    if img_path_resolved is None:
        raise HTTPException(status_code=404, detail="image not found")
    img_path_abs = str(img_path_resolved)
    # Centralized orientation: if the caller didn't pass a rotation, resolve the capture
    # rotation here so *every* consumer (gallery, agent panels, RLHF, …) gets upright pixels
    # without each call site needing to know about EXIF/RAW orientation.
    eff_rotate = rotate
    if rotate == 0 and auto_orient:
        eff_rotate = _auto_capture_rotation(img_path_abs)
    eff_rotate = rotation_needed_for_pixels(img_path_abs, eff_rotate)
    image_service = ImageService(Path(_runtime_base_dir()))
    cached = image_service.build_cached_image(
        Path(img_path_abs), rotate=eff_rotate, max_side=max_side, ev=ev
    )
    if cached and cached.exists():
        return FileResponse(
            str(cached),
            media_type="image/jpeg",
            headers=ImageService.CACHE_HEADERS,
        )
    # Cache write can fail (permissions / full disk). Still apply EXIF + rotate like cache path,
    # otherwise raw FileResponse ignores ``rotate`` and browsers may disagree with EXIF → wrong orientation.
    blob = image_service.encode_display_thumbnail(
        Path(img_path_abs), rotate=eff_rotate, max_side=max_side, ev=ev
    )
    if blob is not None:
        return Response(
            content=blob,
            media_type="image/jpeg",
            headers={"Cache-Control": "public, max-age=120"},
        )
    return FileResponse(img_path_abs, media_type="image/jpeg")


@router.get("/api/lab/film-render")
def get_film_render(
    path: str = Query(..., description="Absolute path to source image (JPEG preview or RAW)"),
    variant: str = Query(..., description="film_livehouse | film_cinestill_800t | …"),
    rotate: int = Query(0),
    max_side: int = Query(2200, ge=256, le=4096),
    intensity: float = Query(
        1.0,
        ge=0.0,
        le=1.75,
        description="Grade strength vs source (1.0 = full preset; >1 overshoots).",
    ),
    optical: str | None = Query(
        None,
        description='Optional JSON optical overrides, e.g. {"flow":22,"wear":12,"flow_angle":-15}',
    ),
    adjust: str | None = Query(
        None,
        description='Automated grade params (variant=film_automated), e.g. {"exposure":0.7,"shadows":20}',
    ),
):
    """Run ``op_kernel`` film kernel on demand (cached under ``Previews/runtime/film_render_cache``)."""
    from services.optical_params import parse_optical_p1

    base_dir = _runtime_base_dir()
    resolver = _path_resolver(base_dir)
    src_resolved = _resolve_gallery_image_path(path)
    if src_resolved is None:
        raise HTTPException(status_code=404, detail="image not found") from None
    src_abs = src_resolved
    if variant not in FILM_VARIANT_IDS and variant != AUTOMATED_VARIANT_ID:
        raise HTTPException(status_code=400, detail="unknown variant")
    if not path_allowed_for_film_render(src_abs, resolver):
        raise HTTPException(status_code=403, detail="path not allowed")

    adjustments: EditAdjustments | None = None
    if variant == AUTOMATED_VARIANT_ID and adjust:
        adjustments = parse_edit_adjustments_response(adjust)

    from services.optical_params import parse_optical_console

    optical_p1 = None
    if optical is not None:
        try:
            optical_p1 = parse_optical_console(optical)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e

    from utils.runtime_paths import runtime_dir

    cache_root = runtime_dir(base_dir, create=True) / "film_render_cache"
    # Bust disk cache when a variant's grade changes (same variant id, new look).
    if variant == "film_default":
        lab_film_cache_extra = "defaultFilm5"
    elif variant == "film_cold_v2":
        lab_film_cache_extra = "warmOrange7"
    elif variant == "film_cold_v4":
        lab_film_cache_extra = "cinemaClassic3"
    elif variant == "film_black_mist":
        lab_film_cache_extra = "blackMist2"
    elif variant == "film_ricoh_gr":
        lab_film_cache_extra = "ricohGrPositive1"
    elif variant == "film_livehouse":
        lab_film_cache_extra = "livehouseClarity6"
    elif variant == "film_wong_kar_wai":
        lab_film_cache_extra = "wongKarWai1"
    elif variant == "film_retro_literary_portrait":
        lab_film_cache_extra = "retroLiteraryPortrait1"
    elif variant == AUTOMATED_VARIANT_ID:
        lab_film_cache_extra = "automatedGradeV1"
    else:
        lab_film_cache_extra = "displayReady1"
    # Match /image orientation semantics. Extracted preview JPEGs often have
    # Orientation=1 even when the sibling RAW says the capture is portrait.
    # The film renderer writes fresh JPEG pixels, so it must receive that RAW
    # fallback rotation instead of relying on browser EXIF handling.
    eff_rotate = rotate
    if rotate == 0:
        eff_rotate = _auto_capture_rotation(str(src_abs))
    eff_rotate = rotation_needed_for_pixels(src_abs, eff_rotate)
    if not _FILM_RENDER_SLOTS.acquire(blocking=False):
        raise HTTPException(
            status_code=429,
            detail="film render capacity exhausted",
            headers={"Retry-After": "2"},
        )
    try:
        try:
            cached = render_film_to_cache(
                src_path=src_abs,
                variant_id=variant,
                rotate=eff_rotate,
                max_side=max_side,
                cache_root=cache_root,
                cache_key_extra=lab_film_cache_extra,
                optical=optical_p1,
                adjustments=adjustments,
                intensity=float(intensity),
            )
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        except Exception as e:
            raise HTTPException(status_code=500, detail="film render failed") from e
    finally:
        _FILM_RENDER_SLOTS.release()

    return FileResponse(
        str(cached),
        media_type="image/jpeg",
        headers={"Cache-Control": "public, max-age=604800"},
    )


@router.get("/{folder_type}/gallery.html", response_class=HTMLResponse)
def serve_category_gallery(folder_type: str) -> str:
    allowed_folders = {"best", "keep", "trash", "AI_Best_90+", "AI_Keep_60-90", "AI_Trash_Below60"}
    if folder_type not in allowed_folders:
        raise HTTPException(status_code=404, detail="folder not found")
    gallery_file = os.path.join(_runtime_base_dir(), folder_type, "gallery.html")
    if not os.path.exists(gallery_file):
        raise HTTPException(status_code=404, detail="gallery file not found")
    try:
        with open(gallery_file, "r", encoding="utf-8") as f:
            return f.read()
    except Exception:
        import logging

        logging.getLogger(__name__).exception("failed to read category gallery %s", gallery_file)
        raise HTTPException(status_code=500, detail="gallery file unreadable")


@router.get("/api/vibe/session")
def get_vibe_session():
    """Read persisted session vibe for the active Previews directory."""
    from utils.session_vibe import read_session_vibe

    base_dir = _runtime_base_dir()
    data = read_session_vibe(base_dir)
    return {"active": data is not None, "session_vibe": data, "previews_dir": base_dir}


@router.put("/api/vibe/session")
def put_vibe_session(req: VibeSessionPutRequest):
    """Resolve ``prompt`` → film variant and persist under ``Previews/runtime/session_vibe.json``."""
    from services.vibe_film_policy import resolve_vibe_from_prompt, session_vibe_payload_from_decision
    from utils.session_vibe import clear_session_vibe, read_session_vibe, write_session_vibe

    base_dir = _runtime_base_dir()
    if req.clear:
        clear_session_vibe(base_dir)
        gallery_runtime.invalidate_active_dir_cache()
        return {"active": False, "session_vibe": None, "previews_dir": base_dir}

    prior = read_session_vibe(base_dir)
    decision = resolve_vibe_from_prompt(req.prompt, prior_session=prior)
    if decision.matched_by == "rules:intensity_needs_prior":
        raise HTTPException(
            status_code=400,
            detail=decision.reason_zh or "请先选定一种胶片风格，再说「颜色再浓烈一些」",
        )
    payload = session_vibe_payload_from_decision(decision)
    written = write_session_vibe(base_dir, payload)
    if written is None:
        raise HTTPException(status_code=500, detail="无法写入 session_vibe.json")
    gallery_runtime.invalidate_active_dir_cache()
    return {"active": True, "session_vibe": read_session_vibe(base_dir), "previews_dir": base_dir}


@router.post("/api/vibe/resolve")
def post_vibe_resolve(req: VibeResolveRequest):
    """Resolve prompt to film variant without persisting (for live preview in UI)."""
    from services.vibe_film_policy import resolve_vibe_from_prompt

    decision = resolve_vibe_from_prompt(req.prompt)
    return {"decision": decision.to_json()}


@router.get("/api/gallery/curation")
def get_gallery_curation():
    """Homepage selection + per-image export prefs (``Previews/runtime/gallery_curation.json``)."""
    from utils.gallery_curation import read_gallery_curation

    base_dir = _runtime_base_dir()
    data = read_gallery_curation(base_dir)
    if not data:
        return {"active": False, "curation": None, "previews_dir": base_dir}
    return {
        "active": True,
        "curation": _curation_api_payload(data),
        "previews_dir": base_dir,
    }


@router.put("/api/gallery/curation")
def put_gallery_curation(req: GalleryCurationPutRequest):
    from utils.gallery_curation import clear_gallery_curation, read_gallery_curation, write_gallery_curation

    base_dir = _runtime_base_dir()
    if req.clear:
        clear_gallery_curation(base_dir)
        return {"active": False, "curation": None, "previews_dir": base_dir}

    export_raw: dict[str, Any] = {}
    for k, v in (req.export_by_file or {}).items():
        if hasattr(v, "model_dump"):
            export_raw[str(k)] = v.model_dump(exclude_none=True)
        elif isinstance(v, dict):
            export_raw[str(k)] = v

    feedback_raw: dict[str, Any] = {}
    for k, v in (req.feedback_by_key or {}).items():
        if hasattr(v, "model_dump"):
            feedback_raw[str(k)] = v.model_dump(exclude_none=True)
        elif isinstance(v, dict):
            feedback_raw[str(k)] = v

    written = write_gallery_curation(
        base_dir,
        selected_keys=list(req.selected_keys or []),
        feedback_by_key=feedback_raw or None,
        export_by_file=export_raw,
    )
    if written is None:
        raise HTTPException(status_code=500, detail="无法写入 gallery_curation.json")
    taste_rebuild = None
    try:
        from services.taste_profile import rebuild_taste_profile

        taste_rebuild = rebuild_taste_profile(base_dir)
    except Exception:
        import logging

        logging.getLogger(__name__).exception("taste profile rebuild failed for %s", base_dir)
        taste_rebuild = {"ok": False, "error": "rebuild_failed"}
    data = read_gallery_curation(base_dir)
    return {
        "active": True,
        "curation": _curation_api_payload(data),
        "previews_dir": base_dir,
        "taste_rebuild": taste_rebuild,
    }


@router.get("/api/gallery/taste")
def get_gallery_taste():
    from services.taste_profile import few_shot_prompt_block, read_taste_profile
    from taste.scores import read_taste_scores

    base_dir = _runtime_base_dir()
    profile = read_taste_profile(base_dir)
    learned = read_taste_scores(base_dir) is not None
    return {
        "active": learned or profile is not None,
        "learned": learned,
        "profile": profile,
        "few_shot_preview": few_shot_prompt_block(profile) if profile else "",
        "previews_dir": base_dir,
    }


@router.post("/api/gallery/taste/rebuild")
def post_gallery_taste_rebuild():
    from services.taste_profile import rebuild_taste_profile

    base_dir = _runtime_base_dir()
    out = rebuild_taste_profile(base_dir)
    if not out.get("ok"):
        return JSONResponse(status_code=400, content=out)
    return out


def _pairwise_api_payload(data: dict[str, Any] | None) -> dict[str, Any] | None:
    if not data:
        return None
    return {
        "version": data.get("version"),
        "entries": list(data.get("entries") or []),
        "updated_unix": data.get("updated_unix"),
    }


@router.get("/api/gallery/pairwise-preferences")
def get_gallery_pairwise_preferences(
    group_id: str | None = Query(None, description="Filter edges to one burst/similarity group."),
    limit: int | None = Query(None, ge=1, le=500),
):
    from services.pairwise_preferences import pairwise_stats
    from utils.pairwise_preferences import list_pairwise_entries, read_pairwise_preferences

    base_dir = _runtime_base_dir()
    data = read_pairwise_preferences(base_dir)
    if not data:
        return {
            "active": False,
            "preferences": None,
            "stats": pairwise_stats(base_dir),
            "previews_dir": base_dir,
        }
    entries = list_pairwise_entries(base_dir, group_id=group_id, limit=limit)
    return {
        "active": True,
        "preferences": {
            "version": data.get("version"),
            "entries": entries,
            "updated_unix": data.get("updated_unix"),
        },
        "stats": pairwise_stats(base_dir),
        "previews_dir": base_dir,
    }


@router.post("/api/gallery/pairwise-preferences")
def post_gallery_pairwise_preferences(req: PairwisePreferencesPostRequest):
    from services.pairwise_preferences import pairwise_stats
    from utils.pairwise_preferences import (
        append_pairwise_preferences,
        clear_pairwise_preferences,
        read_pairwise_preferences,
    )

    base_dir = _runtime_base_dir()
    if req.clear:
        clear_pairwise_preferences(base_dir)
        return {
            "active": False,
            "preferences": None,
            "previews_dir": base_dir,
            "stats": pairwise_stats(base_dir),
        }
    raw_entries = [e.model_dump(exclude_none=True) for e in req.entries]
    if not raw_entries:
        raise HTTPException(status_code=400, detail="entries required unless clear=true")
    out = append_pairwise_preferences(
        base_dir,
        raw_entries,
        replace_same_pair_in_group=req.replace_same_pair_in_group,
    )
    if not out.get("ok"):
        raise HTTPException(status_code=500, detail=str(out.get("error") or "write_failed"))
    data = read_pairwise_preferences(base_dir)
    return {
        "active": True,
        "preferences": _pairwise_api_payload(data),
        "previews_dir": base_dir,
        "append": out,
        "stats": pairwise_stats(base_dir),
    }


@router.post("/api/export-images")
def export_images(req: ExportRequest, _ops: None = Depends(require_ops_auth)):
    from utils.json_safe import json_safe

    specs = _export_specs_list(req)
    if not specs:
        return JSONResponse({"success": False, "error": "没有选择图片"}, status_code=400)
    if req.background:
        base_dir = _runtime_base_dir()
        task = celery_client.send_task(
            "tasks.export_gallery_images",
            kwargs={
                "request_payload": req.model_dump(mode="json"),
                "base_dir": base_dir,
            },
        )
        return JSONResponse(
            status_code=202,
            content={
                "success": True,
                "background": True,
                "task_id": task.id,
                "state": "PENDING",
                "total": len(specs),
            },
        )

    try:
        return _export_images_impl(req)
    except Exception:
        import logging

        logging.getLogger(__name__).exception("export_images failed")
        return JSONResponse(
            status_code=500,
            content=json_safe(
                {
                    "success": False,
                    "error": "export failed",
                    "detail": "export failed",
                }
            ),
        )


@router.post("/api/export-images/prewarm")
def prewarm_export_images(req: ExportRequest, _ops: None = Depends(require_ops_auth)):
    """Warm exact export-size film caches without creating an export folder."""
    specs = _export_specs_list(req)
    if not specs:
        return JSONResponse({"success": False, "error": "没有选择图片"}, status_code=400)
    base_dir = _runtime_base_dir()
    task = celery_client.send_task(
        "tasks.prewarm_gallery_export",
        kwargs={
            "request_payload": req.model_dump(mode="json"),
            "base_dir": base_dir,
        },
    )
    return JSONResponse(
        status_code=202,
        content={
            "success": True,
            "background": True,
            "task_id": task.id,
            "total": len(specs),
        },
    )


@router.get("/api/tasks/queue-backlog")
def queue_backlog():
    try:
        inspect = celery_client.control.inspect(timeout=1.0)
        active = inspect.active() or {}
        reserved = inspect.reserved() or {}
        scheduled = inspect.scheduled() or {}
    except Exception as e:
        return {
            "broker_url": _CELERY_BROKER,
            "result_backend": _CELERY_BACKEND,
            "workers": [],
            "totals": {
                "active": 0,
                "reserved": 0,
                "scheduled": 0,
                "redis_list_len": None,
            },
            "redis_error": str(e),
            "celery_unavailable": True,
        }

    workers = sorted(set(active.keys()) | set(reserved.keys()) | set(scheduled.keys()))
    worker_items = []
    total_active = total_reserved = total_scheduled = 0
    for w in workers:
        a = len(active.get(w, []) or [])
        r = len(reserved.get(w, []) or [])
        s = len(scheduled.get(w, []) or [])
        total_active += a
        total_reserved += r
        total_scheduled += s
        worker_items.append({"worker": w, "active": a, "reserved": r, "scheduled": s})

    redis_queue_len = None
    redis_error = None
    try:
        conn = celery_client.broker_connection().default_channel.client
        redis_queue_len = int(conn.llen("celery"))
    except Exception as e:
        redis_error = str(e)

    return {
        "broker_url": _CELERY_BROKER,
        "result_backend": _CELERY_BACKEND,
        "workers": worker_items,
        "totals": {
            "active": total_active,
            "reserved": total_reserved,
            "scheduled": total_scheduled,
            "redis_list_len": redis_queue_len,
        },
        "redis_error": redis_error,
        "celery_unavailable": False,
    }


@router.post("/api/ingest/check_new_images")
def check_new_images(
    request: Request,
    config_path: str = Query(default=os.getenv("LIVEHOUSE_CONFIG", "configs/livehouse.yaml")),
    x_luma_token: str | None = Header(default=None, alias="X-Luma-Token"),
):
    """Recommended ingest hook: enqueue ``tasks.process_brain_ingested`` (seed jobs → ``tasks.run_job``)."""
    from utils.http_security import require_ingest_auth

    require_ingest_auth(request, x_luma_token=x_luma_token)

    try:
        from utils.luma_brain import brain_connect

        conn = brain_connect()
        conn.close()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"brain db: {e}") from e

    task = celery_client.send_task(
        "tasks.process_brain_ingested",
        kwargs={"config_path": config_path or os.getenv("LIVEHOUSE_CONFIG", "configs/livehouse.yaml")},
    )
    return {
        "task_id": task.id,
        "task_name": "tasks.process_brain_ingested",
        "config_path": config_path,
    }


@router.post("/api/tasks/analyze")
def enqueue_analysis(
    config_path: str = Query(default="configs/livehouse.yaml"),
    source_dir: str | None = Query(default=None),
    max_workers: int | None = Query(default=None),
    enable_checkpoint: bool = Query(default=True),
    score_all_images: bool = Query(
        default=False,
        description="Bypass Stage1/2/dedupe admission so every discovered image reaches remote Stage3.",
    ),
    analysis_mode: str = Query(
        default="livehouse",
        pattern="^(livehouse|lifestyle)$",
        description="livehouse performance scoring or lifestyle everyday-people scoring.",
    ),
    _ops: None = Depends(require_ops_auth),
):
    """
    API owns job creation (DB SSOT); Celery only executes ``tasks.run_job`` with ``job_id``.
    Response includes ``job_id`` and ``status=QUEUED`` so clients can query ``jobs`` / infra APIs immediately.
    ``source_dir`` defaults to the active Previews directory when omitted.
    """
    resolved = (source_dir or "").strip() or str(_runtime_base_dir() or "").strip()
    if not resolved:
        raise HTTPException(status_code=400, detail="source_dir is required")
    source_path = Path(resolved).expanduser().resolve()
    if not source_path.is_dir():
        raise HTTPException(status_code=400, detail="source_dir must be an existing directory")
    resolved = str(source_path)
    analysis_mode = analysis_mode.strip().lower()
    if analysis_mode == "lifestyle":
        score_all_images = True
    if score_all_images:
        enable_checkpoint = False
    # Make an explicitly requested folder visible to /gallery immediately, before
    # analysis_results.json exists or the first remote score completes.
    _activate_analysis_directory(resolved)

    from services.analyze_dispatch import enqueue_analyze

    try:
        out = enqueue_analyze(
            previews_dir=resolved,
            send_task=celery_client.send_task,
            config_path=config_path,
            max_workers=max_workers,
            enable_checkpoint=enable_checkpoint,
            score_all_images=score_all_images,
            analysis_mode=analysis_mode,
            trace_prefix="analyze_path",
        )
    except Exception:
        import logging

        logging.getLogger(__name__).exception("enqueue_analyze failed")
        raise HTTPException(status_code=500, detail="create_job failed") from None

    if out["status"] == "already_running":
        return {
            "ok": True,
            "job_id": out["job_id"],
            "status": "already_running",
            "trace_id": out["job_trace_id"],
            "job_trace_id": out["job_trace_id"],
            "request_trace_id": out["request_trace_id"],
            "source_dir": resolved,
            "message": "analysis already queued or running for this session",
        }
    return {
        "ok": True,
        "job_id": out["job_id"],
        "status": "QUEUED",
        "trace_id": out["trace_id"],
        "run_task_id": out["run_task_id"],
        "task_id": out["run_task_id"],
        "task_name": "tasks.run_job",
        "source_dir": resolved,
        "score_all_images": score_all_images,
        "analysis_mode": analysis_mode,
    }


@router.post("/api/tasks/prewarm-gallery-film")
def enqueue_prewarm_gallery_film(_ops: None = Depends(require_ops_auth)):
    """Optional manual trigger; normally prewarm runs on gallery load and after analyze."""
    base = _runtime_base_dir()
    task_id = try_enqueue_gallery_cinestill_prewarm(source_dir=base)
    return {
        "ok": bool(task_id),
        "task_id": task_id,
        "task_name": "tasks.prewarm_gallery_cinestill",
        "previews_base": base,
        "skipped": task_id is None,
    }


@router.post("/api/tasks/luma-professional")
def enqueue_luma_workflow(
    request: Request,
    raw_path: str,
    out_path: str,
    x_livehouse_ops_token: str | None = Header(default=None, alias="X-Livehouse-Ops-Token"),
    x_luma_token: str | None = Header(default=None, alias="X-Luma-Token"),
    authorization: str | None = Header(default=None),
):
    """Enqueue luma professional workflow — ops-auth + path allowlist required."""
    from utils.http_security import path_is_under_roots, require_ops_auth

    require_ops_auth(
        request,
        x_livehouse_ops_token=x_livehouse_ops_token,
        x_luma_token=x_luma_token,
        authorization=authorization,
    )
    roots = _gallery_path_roots()
    try:
        raw_p = Path(raw_path).expanduser().resolve(strict=False)
        out_p = Path(out_path).expanduser().resolve(strict=False)
    except OSError as exc:
        raise HTTPException(status_code=400, detail="invalid path") from exc
    if not raw_p.is_file() or not path_is_under_roots(raw_p, roots):
        raise HTTPException(status_code=403, detail="raw_path not allowed")
    if not path_is_under_roots(out_p, roots) and not path_is_under_roots(out_p.parent, roots):
        raise HTTPException(status_code=403, detail="out_path not allowed")

    task = celery_client.send_task(
        "tasks.run_luma_professional_workflow",
        kwargs={"raw_path": str(raw_p), "out_path": str(out_p)},
    )
    return {"task_id": task.id, "task_name": "tasks.run_luma_professional_workflow"}


@router.get("/api/tasks/{task_id}")
def get_task_status(task_id: str):
    from utils.json_safe import json_safe

    async_result = celery_client.AsyncResult(task_id)
    state = str(async_result.state)
    info = async_result.info
    result = async_result.result if async_result.ready() else None
    return json_safe({
        "task_id": task_id,
        "state": state,
        "progress": info if state == "PROGRESS" and isinstance(info, dict) else None,
        "result": result if state == "SUCCESS" and isinstance(result, dict) else None,
        "error": str(result) if state == "FAILURE" else None,
    })


@router.get("/api/gallery/results")
def get_gallery_results(
    sort: str = Query("overall"),
    offset: int = Query(0, ge=0),
    limit: int = Query(500, ge=1, le=5000),
    lite: bool = Query(
        True,
        description="Fast list: omit per-row PIL layout + RAW EXIF probing (recommended for Lab grid). Pass false for full enrichment.",
    ),
    dedupe: bool = Query(
        True,
        description="Fold near-duplicate bursts in the grid (see processing.gallery_view_dedupe).",
    ),
):
    active = _runtime_base_dir()
    analysis_running, analysis_job_id, analysis_job_status = _gallery_analysis_state(active)
    effective_sort = sort
    items, total, start, end, has_more, total_raw = load_gallery_page(
        active,
        effective_sort,
        offset,
        limit,
        lite=lite,
        dedupe=dedupe if not analysis_running else False,
    )
    film_prewarm_task_id = None
    if offset == 0 and limit > 1 and total > 0:
        film_prewarm_task_id = try_enqueue_gallery_cinestill_prewarm(source_dir=active)
    from services.taste_profile import read_taste_profile
    from taste.scores import read_taste_scores

    taste_active = effective_sort == "personalized" and (
        read_taste_scores(active) is not None or read_taste_profile(active) is not None
    )
    grouped = effective_sort == "diverse"
    return {
        "count": total,
        "total_raw": total_raw,
        "dedupe_hidden": max(0, total_raw - total) if (dedupe or grouped) else 0,
        "dedupe_enabled": dedupe if not analysis_running else False,
        "grouped": grouped,
        "sort": sort,
        "effective_sort": effective_sort,
        "analysis_running": analysis_running,
        "analysis_job_id": analysis_job_id,
        "analysis_job_status": analysis_job_status,
        "results_revision": gallery_results_revision(active),
        "taste_personalized": taste_active,
        "offset": start,
        "limit": limit,
        "next_offset": end if has_more else None,
        "has_more": has_more,
        "items": items,
        "film_prewarm_task_id": film_prewarm_task_id,
    }


@router.get("/api/debug/version")
def debug_version():
    active = _runtime_base_dir()
    return {
        "build": SERVER_BUILD,
        "startup_base_dir": gallery_runtime.base_dir(),
        "active_base_dir": active,
        "results_json": os.path.join(active, "analysis_results.json"),
    }


@router.get("/api/debug/orientation")
def debug_orientation(file_name: str = Query(...)):
    active = _runtime_base_dir()
    resolver = _path_resolver(active)
    sd, rh = resolver.session_and_raw_hint()
    resolved = resolver.resolve_raw(file_name)
    deg = read_orientation_degrees_from_raw(resolved)
    return {
        "file_name": file_name,
        "rotate_degrees": deg,
        "session_dir": str(sd),
        "raw_dir_hint": str(rh) if rh else None,
        "resolved_raw": str(resolved) if resolved else None,
        "raw_dir_candidates": [
            str(sd / "RAW"),
            str(sd / "Raw"),
            str(sd / "raw"),
            str(sd),
        ],
    }


@router.get("/api/gallery/similar")
def get_similar_photos(
    path: str = Query(..., description="Absolute or gallery-relative path of the source image"),
    top_k: int = Query(10, ge=1, le=50, description="Maximum results"),
    session_id: int | None = Query(None, description="Restrict corpus to one session (None = all)"),
    _capacity: None = Depends(_embedding_capacity),
):
    """Return visually similar photos ranked by CLIP cosine similarity.

    The source image is embedded on the fly if not already in the index.  Corpus
    embeddings must be pre-indexed via ``POST /api/gallery/embeddings/index``; photos
    without embeddings are silently skipped.

    Requires ``open-clip-torch`` to be installed.
    """
    from services.embedding_service import EmbeddingService
    from utils.luma_brain import brain_connect

    resolved = _resolve_gallery_image_path(path)
    if resolved is None:
        raise HTTPException(status_code=404, detail="image not found")

    if not EmbeddingService.is_available():
        raise HTTPException(
            status_code=503,
            detail="Embedding service unavailable — install open-clip-torch: pip install open-clip-torch",
        )

    conn = brain_connect()
    try:
        results = EmbeddingService.find_similar_to_path(
            conn,
            resolved,
            top_k=top_k,
            session_id=session_id,
            exclude_self=True,
        )
    finally:
        conn.close()

    return {
        "query_path": path,
        "model": "ViT-B-32",
        "session_id": session_id,
        "indexed_corpus_size": None,  # populated by index endpoint
        "results": results,
    }


@router.post("/api/gallery/embeddings/index")
def index_session_embeddings(
    session_id: int | None = Query(None, description="Session to index; None = latest active"),
    force_reindex: bool = Query(False, description="Re-generate embeddings even if already indexed"),
    _ops: None = Depends(require_ops_auth),
    _capacity: None = Depends(_embedding_capacity),
):
    """Batch-generate CLIP embeddings for all ANALYZED photos in a session.

    Call this once after an analyze job completes to populate the similarity index.
    Idempotent by default (skips already-indexed photos unless ``force_reindex=True``).

    Typical duration: ~100 ms/photo on CPU; runs in the API request thread.
    For large sessions (>500 photos) prefer triggering this as a background Celery task.
    """
    from services.embedding_service import EmbeddingService
    from utils.luma_brain import brain_connect

    if not EmbeddingService.is_available():
        raise HTTPException(
            status_code=503,
            detail="Embedding service unavailable — install open-clip-torch: pip install open-clip-torch",
        )

    conn = brain_connect()
    try:
        target_session_id = session_id
        if target_session_id is None:
            # Fall back to most recent session with analyzed photos.
            row = conn.execute(
                """
                SELECT session_id FROM photos
                WHERE status = 'ANALYZED' AND session_id IS NOT NULL
                ORDER BY updated_at DESC
                LIMIT 1
                """
            ).fetchone()
            if row is None:
                return {"ok": False, "error": "no analyzed photos found", "indexed": 0}
            target_session_id = row[0]

        result = EmbeddingService.index_session(
            conn, target_session_id, force_reindex=force_reindex
        )
    finally:
        conn.close()

    if not result.get("ok"):
        raise HTTPException(status_code=503, detail=result.get("error", "index_failed"))

    return result

