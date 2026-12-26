"""
Consume pairwise preference logs for taste / personalized ranking (v1 hooks).

Storage lives in ``utils.pairwise_preferences``; this module exposes shapes ranking code expects.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from utils.pairwise_preferences import read_pairwise_preferences


def pairwise_edge_records(previews_dir: str | Path) -> list[dict[str, Any]]:
    """
    Flat edges for Bradley–Terry / logistic rankers or contrastive extensions.

    Each record: ``winner_key``, ``loser_key``, ``group_id``, ``reason_tags``, ``weight``.
    """
    doc = read_pairwise_preferences(previews_dir)
    if not doc:
        return []
    out: list[dict[str, Any]] = []
    for e in doc.get("entries") or []:
        if not isinstance(e, dict):
            continue
        tags = e.get("reason_tags") or []
        weight = 1.0 + min(0.5, 0.1 * len(tags))  # light boost when user tagged why
        out.append(
            {
                "winner_key": e.get("winner_key"),
                "loser_key": e.get("loser_key"),
                "group_id": e.get("group_id"),
                "reason_tags": list(tags),
                "created_unix": e.get("created_unix"),
                "source": e.get("source"),
                "weight": weight,
            }
        )
    return out


def pairwise_stats(previews_dir: str | Path) -> dict[str, Any]:
    edges = pairwise_edge_records(previews_dir)
    by_group: dict[str | None, int] = {}
    for e in edges:
        g = e.get("group_id")
        by_group[g] = by_group.get(g, 0) + 1
    return {
        "edge_count": len(edges),
        "burst_groups": sum(1 for g in by_group if g is not None),
        "ungrouped_edges": by_group.get(None, 0),
    }
