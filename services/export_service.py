"""Gallery batch export (preview/RAW film render + RAW copy), shared by the HTTP route,
the ``tasks.export_gallery_images`` Celery task and the agent export skill.

Moved out of ``api.gallery_routes`` so workers do not import the route module.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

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
from services.optical_params import parse_optical_console
from services.path_service import PathResolver
from services.vibe_film_policy import (
    FILM_VARIANT_SESSION_VIBE,
    effective_film_variant_for_export,
    session_vibe_is_matched,
)
from utils.export_feedback import append_export_feedback_event
from utils.json_safe import json_safe
from utils.runtime_paths import runtime_dir
from utils.session_vibe import read_session_vibe

logger = logging.getLogger(__name__)

# 批量导出 JPEG 默认套用的胶片型号（预览 / alternate 等非显式胶片分支）。
_DEFAULT_EXPORT_JPEG_FILM = "film_cinestill_800t"
# 与 Lab 浏览器缓存隔离；改动渲染结果时要换 tag，避免命中旧版缓存条目。
_PREVIEW_CACHE_TAG = "exportFilmV17"
_RAW_CACHE_TAG = "exportFilmRawDevelopV2"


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
    return req.items or [ExportImageSpec(file=f) for f in req.images]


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


class _Source(NamedTuple):
    path: Path
    variant: str
    tag: str


@dataclass(frozen=True)
class _ExportDirs:
    """``…/session/exported_images/export_*``, next to ``Previews`` rather than inside it."""

    root: Path
    jpeg: Path
    raw: Path
    graded: Path

    @classmethod
    def create(cls, base_dir: str, *, with_graded: bool) -> _ExportDirs:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        root = Path(base_dir).parent / "exported_images" / f"export_{stamp}"
        dirs = cls(
            root,
            root / EXPORT_DIR_JPEG,
            root / EXPORT_DIR_RAW_COPY,
            root / EXPORT_DIR_GRADED_FROM_RAW,
        )
        for path in (dirs.jpeg, dirs.raw, *([dirs.graded] if with_graded else [])):
            path.mkdir(parents=True, exist_ok=True)
        return dirs


class _ImageExport:
    """One requested image with its film variant, adjustments and source files resolved."""

    def __init__(self, spec: ExportImageSpec, batch: _BatchExport) -> None:
        self.spec = spec
        self.name = spec.file
        clean = Path(PathResolver._strip_resource_fork_name(spec.file))
        self.dest_name = clean.name
        self.stem = clean.stem
        self.optical = parse_optical_console(json.dumps(spec.optical)) if spec.optical else None

        requested = (spec.film_variant or "").strip()
        self.adjustments: EditAdjustments | None = None
        self.variant: str | None
        if requested == AUTOMATED_VARIANT_ID:
            known = EditAdjustments().as_dict()
            self.adjustments = EditAdjustments(
                **{k: float(v) for k, v in (spec.automated_adjust or {}).items() if k in known}
            )
            self.variant = AUTOMATED_VARIANT_ID
        else:
            self.variant = effective_film_variant_for_export(
                spec_film_variant=spec.film_variant,
                session_vibe=batch.session_vibe,
                use_session_vibe=batch.req.use_session_vibe,
            )
        self.unknown_variant = bool(requested) and requested not in (
            *FILM_VARIANT_IDS,
            AUTOMATED_VARIANT_ID,
            FILM_VARIANT_SESSION_VIBE,
        )
        self.render_variant = self.variant or _DEFAULT_EXPORT_JPEG_FILM

    def resolve_files(self, resolver: PathResolver) -> None:
        quoted = (self.spec.film_source_path_quoted or "").strip()
        explicit = resolve_gallery_image_path(quoted) if quoted else None
        raw = resolve_film_catalog_paths(resolver, self.name, explicit_source=explicit).get("raw")
        self.raw = raw if raw and raw.is_file() else None

        sources: list[_Source] = []
        if self.variant and explicit and explicit.is_file() and not is_raw_path(explicit):
            sources.append(_Source(explicit, self.variant, "film_source"))
        quoted = (self.spec.alternate_jpeg_path_quoted or "").strip()
        alternate = resolve_gallery_image_path(quoted) if quoted else None
        if alternate and alternate.is_file() and not is_raw_path(alternate):
            sources.append(_Source(alternate, _DEFAULT_EXPORT_JPEG_FILM, "alternate"))
        sources += [
            _Source(path, self.render_variant, tag)
            for path, tag in resolve_film_sources_for_export(
                resolver, self.name, explicit_source=explicit
            )
        ]
        # A file reachable by several routes is tried once, by its first route.
        unique: dict[str, _Source] = {}
        for source in sources:
            unique.setdefault(str(source.path.resolve()), source)
        self.sources = list(unique.values())


class _BatchExport:
    """State of one export request: options, output folders, counters and errors."""

    def __init__(self, req: ExportRequest, base_dir: str, *, prewarm_only: bool) -> None:
        self.req = req
        self.base_dir = base_dir
        self.prewarm_only = prewarm_only
        self.opts = _export_processing_opts()
        self.from_raw = bool(self.opts["export_film_from_raw"])
        self.resolver = path_resolver(base_dir)
        self.session_dir, self.raw_hint = self.resolver.session_and_raw_hint()
        self.dirs = (
            None if prewarm_only else _ExportDirs.create(base_dir, with_graded=self.from_raw)
        )
        self.film_cache = runtime_dir(base_dir, create=True) / "film_export_cache"

        self.session_vibe = read_session_vibe(base_dir) if req.use_session_vibe else None
        vibe = self.session_vibe if session_vibe_is_matched(self.session_vibe) else None
        self.session_variant = str((vibe or {}).get("film_variant") or "").strip()
        try:
            self.session_intensity = float((vibe or {}).get("intensity") or 1.0)
        except (TypeError, ValueError):
            self.session_intensity = 1.0

        self.jpeg_count = 0
        self.raw_count = 0
        self.graded_count = 0
        self.errors: list[str] = []
        self.feedback: list[dict[str, object]] = []

    def run(
        self,
        specs: list[ExportImageSpec],
        progress_callback: Callable[[int, int, str], None] | None,
    ) -> dict[str, object]:
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="gallery-export") as pool:
            for done, spec in enumerate(specs, start=1):
                try:
                    self._export_image(spec, pool)
                except Exception as e:
                    self.errors.append(f"{spec.file}: {e}")
                if progress_callback is not None:
                    try:
                        progress_callback(done, len(specs), spec.file)
                    except Exception:
                        pass
        if self.dirs and self.feedback:
            self._record_feedback(self.dirs)
        return self._response()

    def _export_image(self, spec: ExportImageSpec, pool: ThreadPoolExecutor) -> None:
        image = _ImageExport(spec, self)
        if image.unknown_variant and not image.variant:
            self.errors.append(f"{image.name}: 未知胶片型号 {spec.film_variant}")
        image.resolve_files(self.resolver)

        # Preview and RAW develop are independent; render them side by side.
        preview = pool.submit(self._render_preview, image)
        graded = pool.submit(self._render_graded_raw, image) if self.from_raw else None

        jpeg_done, errors = preview.result()
        self.errors += errors
        self.jpeg_count += jpeg_done
        graded_done = False
        if graded is not None:
            error = graded.result()
            graded_done = error is None
            if error:
                self.errors.append(error)
            self.graded_count += graded_done

        raw_done = False
        if image.raw is None:
            self.errors.append(f"{image.name}: RAW 未找到（{self._raw_lookup_hint(image)}）")
        elif self.dirs:
            _copy_raw_with_apfs_clone(image.raw, self.dirs.raw / image.raw.name)
            self.raw_count += 1
            raw_done = True

        if jpeg_done or raw_done or graded_done:
            self.feedback.append(
                self._feedback_row(image, jpeg=jpeg_done, raw=raw_done, graded=graded_done)
            )

    def _raw_lookup_hint(self, image: _ImageExport) -> str:
        hint = f"raw_dir={self.raw_hint}" if self.raw_hint else "无 raw_dir 提示"
        return f"session={self.session_dir} {hint} stem={image.stem}"

    def _render_preview(self, image: _ImageExport) -> tuple[bool, list[str]]:
        """Render the JPEG from the first source that works."""
        errors: list[str] = []
        for source in image.sources:
            error = self._render(
                image,
                source.path,
                source.variant,
                dest_dir=self.dirs.jpeg if self.dirs else None,
                max_side=self.opts["export_film_jpeg_max_side"],
                cache_tag=_PREVIEW_CACHE_TAG,
            )
            if error is None:
                return True, errors
            errors.append(f"{image.name} [{source.tag}]: {error}")

        if not image.sources:
            reason = "无可用于胶片导出的源图（无预览 / 无有效路径）"
        elif image.unknown_variant:
            reason = f"未知胶片型号 {image.spec.film_variant}，且所有候选源均未成功导出"
        else:
            reason = "胶片导出失败（已尝试全部候选源）"
        return False, [*errors, f"{image.name}: {reason}"]

    def _render_graded_raw(self, image: _ImageExport) -> str | None:
        """Develop the RAW with the film look. Returns an error, or ``None`` on success."""
        if image.raw is None:
            return f"{image.name}: graded_from_raw 跳过（RAW 未找到 {self._raw_lookup_hint(image)}）"
        error = self._render(
            image,
            image.raw,
            image.render_variant,
            dest_dir=self.dirs.graded if self.dirs else None,
            max_side=self.opts["export_film_raw_max_side"],
            cache_tag=_RAW_CACHE_TAG,
            raw_half_size=bool(self.opts["export_film_raw_half_size"]),
        )
        return f"{image.name} [graded_from_raw]: {error}" if error else None

    def _render(
        self,
        image: _ImageExport,
        src: Path,
        variant: str,
        *,
        dest_dir: Path | None,
        max_side: int,
        cache_tag: str,
        raw_half_size: bool = False,
    ) -> str | None:
        """Render into the film cache and copy to ``dest_dir``. Returns an error or ``None``."""
        if not src.is_file():
            return "源图不是有效文件"
        if variant not in FILM_VARIANT_IDS and variant != AUTOMATED_VARIANT_ID:
            return f"未知胶片型号 {variant}"
        if not path_allowed_for_film_render(src, self.resolver):
            return "胶片源路径不允许"
        try:
            cached = render_film_to_cache(
                src_path=src,
                variant_id=variant,
                rotate=image.spec.rotate,
                max_side=int(max_side),
                cache_root=self.film_cache,
                cache_key_extra=cache_tag,
                optical=image.optical,
                adjustments=image.adjustments if variant == AUTOMATED_VARIANT_ID else None,
                intensity=self.session_intensity if variant == self.session_variant else 1.0,
                raw_half_size=raw_half_size,
                jpeg_quality=int(self.opts["export_film_jpeg_quality"]),
                jpeg_subsampling=int(self.opts["export_film_jpeg_subsampling"]),
            )
            if dest_dir is not None:
                shutil.copy2(cached, dest_dir / image.dest_name)
        except Exception as e:
            return str(e)
        return None

    def _feedback_row(
        self, image: _ImageExport, *, jpeg: bool, raw: bool, graded: bool
    ) -> dict[str, object]:
        spec = image.spec
        optional = {
            "film_variant": (spec.film_variant or "").strip(),
            "film_variant_effective": image.variant or self.session_variant,
            "film_source_path_quoted": (spec.film_source_path_quoted or "").strip(),
            "alternate_jpeg_path_quoted": (spec.alternate_jpeg_path_quoted or "").strip(),
            "automated_adjust": image.adjustments and image.adjustments.as_dict(),
            "optical": spec.optical and dict(spec.optical),
        }
        return {
            "file": image.name,
            "rotate": int(spec.rotate or 0),
            "jpeg_exported": jpeg,
            "raw_copied": raw,
            "graded_from_raw": graded,
            **{key: value for key, value in optional.items() if value},
        }

    def _record_feedback(self, dirs: _ExportDirs) -> None:
        try:
            append_export_feedback_event(
                self.base_dir,
                category=str(self.req.category or "unknown"),
                use_session_vibe=self.req.use_session_vibe,
                session_vibe_film_variant=self.session_variant or None,
                export_path=str(dirs.root),
                items=self.feedback,
            )
        except Exception:
            logger.exception("append_export_feedback_event failed base_dir=%s", self.base_dir)

    def _response(self) -> dict[str, object]:
        resp: dict[str, object] = {
            "success": bool(self.jpeg_count or self.raw_count or self.graded_count),
            "count": self.jpeg_count,
            "count_jpeg": self.jpeg_count,
            "count_raw": self.raw_count,
            "count_graded_from_raw": self.graded_count,
            "export_film_from_raw": self.from_raw,
            "use_session_vibe": self.req.use_session_vibe,
            "session_vibe": self.session_vibe,
            "prewarm_only": self.prewarm_only,
            "errors": self.errors or None,
        }
        if self.dirs:
            resp["export_path"] = str(self.dirs.root)
            resp["jpeg_folder"] = str(self.dirs.jpeg)
            resp["raw_folder"] = str(self.dirs.raw)
            if self.from_raw:
                resp["graded_from_raw_folder"] = str(self.dirs.graded)
        return resp


def export_images_impl(
    req: ExportRequest,
    *,
    base_dir: str | None = None,
    progress_callback: Callable[[int, int, str], None] | None = None,
    prewarm_only: bool = False,
):
    """Export a batch: film JPEG per image, RAW copy, and optionally a graded RAW develop.

    ``prewarm_only`` renders into the film cache without creating an export folder.
    """
    specs = _export_specs_list(req)
    if not specs:
        from fastapi.responses import JSONResponse

        return JSONResponse({"success": False, "error": "没有选择图片"}, status_code=400)
    batch = _BatchExport(req, base_dir or runtime_base_dir(), prewarm_only=prewarm_only)
    return json_safe(batch.run(specs, progress_callback))
