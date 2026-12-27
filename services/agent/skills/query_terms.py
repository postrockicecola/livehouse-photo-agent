"""Free-text query → OR-matched tag/caption terms (synonyms + tokens)."""
from __future__ import annotations

import json
import logging
import re
from functools import lru_cache
from pathlib import Path

logger = logging.getLogger(__name__)

_SYNONYMS_PATH = Path(__file__).resolve().parents[3] / "data" / "agent" / "query_synonyms.jsonl"
_CONCRETE_SUBJECT_TERMS = (
    "吉他手",
    "吉他",
    "弹琴",
    "guitarist",
    "guitar",
    "鼓手",
    "打鼓",
    "drummer",
    "drums",
    "贝斯手",
    "贝斯",
    "bassist",
    "bass",
)
# Fallback when ``data/agent/query_synonyms.jsonl`` is missing — identical groups.
_QUERY_SYNONYMS_FALLBACK: tuple[tuple[str, ...], ...] = (
    ("鼓手", "打鼓", "鼓点", "架子鼓", "drummer", "drums", "drum kit", "drumming"),
    ("吉他手", "吉他", "弹琴", "指弹", "guitarist", "guitar", "electric guitar"),
    ("贝斯", "贝斯手", "bass", "bassist"),
    ("歌手", "主唱", "人声", "singer", "vocalist", "vocals"),
    ("全景", "舞台全景", "大场面", "wide stage", "wide shot", "establishing", "panorama"),
    ("观众", "灯海", "crowd", "audience", "pit"),
    ("前排", "前排互动", "front row", "barricade", "mosh"),
    ("逆光", "剪影", "轮廓光", "backlight", "silhouette", "rim light", "backlit"),
    ("特写", "近景", "close-up", "closeup", "portrait"),
    ("气氛", "氛围", "atmosphere", "energy", "vibe"),
    (
        "孤独",
        "孤独感",
        "寂寞",
        "疏离",
        "落寞",
        "lonely",
        "loneliness",
        "solitude",
        "solitary",
        "isolation",
        "isolated",
        "alone",
    ),
    ("宁静", "安静", "平静", "calm", "quiet", "serene", "peaceful"),
    ("热烈", "狂欢", "沸腾", "euphoric", "euphoria", "ecstatic", "raucous"),
    ("忧郁", "忧伤", "melancholy", "melancholic", "somber", "moody"),
    ("紧张", "紧绷", "tense", "tension", "anxious"),
    ("慢门", "慢快门", "长曝光", "拖影", "光轨", "slow shutter", "long exposure", "light trail", "light trails"),
)


@lru_cache(maxsize=1)
def load_query_synonyms() -> tuple[tuple[str, ...], ...]:
    """Load synonym groups from JSONL (one ``{"terms": [...]}`` object per line)."""
    if not _SYNONYMS_PATH.is_file():
        return _QUERY_SYNONYMS_FALLBACK
    groups: list[tuple[str, ...]] = []
    try:
        for line in _SYNONYMS_PATH.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            obj = json.loads(line)
            terms = obj.get("terms") if isinstance(obj, dict) else None
            group = tuple(str(t) for t in terms if str(t).strip()) if isinstance(terms, list) else ()
            if group:
                groups.append(group)
    except (OSError, ValueError):
        logger.warning("failed to load query synonyms from %s; using fallback", _SYNONYMS_PATH)
        return _QUERY_SYNONYMS_FALLBACK
    return tuple(groups) or _QUERY_SYNONYMS_FALLBACK


def expand_query_terms(query: str) -> list[str]:
    """Turn a user/query string into OR-matched terms (synonyms + tokens)."""
    q = (query or "").strip().lower()
    if not q:
        return []
    terms = [q]
    for group in load_query_synonyms():
        if any(term.lower() in q for term in group):
            terms += group
    terms += re.split(r"[\s，,、]+", q)
    cleaned = (term.strip().lower() for term in terms)
    return list(dict.fromkeys(term for term in cleaned if len(term) >= 2))


def query_hit_score(blob: str, terms: list[str]) -> int:
    """How many expanded terms hit; longer terms count more."""
    if not terms:
        return 1
    return sum(max(1, min(4, len(t) // 2)) for t in terms if t in blob)


def matched_query_terms(blob: str, terms: list[str]) -> list[str]:
    """Up to five expanded query terms that hit ``blob`` (for why lines)."""
    return [t for t in terms if t in blob][:5]


def query_requires_text_grounding(query: str) -> bool:
    """Concrete performer/instrument asks need lexical evidence when available."""
    normalized = str(query or "").strip().lower()
    return any(term in normalized for term in _CONCRETE_SUBJECT_TERMS)
