"""Gallery skills: search/select/vibe/export for the ChatDock + landing hero prompts.

Search remains grounded in ``analysis_results.json``. Select / vibe / export write through
the same persistence paths the Gallery UI uses (curation JSON, session vibe, export API).

This module builds the registry; each skill lives in its own ``gallery_*`` module.
"""
from __future__ import annotations

from services.agent.skills.archive_search import ArchiveSearchSkill
from services.agent.skills.base import SkillRegistry
from services.agent.skills.gallery_curation_job import (
    CancelCurationJobSkill,
    PollCurationJobSkill,
    SubmitCurationJobSkill,
)
from services.agent.skills.gallery_export import ExportSelectedSkill
from services.agent.skills.gallery_film import (
    ApplyFilmVibeSkill,
    RecommendFilmForPhotoSkill,
)
from services.agent.skills.gallery_search import (
    ExplainPhotoSkill,
    GallerySearchSkill,
    GallerySelectSkill,
    GalleryStatsSkill,
    MarkScoreGapSkill,
)

__all__ = [
    "ApplyFilmVibeSkill",
    "ArchiveSearchSkill",
    "CancelCurationJobSkill",
    "ExplainPhotoSkill",
    "ExportSelectedSkill",
    "GallerySearchSkill",
    "GallerySelectSkill",
    "GalleryStatsSkill",
    "MarkScoreGapSkill",
    "PollCurationJobSkill",
    "RecommendFilmForPhotoSkill",
    "SubmitCurationJobSkill",
    "gallery_registry",
]


def gallery_registry(base_dir: str) -> SkillRegistry:
    """Registry for Gallery ChatDock: search + select + vibe + export."""
    reg = SkillRegistry()
    reg.register(ArchiveSearchSkill(base_dir))
    reg.register(GallerySearchSkill(base_dir))
    reg.register(GalleryStatsSkill(base_dir))
    reg.register(ExplainPhotoSkill(base_dir))
    reg.register(GallerySelectSkill(base_dir))
    reg.register(RecommendFilmForPhotoSkill(base_dir))
    reg.register(ApplyFilmVibeSkill(base_dir))
    reg.register(ExportSelectedSkill(base_dir))
    reg.register(MarkScoreGapSkill(base_dir))
    reg.register(SubmitCurationJobSkill(base_dir))
    reg.register(PollCurationJobSkill(base_dir))
    reg.register(CancelCurationJobSkill(base_dir))
    return reg
