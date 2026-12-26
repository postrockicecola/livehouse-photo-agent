"""Mine delivered / not-delivered labels from the export folders of past shows.

A frame is positive when its stem appears in ``exported_images``. This is the photographer's
own decision, not a model pre-fill. Caveat: exports are picked in a Gallery that was usually
sorted by the pipeline score, so the labels lean *towards* the pipeline baseline.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

_FRAME = re.compile(r"_?DSC\d+")
_EXPORT_DIRS = ("exported_images", "Previews/exported_images")


@dataclass
class Show:
    key: str
    previews_dir: Path
    frames: list[str]
    delivered: set[str]
    # stem -> {"overall": float, "laplacian": float | None}; empty when the show was never analyzed
    scores: dict[str, dict[str, float | None]] = field(default_factory=dict)
    # stems whose stored result came from a real VLM call (most rows are OpenCV heuristics)
    vlm_seen: set[str] = field(default_factory=set)
    # raw analysis_results rows, for replaying the Gallery's own burst folding
    rows: list[dict] = field(default_factory=list, repr=False)

    @property
    def date(self) -> str:
        return self.key[:10]


def _delivered_stems(show_dir: Path) -> set[str]:
    out: set[str] = set()
    for rel in _EXPORT_DIRS:
        root = show_dir / rel
        if not root.is_dir():
            continue
        for path in root.rglob("*"):
            if path.name.startswith(".") or not path.is_file():
                continue
            match = _FRAME.match(path.name)
            if match:
                out.add(match.group(0))
    return out


def _was_vlm_scored(row: dict) -> bool:
    if row.get("score_source"):
        return str(row["score_source"]).startswith("vlm")
    # Older artifacts have no score_source; only VLM rows carry these fields.
    return any(row.get(k) for k in ("dimensions", "dimension_comments", "reason_bilingual"))


def _pipeline_rows(previews_dir: Path) -> list[dict]:
    path = previews_dir / "analysis_results.json"
    if not path.is_file():
        return []
    raw = json.loads(path.read_text(encoding="utf-8"))
    return (raw.get("results") or []) if isinstance(raw, dict) else raw


def _row_stem(row: dict) -> str:
    return Path(str(row.get("file") or row.get("path") or "")).stem


def _pipeline_scores(rows: list[dict]) -> dict[str, dict[str, float | None]]:
    out: dict[str, dict[str, float | None]] = {}
    for row in rows:
        stem = _row_stem(row)
        sub = row.get("scores") or {}
        overall = row.get("overall_score")
        if overall is None:
            overall = sub.get("overall")
        if stem and overall is not None:
            lap = sub.get("laplacian")
            out[stem] = {
                "overall": float(overall),
                "laplacian": None if lap is None else float(lap),
            }
    return out


def load_show(show_dir: Path) -> Show:
    previews = show_dir / "Previews"
    frames = sorted(
        p.stem
        for p in previews.glob("*.[jJ][pP][gG]")
        if _FRAME.fullmatch(p.stem)
    )
    rows = _pipeline_rows(previews)
    return Show(
        key=show_dir.name,
        previews_dir=previews,
        frames=frames,
        delivered=_delivered_stems(show_dir) & set(frames),
        scores=_pipeline_scores(rows),
        vlm_seen={_row_stem(r) for r in rows if _was_vlm_scored(r)} & set(frames),
        rows=rows,
    )


def load_shows(archive_root: Path, *, min_delivered: int = 10) -> list[Show]:
    """Shows with enough deliveries to be informative, oldest first."""
    shows = [
        load_show(d)
        for d in sorted(archive_root.iterdir())
        if d.is_dir() and (d / "Previews").is_dir()
    ]
    return [s for s in shows if len(s.delivered) >= min_delivered]
