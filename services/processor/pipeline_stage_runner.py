"""
Stage-aware pipeline implementation — **recommended main path** for domain work.

Invoked by :class:`~services.job_executor.JobExecutor` after ``tasks.run_job`` claims a job
(``ANALYZE_SESSION`` / ``ANALYZE_PATH`` jobs).

Flow: OpenCV gates → fast score → VLM (:mod:`inference`) →
``WRITE_ARTIFACT`` / ``analysis_results.json``; lifecycle side effects stay in ``JobLifecycle``.

State between stages: ``<source_dir>/.luma_pipeline_staged/`` (JSONL manifests).

**Compatibility façade (not a second algorithm):** :class:`~services.processor.aesthetic_pipeline.AestheticPipeline`
``.run`` and ``run_pipeline.py`` call into this module for CLI / Go mode A / tests.
"""
from __future__ import annotations

import json
import logging
import os
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path
from threading import Lock
from typing import Any, Callable, Dict, List, Tuple

from utils.pipeline_tracing import (
    PipelineTraceSession,
    build_trace_session,
    flush_image_trace,
)
from services.processor.stages.stage3_batch import (
    Stage3Batch,
    Stage3Task,
    early_exit_ratio,
    run_stage3_fast_first,
    run_stage3_full_only,
    stage3_strategy_settings,
)
from services.processor.stages.stage3_tokens import build_stage3_token_summary
from services.cache.stage3_cache import Stage3PHashCache, stage3_cache_from_config
from services.scheduler.degrade_controller import (
    DegradeDecision,
    Stage3DegradeController,
    apply_top_k_fraction,
)
from engine.operators.image_processor import ImageProcessor
from engine.operators.stage2_prefilter import (
    assess_stage2_per_image,
    dedupe_eligible_rows_by_phash,
    log_pipeline_reduction_metrics,
)
from services.processor.pipeline_image_ops import (
    append_aesthetic_audit_line,
    apply_stage3_candidates_gating,
    assess_stage1_opencv,
    bootstrap_pipeline_layout,
    fake_result_stage1_reject,
    fake_result_stage2_reject,
    fake_result_stage2_dedupe_skip,
    fake_result_stage3_gated_skip,
    passes_stage2_thresholds,
)
from services.processor.reporting import (
    write_analysis_results_json,
    write_folder_gallery_pages,
    write_gallery_launch_scripts,
    write_preview_html_with_folders,
)
from taste.admission import taste_priority
from utils.runtime_session import write_latest_session_pointer
from services.processor.pipeline_log_display import (
    log_photographer_summary,
    pipeline_logs_compact,
)
from services.processor.aesthetic_pipeline import AestheticPipeline
from utils.image_formats import SUPPORTED_IMAGE_SUFFIXES

logger = logging.getLogger(__name__)

STAGED_SUBDIR = ".luma_pipeline_staged"
ELIGIBLE_AFTER_S1 = "eligible_after_stage1.jsonl"
ELIGIBLE_AFTER_S2 = "eligible_after_stage2.jsonl"

# Audit rows carrying these tags are placeholders written when the VLM was unreachable
# (429 storm, worker crash), not real scores — checkpoint resume must re-score them.
RETRYABLE_AUDIT_TAGS = frozenset({"vlm_error", "pipeline_error"})

# Admission diagnostics worth a log line (the full dict goes into the stage result).
_ADMISSION_LOG_KEYS = (
    "stage3_threshold",
    "stage3_threshold_effective",
    "top_k_ratio",
    "top_k_ratio_effective",
    "pipeline_mode",
    "gating_source",
    "candidate_budget",
    "burst_groups",
    "capture_time_available",
    "lane_admitted",
    "quality_ranker",
    "burst_cap_relaxed",
    "admission_percentile",
    "stage3_inferences_saved",
    "estimated_gpu_seconds_saved",
    "ambiguous_reserve",
    "ambiguous_admitted",
    "batch_input_scale_n",
)


def staged_state_dir(source_dir: Path) -> Path:
    d = source_dir / STAGED_SUBDIR
    d.mkdir(parents=True, exist_ok=True)
    return d


