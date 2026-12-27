"""Batch export: source fallback, film variant resolution, counters and error texts."""
from __future__ import annotations

from pathlib import Path
from urllib.parse import quote, unquote

import pytest

from services import export_service
from services.export_service import ExportRequest, export_images_impl


@pytest.fixture
def session(tmp_path: Path, monkeypatch):
    previews, raw = tmp_path / "show" / "Previews", tmp_path / "show" / "RAW"
    previews.mkdir(parents=True)
    raw.mkdir()
    (previews / "A.jpg").write_bytes(b"jpeg")
    (previews / "B.jpg").write_bytes(b"jpeg")
    (previews / "A_alt.jpg").write_bytes(b"alternate")
    (raw / "A.ARW").write_bytes(b"raw")
    cached = tmp_path / "cached.jpg"
    cached.write_bytes(b"rendered")

    class Session:
        dir = previews
        renders: list[dict] = []
        broken: set[str] = set()
        feedback: list[dict] = []
        vibe: dict | None = None

        def export(self, *items, progress=None, **req) -> dict:
            return export_images_impl(
                ExportRequest(items=list(items), **req),
                base_dir=str(previews),
                progress_callback=progress,
            )

    state = Session()
    state.renders, state.broken, state.feedback = [], set(), []

    def render(**kwargs):
        if kwargs["src_path"].name in state.broken:
            raise RuntimeError("decode failed")
        state.renders.append(kwargs)
        return cached

    monkeypatch.setenv("LIVEHOUSE_EXPORT_FILM_FROM_RAW", "1")
    monkeypatch.setattr(export_service, "render_film_to_cache", render)
    # The real resolver only accepts paths under the active session roots.
    monkeypatch.setattr(export_service, "resolve_gallery_image_path", lambda q: Path(unquote(q)))
    monkeypatch.setattr(export_service, "read_session_vibe", lambda _dir: state.vibe)
    monkeypatch.setattr(
        export_service, "append_export_feedback_event", lambda _dir, **kw: state.feedback.append(kw)
    )
    return state


def test_exports_jpeg_raw_copy_and_graded_raw(session):
    seen = []
    result = session.export(
        {"file": "A.jpg", "film_variant": "film_portra_400"},
        progress=lambda *args: seen.append(args),
    )
    assert result["success"] and result["errors"] is None
    assert (result["count_jpeg"], result["count_raw"], result["count_graded_from_raw"]) == (1, 1, 1)
    assert Path(result["jpeg_folder"], "A.jpg").read_bytes() == b"rendered"
    assert Path(result["raw_folder"], "A.ARW").read_bytes() == b"raw"
    assert Path(result["graded_from_raw_folder"], "A.jpg").is_file()
    assert Path(result["export_path"]).parent == session.dir.parent / "exported_images"
    assert {r["variant_id"] for r in session.renders} == {"film_portra_400"}
    assert seen == [(1, 1, "A.jpg")]
    assert session.feedback[0]["items"][0]["film_variant_effective"] == "film_portra_400"


def test_missing_raw_is_reported_but_jpeg_still_exports(session):
    result = session.export({"file": "B.jpg"})
    assert (result["count_jpeg"], result["count_raw"], result["count_graded_from_raw"]) == (1, 0, 0)
    assert any("graded_from_raw 跳过" in e for e in result["errors"])
    assert any("B.jpg: RAW 未找到" in e and "stem=B" in e for e in result["errors"])


def test_alternate_jpeg_is_tried_first_then_the_preview(session):
    alternate = quote(str(session.dir / "A_alt.jpg"))
    session.broken = {"A_alt.jpg", "A.ARW"}
    result = session.export({"file": "A.jpg", "alternate_jpeg_path_quoted": alternate})
    assert result["count_jpeg"] == 1
    assert [r["src_path"].name for r in session.renders] == ["A.jpg"]
    assert "A.jpg [alternate]: decode failed" in result["errors"]


def test_unknown_variant_is_reported_and_default_film_used(session):
    result = session.export({"file": "A.jpg", "film_variant": "film_nope"})
    assert result["errors"] == ["A.jpg: 未知胶片型号 film_nope"]
    assert {r["variant_id"] for r in session.renders} == {"film_cinestill_800t"}


def test_failed_auto_grade_is_not_reported_as_unknown_variant(session):
    session.broken = {"A.jpg"}
    result = session.export(
        {"file": "A.jpg", "film_variant": "film_automated", "automated_adjust": {"contrast": 0.2}}
    )
    assert "A.jpg: 胶片导出失败（已尝试全部候选源）" in result["errors"]
    assert not any("未知胶片型号" in e for e in result["errors"])
    assert session.renders[0]["adjustments"].contrast == 0.2


@pytest.mark.parametrize("matched,variant,intensity", [
    (True, "film_portra_400", 1.2),
    (False, "film_cinestill_800t", 1.0),
])
def test_session_vibe_applies_only_when_matched(session, matched, variant, intensity):
    session.vibe = {"matched": matched, "film_variant": "film_portra_400", "intensity": 1.2}
    session.export({"file": "A.jpg"}, use_session_vibe=True)
    assert {(r["variant_id"], r["intensity"]) for r in session.renders} == {(variant, intensity)}


def test_one_bad_image_does_not_stop_the_batch(session, monkeypatch):
    real = export_service.resolve_film_catalog_paths

    def flaky(resolver, name, **kwargs):
        if name == "B.jpg":
            raise OSError("disk gone")
        return real(resolver, name, **kwargs)

    monkeypatch.setattr(export_service, "resolve_film_catalog_paths", flaky)
    result = session.export({"file": "B.jpg"}, {"file": "A.jpg"})
    assert result["count_jpeg"] == 1
    assert "B.jpg: disk gone" in result["errors"]
