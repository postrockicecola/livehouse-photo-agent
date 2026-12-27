"""Gallery batch export (preview/RAW film render + RAW copy), shared by the HTTP route,
the ``tasks.export_gallery_images`` Celery task and the agent export skill.

Moved out of ``api.gallery_routes`` so workers do not import the route module.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator

from services.edit_adjustments import EditAdjustments
from services.film_presets import FILM_VARIANT_IDS
from services.film_render_service import (
    AUTOMATED_VARIANT_ID,
    EXPORT_DIR_GRADED_FROM_RAW,
    EXPORT_DIR_JPEG,
    EXPORT_DIR_RAW_COPY,
    is_raw_path,
    path_allowed_for_film_render,
    render_film_to_cache,
    resolve_film_catalog_paths,
    resolve_film_sources_for_export,
)
from services.gallery_runtime import (
    path_resolver,
    resolve_gallery_image_path,
    runtime_base_dir,
)
from services.optical_params import OpticalConsoleParams, parse_optical_console
from services.path_service import PathResolver

# 批量导出 JPEG 默认套用的胶片型号（预览 / alternate 等非显式胶片分支）。
_DEFAULT_EXPORT_JPEG_FILM = "film_cinestill_800t"


class ExportImageSpec(BaseModel):
    """One row for ``/api/export-images``. ``file`` is the catalog basename (RAW / preview lookup)."""

    model_config = ConfigDict(extra="ignore")

    file: str
    rotate: int = 0
    film_variant: str | None = None
    film_source_path_quoted: str | None = None
    alternate_jpeg_path_quoted: str | None = None
    # When ``film_variant == film_automated``: per-image VLM grade params.
    automated_adjust: dict[str, float] | None = None
    # Lab optical treatment bundled with a curated preset or manual adjustment.
    optical: dict[str, float] | None = None

    @field_validator("rotate", mode="before")
    @classmethod
    def _coerce_rotate(cls, v):  # noqa: ANN001
        if v is None:
            return 0
        return v


class ExportRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    images: list[str] = Field(default_factory=list)
    items: list[ExportImageSpec] | None = None
    category: str = "unknown"
    # When true, images without an explicit ``film_variant`` use persisted session vibe.
    use_session_vibe: bool = False
    # Gallery uses a Celery task so the HTTP request does not hold the whole export open.
    background: bool = True


def _export_processing_opts() -> dict[str, int | bool]:
    """Batch export film options from ``processing`` + env ``LIVEHOUSE_EXPORT_FILM_FROM_RAW``."""
    from utils.config_loader import ConfigLoader

    proc = ConfigLoader.load().get("processing") or {}
    if not isinstance(proc, dict):
        proc = {}
    env = os.getenv("LIVEHOUSE_EXPORT_FILM_FROM_RAW", "").strip().lower()
    if env in ("0", "false", "no", "off"):
        from_raw = False
    elif env in ("1", "true", "yes", "on"):
        from_raw = True
    else:
        from_raw = bool(proc.get("export_film_from_raw", True))
    jpeg_ms = int(proc.get("export_film_jpeg_max_side", 4096) or 4096)
    raw_ms = int(proc.get("export_film_raw_max_side", jpeg_ms) or jpeg_ms)
    jpeg_quality = int(proc.get("export_film_jpeg_quality", 95) or 95)
    jpeg_subsampling = int(proc.get("export_film_jpeg_subsampling", 0))
    return {
        "export_film_from_raw": from_raw,
        "export_film_raw_half_size": bool(proc.get("export_film_raw_half_size", False)),
        "export_film_jpeg_max_side": max(256, min(4096, jpeg_ms)),
        "export_film_raw_max_side": max(256, min(4096, raw_ms)),
        "export_film_jpeg_quality": max(80, min(100, jpeg_quality)),
        "export_film_jpeg_subsampling": max(0, min(2, jpeg_subsampling)),
    }


def _export_specs_list(req: ExportRequest) -> list[ExportImageSpec]:
    """Prefer structured ``items``; fall back to legacy ``images`` basename list."""
    if req.items is not None and len(req.items) > 0:
        return req.items
    if req.images:
        return [ExportImageSpec(file=f) for f in req.images]
    return []


def _copy_raw_with_apfs_clone(src: Path, dest: Path) -> str:
    """Clone on APFS when available, falling back to a normal metadata-preserving copy."""
    try:
        subprocess.run(
            ["/bin/cp", "-c", "-p", str(src), str(dest)],
            check=True,
            capture_output=True,
            timeout=120,
        )
        return "clone"
    except (OSError, subprocess.SubprocessError):
        try:
            dest.unlink(missing_ok=True)
        except OSError:
            pass
        shutil.copy2(src, dest)
        return "copy"


def export_images_impl(
    req: ExportRequest,
    *,
    base_dir: str | None = None,
    progress_callback: Callable[[int, int, str], None] | None = None,
    prewarm_only: bool = False,
):
    specs = _export_specs_list(req)
    if not specs:
        from fastapi.responses import JSONResponse

        return JSONResponse({"success": False, "error": "没有选择图片"}, status_code=400)
    base_dir = base_dir or runtime_base_dir()
    resolver = path_resolver(base_dir)
    session_dir, raw_hint = resolver.session_and_raw_hint()
    export_opts = _export_processing_opts()
    from services.vibe_film_policy import (
        effective_film_variant_for_export,
        session_vibe_is_matched,
    )
    from utils.session_vibe import read_session_vibe

    session_vibe = read_session_vibe(base_dir) if req.use_session_vibe else None
    # 与 Previews 同级：…/session/exported_images/export_*（不再放在 Previews 下）
    export_base = Path(base_dir).parent / "exported_images"
    export_root: Path | None = None
    jpeg_dir: Path | None = None
    raw_out: Path | None = None
    graded_dir: Path | None = None
    if not prewarm_only:
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        export_root = export_base / f"export_{timestamp}"
        jpeg_dir = export_root / EXPORT_DIR_JPEG
        raw_out = export_root / EXPORT_DIR_RAW_COPY
        graded_dir = export_root / EXPORT_DIR_GRADED_FROM_RAW
        jpeg_dir.mkdir(parents=True, exist_ok=True)
        raw_out.mkdir(parents=True, exist_ok=True)
        if export_opts["export_film_from_raw"]:
            graded_dir.mkdir(parents=True, exist_ok=True)

    # 与 Lab 浏览器缓存隔离；cache_key_extra 避免命中旧版/错误缓存条目。
    from utils.runtime_paths import runtime_dir as previews_runtime_dir

    film_export_cache = previews_runtime_dir(base_dir, create=True) / "film_export_cache"
    _EXPORT_FILM_CACHE_TAG = "exportFilmV17"
    _EXPORT_RAW_CACHE_TAG = "exportFilmRawDevelopV2"

    def _render_film_to_jpeg(
        src: Path,
        dest_basename: str,
        variant_id: str,
        rotate_deg: int,
        *,
        dest_dir: Path | None,
        max_side: int,
        cache_tag: str,
        adjustments: EditAdjustments | None = None,
        optical: OpticalConsoleParams | None = None,
        intensity: float = 1.0,
        raw_half_size: bool = False,
    ) -> str | None:
        """Return error message or None on success."""
        if not src.is_file():
            return "源图不是有效文件"
        if variant_id not in FILM_VARIANT_IDS and variant_id != AUTOMATED_VARIANT_ID:
            return f"未知胶片型号 {variant_id}"
        if not path_allowed_for_film_render(src, resolver):
            return "胶片源路径不允许"
        try:
            cached = render_film_to_cache(
                src_path=src,
                variant_id=variant_id,
                rotate=rotate_deg,
                max_side=int(max_side),
                cache_root=film_export_cache,
                cache_key_extra=cache_tag,
                optical=optical,
                adjustments=adjustments,
                intensity=float(intensity),
                raw_half_size=raw_half_size,
                jpeg_quality=int(export_opts["export_film_jpeg_quality"]),
                jpeg_subsampling=int(export_opts["export_film_jpeg_subsampling"]),
            )
            if dest_dir is not None:
                shutil.copy2(cached, dest_dir / dest_basename)
        except Exception as e:
            return str(e)
        return None

    session_intensity = 1.0
    if session_vibe and session_vibe_is_matched(session_vibe):
        try:
            session_intensity = float(session_vibe.get("intensity") or 1.0)
        except (TypeError, ValueError):
            session_intensity = 1.0
    session_variant = (
        str(session_vibe.get("film_variant") or "").strip()
        if session_vibe and session_vibe_is_matched(session_vibe)
        else ""
    )

    success_jpeg = 0
    success_raw = 0
    success_graded_from_raw = 0
    errors = []
    export_feedback_items: list[dict[str, object]] = []
    export_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="gallery-export")
    for completed_index, spec in enumerate(specs, start=1):
        image_name = spec.file
        dest_jpeg_name = Path(PathResolver._strip_resource_fork_name(image_name)).name
        try:
            jpeg_done = False
            raw_done = False
            graded_done = False
            is_automated = (spec.film_variant or "").strip() == AUTOMATED_VARIANT_ID
            spec_adjustments: EditAdjustments | None = (
                EditAdjustments(**{k: float(v) for k, v in (spec.automated_adjust or {}).items()
                                   if k in EditAdjustments().as_dict()})
                if is_automated
                else None
            )
            spec_optical = (
                parse_optical_console(json.dumps(spec.optical))
                if spec.optical
                else None
            )
            if is_automated:
                variant_user = AUTOMATED_VARIANT_ID
            else:
                variant_user = effective_film_variant_for_export(
                    spec_film_variant=spec.film_variant,
                    session_vibe=session_vibe,
                    use_session_vibe=req.use_session_vibe,
                )
                if spec.film_variant and not variant_user and spec.film_variant not in (
                    FILM_VARIANT_IDS,
                    "session_vibe",
                ):
                    errors.append(f"{image_name}: 未知胶片型号 {spec.film_variant}")
                    variant_user = None
            variant_preview = variant_user or _DEFAULT_EXPORT_JPEG_FILM
            variant_graded = variant_user or _DEFAULT_EXPORT_JPEG_FILM

            pq = (spec.film_source_path_quoted or "").strip()
            explicit_src = resolve_gallery_image_path(pq) if pq else None
            catalog = resolve_film_catalog_paths(
                resolver, image_name, explicit_source=explicit_src
            )

            attempts: list[tuple[Path, str, str]] = []
            if variant_user and explicit_src and explicit_src.is_file() and not is_raw_path(explicit_src):
                attempts.append((explicit_src, variant_user, "film_source"))
            if (spec.alternate_jpeg_path_quoted or "").strip():
                altp = resolve_gallery_image_path(spec.alternate_jpeg_path_quoted.strip())
                if altp and altp.is_file() and not is_raw_path(altp):
                    attempts.append((altp, _DEFAULT_EXPORT_JPEG_FILM, "alternate"))
            for src_p, tag in resolve_film_sources_for_export(
                resolver, image_name, explicit_source=explicit_src
            ):
                vid = variant_user if tag == "film_source" and variant_user else variant_preview
                attempts.append((src_p, vid, tag))

            def _render_preview_track() -> tuple[bool, list[str]]:
                track_errors: list[str] = []
                seen: set[str] = set()
                for src_p, vid, tag in attempts:
                    key = str(src_p.resolve())
                    if key in seen:
                        continue
                    seen.add(key)
                    grade_i = (
                        session_intensity
                        if session_variant and vid == session_variant
                        else 1.0
                    )
                    err = _render_film_to_jpeg(
                        src_p,
                        dest_jpeg_name,
                        vid,
                        spec.rotate,
                        dest_dir=jpeg_dir,
                        max_side=int(export_opts["export_film_jpeg_max_side"]),
                        cache_tag=_EXPORT_FILM_CACHE_TAG,
                        adjustments=spec_adjustments if vid == AUTOMATED_VARIANT_ID else None,
                        optical=spec_optical,
                        intensity=grade_i,
                    )
                    if err is None:
                        return True, track_errors
                    track_errors.append(f"{image_name} [{tag}]: {err}")

                if not attempts:
                    track_errors.append(f"{image_name}: 无可用于胶片导出的源图（无预览 / 无有效路径）")
                elif (
                    spec.film_variant
                    and spec.film_variant not in FILM_VARIANT_IDS
                    and spec.film_variant != "session_vibe"
                ):
                    track_errors.append(
                        f"{image_name}: 未知胶片型号 {spec.film_variant}，且所有候选源均未成功导出"
                    )
                else:
                    track_errors.append(f"{image_name}: 胶片导出失败（已尝试全部候选源）")
                return False, track_errors

            def _render_raw_track() -> tuple[bool, list[str]]:
                raw_film_src = catalog.get("raw")
                if not raw_film_src or not raw_film_src.is_file():
                    stem = Path(PathResolver._strip_resource_fork_name(image_name)).stem
                    hint = f"raw_dir={raw_hint}" if raw_hint else "无 raw_dir 提示"
                    return False, [
                        f"{image_name}: graded_from_raw 跳过（RAW 未找到 session={session_dir} {hint} stem={stem}）"
                    ]
                grade_i = (
                    session_intensity
                    if session_variant and variant_graded == session_variant
                    else 1.0
                )
                err_g = _render_film_to_jpeg(
                    raw_film_src,
                    dest_jpeg_name,
                    variant_graded,
                    spec.rotate,
                    dest_dir=graded_dir,
                    max_side=int(export_opts["export_film_raw_max_side"]),
                    cache_tag=_EXPORT_RAW_CACHE_TAG,
                    adjustments=spec_adjustments if variant_graded == AUTOMATED_VARIANT_ID else None,
                    optical=spec_optical,
                    intensity=grade_i,
                    raw_half_size=bool(export_opts["export_film_raw_half_size"]),
                )
                return (
                    (True, [])
                    if err_g is None
                    else (False, [f"{image_name} [graded_from_raw]: {err_g}"])
                )

            preview_future = export_pool.submit(_render_preview_track)
            raw_future = (
                export_pool.submit(_render_raw_track)
                if export_opts["export_film_from_raw"]
                else None
            )
            jpeg_done, preview_errors = preview_future.result()
            errors.extend(preview_errors)
            if jpeg_done:
                success_jpeg += 1
            if raw_future is not None:
                graded_done, raw_errors = raw_future.result()
                errors.extend(raw_errors)
                if graded_done:
                    success_graded_from_raw += 1

            raw_src = catalog.get("raw")
            if raw_src and raw_src.is_file():
                if not prewarm_only and raw_out is not None:
                    _copy_raw_with_apfs_clone(raw_src, raw_out / raw_src.name)
                    success_raw += 1
                    raw_done = True
            else:
                stem = Path(PathResolver._strip_resource_fork_name(image_name)).stem
                hint = f"raw_dir={raw_hint}" if raw_hint else "无 raw_dir 提示"
                errors.append(
                    f"{image_name}: RAW 未找到（session={session_dir} {hint} stem={stem}）"
                )

            if jpeg_done or raw_done or graded_done:
                eff = variant_user
                if not eff and req.use_session_vibe and session_vibe and session_vibe_is_matched(session_vibe):
                    eff = str(session_vibe.get("film_variant") or "").strip() or None
                row: dict[str, object] = {
                    "file": image_name,
                    "rotate": int(spec.rotate or 0),
                    "jpeg_exported": jpeg_done,
                    "raw_copied": raw_done,
                    "graded_from_raw": graded_done,
                }
                if spec.film_variant:
                    row["film_variant"] = str(spec.film_variant).strip()
                if eff:
                    row["film_variant_effective"] = eff
                if spec.film_source_path_quoted:
                    row["film_source_path_quoted"] = str(spec.film_source_path_quoted).strip()
                if spec.alternate_jpeg_path_quoted:
                    row["alternate_jpeg_path_quoted"] = str(
                        spec.alternate_jpeg_path_quoted
                    ).strip()
                if is_automated and spec_adjustments is not None:
                    row["automated_adjust"] = spec_adjustments.as_dict()
                if spec.optical:
                    row["optical"] = dict(spec.optical)
                export_feedback_items.append(row)
        except Exception as e:
            errors.append(f"{image_name}: {e}")
        if progress_callback is not None:
            try:
                progress_callback(
                    completed_index,
                    len(specs),
                    image_name,
                )
            except Exception:
                pass
    export_pool.shutdown(wait=True)
    ok = success_jpeg > 0 or success_raw > 0 or success_graded_from_raw > 0
    if ok and export_feedback_items and not prewarm_only and export_root is not None:
        from utils.export_feedback import append_export_feedback_event

        sv_film: str | None = None
        if req.use_session_vibe and session_vibe and session_vibe_is_matched(session_vibe):
            sv_film = str(session_vibe.get("film_variant") or "").strip() or None
        try:
            append_export_feedback_event(
                base_dir,
                category=str(req.category or "unknown"),
                use_session_vibe=bool(req.use_session_vibe),
                session_vibe_film_variant=sv_film,
                export_path=str(export_root),
                items=export_feedback_items,
            )
        except Exception:
            import logging

            logging.getLogger(__name__).exception(
                "append_export_feedback_event failed base_dir=%s", base_dir
            )
    resp: dict[str, object] = {
        "success": ok,
        "count": success_jpeg,
        "count_jpeg": success_jpeg,
        "count_raw": success_raw,
        "count_graded_from_raw": success_graded_from_raw,
        "export_film_from_raw": bool(export_opts["export_film_from_raw"]),
        "use_session_vibe": bool(req.use_session_vibe),
        "session_vibe": session_vibe if req.use_session_vibe else None,
        "prewarm_only": prewarm_only,
        "errors": errors or None,
    }
    if export_root is not None and jpeg_dir is not None and raw_out is not None:
        resp["export_path"] = str(export_root)
        resp["jpeg_folder"] = str(jpeg_dir)
        resp["raw_folder"] = str(raw_out)
    if export_opts["export_film_from_raw"] and graded_dir is not None:
        resp["graded_from_raw_folder"] = str(graded_dir)
    from utils.json_safe import json_safe

    return json_safe(resp)