def list_source_images(source_dir: Path) -> List[str]:
    return sorted(
        p.name
        for p in source_dir.iterdir()
        if p.is_file() and p.suffix.lower() in SUPPORTED_IMAGE_SUFFIXES
    )


def _read_jsonl(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    out: List[Dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def _write_jsonl(path: Path, rows: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def audit_entry_is_retryable(entry: Dict[str, Any]) -> bool:
    """True when an audit row is a VLM-unavailable / crash placeholder instead of a score."""
    tags = entry.get("tags") or []
    if not isinstance(tags, list):
        return False
    return bool(RETRYABLE_AUDIT_TAGS.intersection(str(t) for t in tags))


def _audit_rows_by_image(log_file: Path) -> Dict[str, Dict[str, Any]]:
    """Latest audit row per image name (a checkpoint retry appends a newer row; last wins).

    Rows without a usable name keep their own slot so malformed lines still count once.
    """
    rows: Dict[str, Dict[str, Any]] = {}
    if not log_file.exists():
        return rows
    with open(log_file, "r", encoding="utf-8") as f:
        for i, line in enumerate(f):
            line = line.strip()
            if not line:
                continue
            try:
                j = json.loads(line)
            except json.JSONDecodeError:
                continue
            name = j.get("image") or j.get("file_name")
            rows[str(name) if name else f"__line_{i}"] = j
    return rows


def stats_from_audit_log(log_file: Path) -> Dict[str, int]:
    """Rebuild pipeline stats dict for preview HTML from the aesthetic audit JSONL."""
    base = {"processed": 0, "failed": 0, "skipped": 0, "fast_rejected": 0, "vlm_fallback": 0, "fallback_count": 0}
    if not log_file.exists():
        return base
    for j in _audit_rows_by_image(log_file).values():
        tags = j.get("tags") or []
        if "technical_issue" in tags:
            base["fast_rejected"] += 1
        elif "low_quality" in tags:
            base["fast_rejected"] += 1
        elif "vlm_error" in tags:
            base["vlm_fallback"] += 1
        else:
            base["processed"] += 1
    return base


def _fast_score(row: Dict[str, Any]) -> float:
    try:
        return float(row.get("fast_score") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _resolve_max_workers(max_workers: int | None, cfg_workers: int | None) -> int:
    cpu_workers = os.cpu_count() or 1
    preferred = max_workers if max_workers is not None else cfg_workers
    if preferred is None or preferred <= 0:
        return cpu_workers
    return preferred


class PipelineStageRunner:
    """Main-path pipeline runner: stages, inference, and on-disk artifacts (production + stage jobs)."""

    def __init__(
        self,
        *,
        config_path: str,
        source_dir: str,
        trace_id: str,
        job_id: int | None,
        worker_id: int,
        session_id: int | None = None,
        score_all_images: bool = False,
        analysis_mode: str = "livehouse",
        pipeline_mode: str | None = None,
    ) -> None:
        self.config_path = config_path
        self.pipeline_mode = pipeline_mode
        self.source_dir = Path(source_dir)
        self.trace_id = trace_id
        self.job_id = job_id
        self.worker_id = worker_id
        self.session_id = session_id
        self.analysis_mode = (
            "lifestyle"
            if str(analysis_mode or "").strip().lower() == "lifestyle"
            else "livehouse"
        )
        self.score_all_images = bool(score_all_images) or self.analysis_mode == "lifestyle"
        self.file_lock = Lock()
        self._config: Dict[str, Any] | None = None
        self._folders: Dict[str, Path] | None = None
        self._log_paths: Dict[str, Path] | None = None
        self._pipe: AestheticPipeline | None = None
        self._last_stage1_total_images: int | None = None
        self._pt_resolved = False
        self._pt_session: PipelineTraceSession | None = None

    def _ensure_layout(self) -> None:
        if self._config is not None:
            return
        cfg, _, folders, logs = bootstrap_pipeline_layout(
            self.config_path, str(self.source_dir), pipeline_mode=self.pipeline_mode
        )
        if self.score_all_images:
            cfg.setdefault("processing", {})["score_all_images"] = True
        cfg.setdefault("processing", {})["analysis_mode"] = self.analysis_mode
        self._config = cfg
        self._folders = folders
        self._log_paths = logs

    @property
    def config(self) -> Dict[str, Any]:
        self._ensure_layout()
        assert self._config is not None
        return self._config

    @property
    def folders(self) -> Dict[str, Path]:
        self._ensure_layout()
        assert self._folders is not None
        return self._folders

    @property
    def log_paths(self) -> Dict[str, Path]:
        self._ensure_layout()
        assert self._log_paths is not None
        return self._log_paths

    def _pipeline_trace_session(self) -> PipelineTraceSession | None:
        if self._pt_resolved:
            return self._pt_session
        self._pt_resolved = True
        self._ensure_layout()
        self._pt_session = build_trace_session(
            self.config,
            job_trace_id=self.trace_id,
            source_dir=self.source_dir,
        )
        return self._pt_session

    def reset_for_full_rerun(self) -> Dict[str, Any]:
        """Wipe session analysis state so the next Stage1→3 run scores every frame again.

        Clears aesthetic audit, staged eligibility manifests, ``analysis_results.json``,
        and image copies under best/keep/trash (source previews are untouched).
        """
        self._ensure_layout()
        cleared: Dict[str, Any] = {"audit": False, "analysis_results": False, "staged": [], "category_images": {}}

        log_file = self.log_paths["log_file"]
        if log_file.exists():
            log_file.write_text("", encoding="utf-8")
            cleared["audit"] = True

        ar = Path(self.source_dir) / "analysis_results.json"
        if ar.is_file():
            ar.unlink()
            cleared["analysis_results"] = True

        sd = staged_state_dir(self.source_dir)
        for name in (ELIGIBLE_AFTER_S1, ELIGIBLE_AFTER_S2):
            p = sd / name
            if p.is_file():
                p.unlink()
                cleared["staged"].append(name)

        img_exts = SUPPORTED_IMAGE_SUFFIXES
        for cat, folder in self.folders.items():
            n = 0
            if folder.is_dir():
                for p in folder.iterdir():
                    if p.is_file() and p.suffix.lower() in img_exts:
                        p.unlink()
                        n += 1
            cleared["category_images"][str(cat)] = n

        logger.info("force_full_rerun reset | %s", cleared)
        return cleared

    def _audit_logged_image_names(self) -> set[str]:
        """Image basenames whose latest audit row is a real result (checkpoint / resume).

        ``RETRYABLE_AUDIT_TAGS`` rows are excluded so images that only ever got a
        rate-limit / crash placeholder are re-scored instead of skipped forever.
        """
        self._ensure_layout()
        rows = _audit_rows_by_image(self.log_paths["log_file"])
        return {
            name
            for name, entry in rows.items()
            if entry.get("image") and not audit_entry_is_retryable(entry)
        }

    def _stage3_checkpoint_names(self, pipe: AestheticPipeline) -> set[str]:
        """Only reuse Route-B audit rows produced by the active cloud model."""
        route_b = ((pipe.config.get("stage3") or {}).get("route_b") or {})
        if not isinstance(route_b, dict) or not route_b.get("enabled"):
            return self._audit_logged_image_names()
        expected_provider = str(route_b.get("provider") or "openai")
        expected_model = str(route_b.get("model_name") or "")
        rows = _audit_rows_by_image(self.log_paths["log_file"])
        return {
            name
            for name, entry in rows.items()
            if entry.get("image")
            and not audit_entry_is_retryable(entry)
            and isinstance(entry.get("semantic_gate"), dict)
            and str((entry.get("stage3_meta") or {}).get("outcome") or "")
            not in {
                "vlm_error",
                "parse_failed",
                "fallback_defaults",
                "degraded_inference",
                "exception",
            }
            and str((entry.get("stage3_meta") or {}).get("provider") or "")
            == expected_provider
            and str((entry.get("stage3_meta") or {}).get("model") or "")
            == expected_model
        }

    def close(self) -> None:
        """Shut down the lazily built VLM pipeline (and its inference queue threads)."""
        pipe, self._pipe = self._pipe, None
        if pipe is not None:
            pipe.close()

    def _lazy_pipeline_for_vlm(self) -> AestheticPipeline:
        if self._pipe is None:
            self._pipe = AestheticPipeline(
                config_path=self.config_path,
                source_dir=str(self.source_dir),
                trace_id=self.trace_id,
                job_id=self.job_id,
                session_id=self.session_id,
                worker_id=self.worker_id,
                pipeline_mode=self.pipeline_mode,
            )
            if self.score_all_images:
                self._pipe.config.setdefault("processing", {})["score_all_images"] = True
            self._pipe.config.setdefault("processing", {})[
                "analysis_mode"
            ] = self.analysis_mode
        return self._pipe

    def run_prepare_input(self) -> Dict[str, Any]:
        staged_state_dir(self.source_dir)
        self._ensure_layout()
        return {
            "manifest": str(staged_state_dir(self.source_dir)),
            "total_images": len(list_source_images(self.source_dir)),
        }

    def _worker_count(self, requested: int | None) -> int:
        return _resolve_max_workers(requested, self.config.get("processing", {}).get("max_workers"))

    def _audit(self, file_name: str, row: Dict[str, Any]) -> None:
        append_aesthetic_audit_line(
            config=self.config,
            folders=self.folders,
            log_paths=self.log_paths,
            file_lock=self.file_lock,
            image_path=str(self.source_dir / file_name),
            ai_data=row,
        )

    def _trace(
        self, file_name: str, *, segment: str, span: str, started: float, attributes: Dict[str, Any]
    ) -> None:
        """Write a one-span trace for one image when pipeline tracing is on."""
        session = self._pipeline_trace_session()
        recorder = session.recorder(file_name) if session else None
        if recorder is None:
            return
        recorder.add_span(span, start_mono=started, end_mono=time.perf_counter(), attributes=attributes)
        flush_image_trace(session, recorder, segment=segment)

    # --- Stage 1 ---

    def run_stage1_filter(
        self,
        *,
        max_workers: int | None = None,
        enable_checkpoint: bool = True,
    ) -> Dict[str, Any]:
        """OpenCV quality gate on every source image not already scored."""
        started = time.perf_counter()
        self._ensure_layout()
        self._pipeline_trace_session()  # build once, before the workers need it
        manifest = staged_state_dir(self.source_dir) / ELIGIBLE_AFTER_S1
        roll = list_source_images(self.source_dir)
        self._last_stage1_total_images = len(roll)
        done = self._audit_logged_image_names() if enable_checkpoint else set()
        images = [name for name in roll if name not in done]

        eligible: List[Dict[str, Any]] = []
        if images:
            with ThreadPoolExecutor(max_workers=self._worker_count(max_workers)) as pool:
                eligible = [row for row in pool.map(self._stage1_assess, images) if row is not None]
            log_pipeline_reduction_metrics(
                stage="stage1_filter",
                count_in=len(images),
                count_out=len(eligible),
                extra={"stage1_reject": len(images) - len(eligible)},
            )
        _write_jsonl(manifest, eligible)
        return {
            "total": len(roll),
            "stage1_pass": len(eligible),
            "stage1_reject": len(images) - len(eligible),
            "checkpoint_skipped": len(roll) - len(images),
            "inference_wall_ms": int((time.perf_counter() - started) * 1000),
            "eligible_written": str(manifest),
        }

    def _stage1_assess(self, file_name: str) -> Dict[str, Any] | None:
        """Manifest row for a passing image; rejects are audited and return ``None``."""
        started = time.perf_counter()
        path = str(self.source_dir / file_name)
        try:
            # Decode once and reuse the array for the Stage2 assessment too.
            img_bgr, _read_err = ImageProcessor._read_bgr(path)
            ok, reason, tech_score, debug_info = assess_stage1_opencv(self.config, path, img_bgr=img_bgr)
        except Exception:
            logger.warning("stage1 worker error image=%s", file_name, exc_info=True)
            ok, reason, tech_score, debug_info, img_bgr = False, "worker_error", 0.0, {}, None

        row: Dict[str, Any] | None = None
        if ok:
            row = {
                "file_name": file_name,
                "tech_score": tech_score,
                "debug_info": debug_info,
                "stage2_precomputed": None,
            }
            if img_bgr is not None:
                try:
                    row["stage2_precomputed"] = self._stage2_assess(row, img_bgr=img_bgr)
                except Exception:
                    logger.debug("stage2 precompute failed image=%s", file_name, exc_info=True)
        else:
            self._audit(
                file_name,
                fake_result_stage1_reject(tech_score=tech_score, reason=reason, debug_info=debug_info),
            )
        self._trace(
            file_name,
            segment="stage1",
            span="stage1",
            started=started,
            attributes={"opencv_pass": ok, "reject_reason": "" if ok else (reason or "")[:120]},
        )
        return row

    # --- Stage 2 ---

    def run_stage2_fast_score(self, *, max_workers: int | None = None) -> Dict[str, Any]:
        """Fast heuristic score, duplicate removal, then admission to the VLM stage."""
        started = time.perf_counter()
        self._ensure_layout()
        self._pipeline_trace_session()  # build once, before the workers need it
        staged = staged_state_dir(self.source_dir)
        manifest = staged / ELIGIBLE_AFTER_S2
        incoming = _read_jsonl(staged / ELIGIBLE_AFTER_S1)
        if not incoming:
            _write_jsonl(manifest, [])
            return {"total_in": 0, "stage2_pass": 0, "stage2_reject": 0, "inference_wall_ms": 0}

        scored = self._stage2_score_all(incoming, min(self._worker_count(max_workers), len(incoming)))
        rejected = len(incoming) - len(scored)
        log_pipeline_reduction_metrics(
            stage="stage2_after_score_prefilter",
            count_in=len(incoming),
            count_out=len(scored),
            extra={"stage2_reject": rejected},
        )
        unique = self._stage2_drop_duplicates(scored)
        admitted, gate = self._admit_to_stage3(
            unique, batch_size=self._last_stage1_total_images or len(incoming)
        )
        _write_jsonl(manifest, [{k: v for k, v in row.items() if k != "phash"} for row in admitted])

        out: Dict[str, Any] = {
            "total_in": len(incoming),
            "stage2_pass": len(admitted),
            "stage2_reject": rejected,
            "inference_wall_ms": int((time.perf_counter() - started) * 1000),
            "eligible_written": str(manifest),
        }
        if gate["before"] != gate["after"]:
            out["stage3_gating"] = gate
            out["stage2_pre_gate_eligible"] = gate["before"]
        return out

    @property
    def _scores_everything(self) -> bool:
        return bool((self.config.get("processing") or {}).get("score_all_images", False))

    def _stage2_score_all(self, rows: List[Dict[str, Any]], workers: int) -> List[Dict[str, Any]]:
        logger.info(
            "stage2 parallel scoring begin | images=%s workers=%s source=%s",
            len(rows),
            workers,
            self.source_dir,
        )
        stall_sec = max(60.0, float(os.getenv("LIVEHOUSE_STAGE2_STALL_TIMEOUT_SEC", "120")))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(self._stage2_score, row) for row in rows]
            pending = set(futures)
            while pending:
                done, pending = wait(pending, timeout=stall_sec, return_when=FIRST_COMPLETED)
                if not done:
                    logger.error(
                        "stage2 scoring stalled (no image finished in %.0fs); "
                        "pending=%s — restart Celery if workers stuck in OpenCV/OpenCL",
                        stall_sec,
                        len(pending),
                    )
                    raise TimeoutError(f"stage2 scoring stalled with {len(pending)} image(s) pending")
                for future in done:
                    future.result()
        kept = [row for row in (future.result() for future in futures) if row is not None]
        return sorted(kept, key=lambda row: str(row["file_name"]))

    def _stage2_assess(self, row: Dict[str, Any], *, img_bgr: Any = None) -> Dict[str, Any]:
        """Per-image Stage2 metrics in the JSON shape stored in the Stage1 manifest."""
        result = assess_stage2_per_image(
            str(self.source_dir / str(row["file_name"])),
            self.config,
            tech_score=float(row["tech_score"]),
            debug_info=dict(row.get("debug_info") or {}),
            img_bgr=img_bgr,
        )
        return {
            "fast_score": float(result.fast_score),
            "phash": int(result.phash),
            "prefilter_ok": bool(result.prefilter_ok),
            "prefilter_reason": result.prefilter_reason,
            "debug_extra": result.debug_extra,
        }

    def _stage2_score(self, row: Dict[str, Any]) -> Dict[str, Any] | None:
        """Manifest row for a passing image; rejects are audited and return ``None``."""
        started = time.perf_counter()
        file_name = str(row["file_name"])
        tech_score = float(row["tech_score"])
        # Normally computed by Stage1 from the same decode; missing when Stage2 runs alone.
        metrics = row.get("stage2_precomputed") or self._stage2_assess(row)
        fast_score = metrics["fast_score"]
        debug_info = {**(row.get("debug_info") or {}), **(metrics["debug_extra"] or {})}

        reject: str | None = None
        detail: str | None = None
        if not self._scores_everything:
            if not passes_stage2_thresholds(self.config, tech_score, fast_score, debug_info=debug_info):
                reject = "threshold"
            elif not metrics["prefilter_ok"]:
                reject = "prefilter"
                detail = str(metrics["prefilter_reason"] or "stage2_prefilter")
        if reject:
            self._audit(
                file_name,
                fake_result_stage2_reject(
                    tech_score=tech_score, fast_score=fast_score, debug_info=debug_info, reject_detail=detail
                ),
            )
        self._trace(
            file_name,
            segment="stage2",
            span="stage2",
            started=started,
            attributes={"reject": reject} if reject else {"pass": True},
        )
        if reject:
            return None
        return {
            "file_name": file_name,
            "tech_score": tech_score,
            "fast_score": fast_score,
            "debug_info": debug_info,
            "phash": metrics["phash"],
        }

    def _stage2_drop_duplicates(self, rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        if self._scores_everything:
            return rows
        kept, removed, diag = dedupe_eligible_rows_by_phash(rows, self.config)
        if diag.get("enabled"):
            log_pipeline_reduction_metrics(
                stage="stage2_after_phash_dedup", count_in=len(rows), count_out=len(kept), extra=diag
            )
            self._audit_skipped(
                removed, fake_result_stage2_dedupe_skip, span="stage2_dedupe", reason="phash_dedupe"
            )
        return kept

    def _admit_to_stage3(
        self, rows: List[Dict[str, Any]], *, batch_size: int
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        """Spend the VLM budget on the best candidates; the rest are audited as unscored."""
        admitted, skipped, gate = apply_stage3_candidates_gating(
            rows,
            config=self.config,
            batch_input_scale_n=int(batch_size),
            priority=taste_priority(rows, self.source_dir, self.config),
        )
        log_pipeline_reduction_metrics(
            stage="stage3_admission",
            count_in=gate["before"],
            count_out=gate["after"],
            extra={"stage3_gating": {k: gate.get(k) for k in _ADMISSION_LOG_KEYS}},
        )
        self._audit_skipped(
            skipped, fake_result_stage3_gated_skip, span="stage2_gate", reason="stage3_admission_gate"
        )
        return admitted, gate

    def _audit_skipped(
        self,
        rows: List[Dict[str, Any]],
        fake_result: Callable[..., Dict[str, Any]],
        *,
        span: str,
        reason: str,
    ) -> None:
        for row in rows:
            started = time.perf_counter()
            self._audit(
                str(row["file_name"]),
                fake_result(
                    tech_score=float(row["tech_score"]),
                    fast_score=float(row["fast_score"]),
                    debug_info=dict(row.get("debug_info") or {}),
                ),
            )
            self._trace(
                str(row["file_name"]),
                segment="stage2",
                span=span,
                started=started,
                attributes={"reason": reason},
            )

    # --- Stage 3 ---

    def run_stage3_vlm(
        self,
        *,
        max_workers: int | None = None,
        enable_checkpoint: bool = True,
    ) -> Dict[str, Any]:
        """Score the Stage2 survivors with the VLM, best Stage2 score first."""
        started = time.perf_counter()
        pipe = self._lazy_pipeline_for_vlm()
        cache = None if self.analysis_mode == "lifestyle" else stage3_cache_from_config(pipe.config)
        incoming, checkpoint_skipped = self._stage3_candidates(pipe, enable_checkpoint=enable_checkpoint)
        out: Dict[str, Any] = {
            "total_in": len(incoming),
            "processed": 0,
            "failed": 0,
            "vlm_fallback": 0,
            "fallback_count": 0,
            "inference_wall_ms": 0,
            "checkpoint_skipped": checkpoint_skipped,
        }
        if not incoming:
            if cache is not None:
                out["stage3_vlm_cache"] = cache.metrics_dict()
            return out

        degrade = Stage3DegradeController.from_processing_config(pipe.config.get("processing") or {}).evaluate()
        out["stage3_degrade"] = degrade.summary()
        tasks = self._stage3_tasks(self._apply_stage3_degrade(incoming, degrade))
        if tasks:
            out.update(self._run_stage3_batch(pipe, cache, tasks, degrade, max_workers=max_workers))
        out["inference_wall_ms"] = int((time.perf_counter() - started) * 1000)
        if cache is not None:
            out["stage3_vlm_cache"] = cache.metrics_dict()
            logger.info("stage3_vlm_cache | %s", out["stage3_vlm_cache"])
            cache.maybe_persist()
        return out

    def _run_stage3_batch(
        self,
        pipe: AestheticPipeline,
        cache: Stage3PHashCache | None,
        tasks: List[Stage3Task],
        degrade: DegradeDecision,
        *,
        max_workers: int | None,
    ) -> Dict[str, Any]:
        """Run the configured strategy; returns the keys it contributes to the stage result."""
        batch = Stage3Batch(
            client=pipe.vlm,
            config=pipe.config,
            append_audit_line=lambda path, row: append_aesthetic_audit_line(
                config=pipe.config,
                folders=pipe.folders,
                log_paths=pipe.log_paths,
                file_lock=pipe.file_lock,
                image_path=path,
                ai_data=row,
            ),
            log_context={
                "trace_id": self.trace_id,
                "job_id": self.job_id,
                "session_id": self.session_id,
                "worker_id": self.worker_id,
                "provider": pipe.model_provider,
                "model": pipe.model_name,
            },
            cache=cache,
            trace_session=self._pipeline_trace_session(),
        )
        out: Dict[str, Any] = {}
        if stage3_strategy_settings(pipe.config)["strategy"] == "full_only":
            stats, errors = run_stage3_full_only(
                batch,
                tasks,
                max_workers=self._worker_count(max_workers),
                inference_extra_metadata=degrade.inference_extra_metadata,
            )
            if errors:
                out["errors_sample"] = errors[:10]
        else:
            logger.info("stage3 runner: fast_first dual-mode (batch n=%s)", len(tasks))
            stats = run_stage3_fast_first(batch, tasks)
            out["stage3_early_exit"] = {
                "fast_only_count": stats["stage3_fast_only_count"],
                "full_count": stats["stage3_full_count"],
                "early_exit_ratio": early_exit_ratio(stats),
            }
            tokens = build_stage3_token_summary(pipe.config, stats)
            if tokens is not None:
                out["stage3_tokens"] = tokens
                logger.info("stage3 token/cost | %s", tokens)
        return {**out, **{k: stats[k] for k in ("processed", "failed", "vlm_fallback", "fallback_count")}}

    def _stage3_candidates(
        self, pipe: AestheticPipeline, *, enable_checkpoint: bool
    ) -> Tuple[List[Dict[str, Any]], int]:
        """Stage2 survivors, minus those a previous attempt already scored (and how many)."""
        rows = _read_jsonl(staged_state_dir(self.source_dir) / ELIGIBLE_AFTER_S2)
        # Retrying STAGE3_VLM alone (e.g. after a 429 storm) must not re-score images
        # the previous attempt already wrote a real audit row for.
        done = self._stage3_checkpoint_names(pipe) if enable_checkpoint and rows else set()
        kept = [r for r in rows if str(r.get("file_name")) not in done]
        skipped = len(rows) - len(kept)
        if skipped:
            logger.info("stage3 checkpoint: skipped=%s remaining=%s", skipped, len(kept))
        return sorted(kept, key=lambda r: (-_fast_score(r), str(r["file_name"]))), skipped

    def _apply_stage3_degrade(
        self, rows: List[Dict[str, Any]], degrade: DegradeDecision
    ) -> List[Dict[str, Any]]:
        """Drop the batch, or its weakest tail, when the inference queue is overloaded."""
        if not degrade.run_stage3:
            logger.warning(
                "stage3 degrade: skip entire batch reasons=%s queue_depth=%s avg_latency_ms=%s",
                list(degrade.reasons),
                degrade.queue_depth,
                degrade.avg_latency_ms,
            )
            return []
        kept = rows[: apply_top_k_fraction(len(rows), degrade.top_k_fraction)]
        if len(kept) < len(rows):
            logger.warning(
                "stage3 degrade: trim candidates kept=%s deferred_extra=%s reasons=%s",
                len(kept),
                len(rows) - len(kept),
                list(degrade.reasons),
            )
        return kept

    def _stage3_tasks(self, rows: List[Dict[str, Any]]) -> List[Stage3Task]:
        logger.info("stage3: %s candidates; best by Stage2 score:", len(rows))
        for i, row in enumerate(rows[:10], start=1):
            logger.info("  %s. score=%.6f path=%s", i, _fast_score(row), row["file_name"])
        return [
            Stage3Task(
                index=rank,
                total=len(rows),
                file_name=str(row["file_name"]),
                file_path=str(self.source_dir / str(row["file_name"])),
                tech_score=float(row["tech_score"]),
                debug_info=dict(row.get("debug_info") or {}),
            )
            for rank, row in enumerate(rows, start=1)
        ]

    def run_write_artifact(self) -> Dict[str, Any]:
        pipe = self._lazy_pipeline_for_vlm()
        log_file = pipe.log_paths["log_file"]
        stats = stats_from_audit_log(log_file)
        t0 = time.perf_counter()
        preview_path = write_preview_html_with_folders(pipe.source_dir, stats, pipe.folders)

        folder_gallery_files = write_folder_gallery_pages(
            pipe.source_dir, pipe.folders, log_file, config=pipe.config
        )
        folder_galleries_meta: List[Dict[str, Any]] = []
        for p in folder_gallery_files:
            matched = False
            for cat, fpath in pipe.folders.items():
                try:
                    if p.parent.resolve() == fpath.resolve():
                        folder_galleries_meta.append({"category": cat, "path": str(p)})
                        matched = True
                        break
                except OSError:
                    continue
            if not matched:
                folder_galleries_meta.append({"path": str(p)})

        analysis_path = write_analysis_results_json(pipe.source_dir, pipe.folders, log_file)
        launch_script_paths = write_gallery_launch_scripts(pipe.source_dir)
        write_latest_session_pointer(pipe.source_dir)
        elapsed = time.perf_counter() - t0
        log_photographer_summary(
            logger,
            folders=pipe.folders,
            log_file=log_file,
            compact=pipeline_logs_compact(pipe.config),
            config=pipe.config,
        )
        artifact_paths = {
            "analysis_results": str(analysis_path) if analysis_path else None,
            "preview_html": str(preview_path) if preview_path else None,
            "folder_galleries": folder_galleries_meta,
            "launch_scripts": [str(p) for p in launch_script_paths] if launch_script_paths else [],
        }
        return {
            "artifact_paths": artifact_paths,
            "stats": stats,
            "writing_wall_seconds": round(elapsed, 3),
        }


def finalize_session_if_needed(conn: Any, session_id: int | None) -> None:
    """Mark session photos ``ANALYZED`` (outcome ledger); pipeline stages use ``jobs`` for execution SSOT."""
    from utils.luma_brain import finalize_analyzed

    if session_id is None:
        return
    finalize_analyzed(conn, [int(session_id)])
