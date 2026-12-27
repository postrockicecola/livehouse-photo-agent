"""慢门 / long-exposure search from RAW EXIF shutter times — never from weak CLIP matches."""
from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path
from typing import Any

from services.agent.skills.base import SkillResult
from services.agent.skills.photo_rows import photo_record

logger = logging.getLogger(__name__)

_SLOW_SHUTTER_KEYS = (
    "慢门",
    "慢快门",
    "长曝光",
    "拖影",
    "光轨",
    "slow shutter",
    "long exposure",
    "light trail",
    "light trails",
    "light painting",
)
# Livehouse "慢门/长曝光" — require slower than typical handheld concert (1/20–1/30).
_SLOW_SHUTTER_MIN_S = 1.0 / 15.0
_RAW_SUFFIXES = {".arw", ".dng", ".nef", ".cr2", ".cr3", ".raf", ".orf", ".rw2"}
_EXIFTOOL_BATCH = 200


def wants_slow_shutter(query: str) -> bool:
    q = query.lower()
    return any(key in q for key in _SLOW_SHUTTER_KEYS)


def _resolve_raw_dir(previews_dir: str | Path) -> Path | None:
    """Sibling ``RAW/`` next to a session ``Previews/`` folder, when present."""
    base = Path(previews_dir).expanduser().resolve()
    candidates = [base.parent / "RAW", base / "RAW"]
    for cand in candidates:
        if cand.is_dir():
            return cand
    return None


def load_exposure_times(previews_dir: str) -> dict[str, float]:
    """Map preview basename stem → ExposureTime (seconds) from sibling RAW EXIF.

    Cached under ``Previews/.luma_exposure_cache.json``. Empty when RAW/exiftool missing.
    """
    base = Path(previews_dir).expanduser().resolve()
    cache_path = base / ".luma_exposure_cache.json"
    raw_dir = _resolve_raw_dir(base)
    if raw_dir is None:
        return {}

    raw_files = sorted(
        p for p in raw_dir.iterdir() if p.is_file() and p.suffix.lower() in _RAW_SUFFIXES
    )
    if not raw_files:
        return {}

    cache_key = f"{raw_dir}:{len(raw_files)}:{max(p.stat().st_mtime for p in raw_files):.0f}"
    if cache_path.is_file():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(cached, dict) and cached.get("_key") == cache_key and isinstance(cached.get("times"), dict):
                return {str(k): float(v) for k, v in cached["times"].items()}
        except Exception:
            pass

    times: dict[str, float] = {}
    try:
        for i in range(0, len(raw_files), _EXIFTOOL_BATCH):
            chunk = raw_files[i : i + _EXIFTOOL_BATCH]
            proc = subprocess.run(
                ["exiftool", "-ExposureTime", "-n", "-T", "-q", *[str(p) for p in chunk]],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode not in (0, None) and not proc.stdout.strip():
                logger.info("exiftool shutter scan failed: %s", (proc.stderr or "")[:200])
                break
            lines = proc.stdout.splitlines()
            for path, line in zip(chunk, lines):
                try:
                    et = float(line.strip().split("\t")[0])
                except (TypeError, ValueError):
                    continue
                if et > 0:
                    times[path.stem] = et
    except FileNotFoundError:
        logger.info("exiftool not on PATH; slow-shutter EXIF search disabled")
        return {}

    try:
        cache_path.write_text(
            json.dumps({"_key": cache_key, "times": times}, ensure_ascii=False),
            encoding="utf-8",
        )
    except Exception:
        pass
    return times


def _format_shutter(seconds: float) -> str:
    if seconds <= 0:
        return "?"
    if seconds >= 1:
        return f"{seconds:.2g}s"
    denom = max(1, int(round(1.0 / seconds)))
    return f"1/{denom}s"


def search_slow_shutter(rows: list[dict[str, Any]], *, base_dir: str, limit: int) -> SkillResult:
    """Rank by RAW ExposureTime — do not use weak CLIP for 慢门."""
    times = load_exposure_times(base_dir)
    by_stem = {Path(str(r.get("file") or "")).stem: r for r in rows if r.get("file")}
    scored = sorted(
        ((et, by_stem[stem]) for stem, et in times.items() if stem in by_stem),
        key=lambda pair: pair[0],
        reverse=True,
    )
    hard = [(et, r) for et, r in scored if et >= _SLOW_SHUTTER_MIN_S]
    slowest = scored[0][0] if scored else None
    threshold = _format_shutter(_SLOW_SHUTTER_MIN_S)

    def record(et: float, row: dict[str, Any]) -> dict[str, Any]:
        return photo_record(row, extra={"exposure_s": round(et, 4), "shutter": _format_shutter(et)})

    top = [record(et, row) for et, row in hard[:limit]]
    meta: dict[str, Any] = {
        "rows": top,
        "count": len(hard),
        "files": [str(r["file"]) for r in top if r.get("file")],
        "ui_action": "search",
        "style_intent": "slow_shutter",
        "shutter_stats": {
            "n_with_exif": len(scored),
            "max_s": slowest,
            "min_s": scored[-1][0] if scored else None,
            "threshold_s": _SLOW_SHUTTER_MIN_S,
            "threshold_label": threshold,
            "ge_threshold": len(hard),
        },
    }
    if not times:
        summary = (
            "0 photo(s) matched for slow-shutter. Could not read ExposureTime from sibling "
            "RAW/ (missing folder or exiftool)."
        )
    elif not hard:
        # No slowest_examples when count=0 — avoids the model treating relative-slow
        # frames as true 慢门 matches.
        summary = (
            f"0 photo(s) matched for slow-shutter / 长曝光. "
            f"Scanned {len(scored)} RAW ExposureTime values; slowest is "
            f"{_format_shutter(slowest or 0)} (threshold {threshold}). "
            "This session has no true 慢门 frames."
        )
    else:
        summary = (
            f"{len(hard)} photo(s) with ExposureTime ≥ {threshold}; "
            f"showing top {len(top)} slowest (EXIF from RAW/, not CLIP)."
        )
        meta["slowest_examples"] = [
            {"file": r.get("file"), "exposure_s": round(et, 4), "shutter": _format_shutter(et)}
            for et, r in scored[:8]
        ]
    return SkillResult(ok=True, output=summary, metadata=meta)
