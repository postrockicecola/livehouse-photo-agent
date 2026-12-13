"""services.analyze_dispatch.enqueue_analyze: shared job creation for gallery + studio."""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from services import analyze_dispatch


@pytest.fixture()
def patched(monkeypatch: pytest.MonkeyPatch) -> dict[str, MagicMock]:
    mocks = {
        "brain_connect": MagicMock(return_value=MagicMock()),
        "find_brain_session_id": MagicMock(return_value=None),
        "find_runnable_analyze_job_id": MagicMock(return_value=None),
        "create_job": MagicMock(return_value=7),
        "create_analyze_path_job": MagicMock(return_value=8),
        "get_job": MagicMock(return_value={"trace_id": "old-trace"}),
    }
    for name, mock in mocks.items():
        monkeypatch.setattr(analyze_dispatch, name, mock)
    return mocks


def _send_task() -> MagicMock:
    return MagicMock(return_value=MagicMock(id="celery-1"))


def test_known_session_creates_analyze_session_with_all_options(patched):
    patched["find_brain_session_id"].return_value = 3
    send = _send_task()
    out = analyze_dispatch.enqueue_analyze(
        previews_dir="/x/Previews",
        send_task=send,
        max_workers=4,
        analysis_mode="lifestyle",
    )
    assert out["status"] == "QUEUED"
    assert out["job_type"] == "ANALYZE_SESSION"
    assert out["job_id"] == 7
    kwargs = patched["create_job"].call_args.kwargs
    assert kwargs["job_type"] == "ANALYZE_SESSION"
    assert kwargs["session_id"] == 3
    payload = kwargs["payload"]
    # Options the studio path used to drop are now carried for session jobs too.
    assert payload["analysis_mode"] == "lifestyle"
    assert payload["score_all_images"] is True
    assert payload["enable_checkpoint"] is False
    assert payload["max_workers"] == 4
    patched["create_analyze_path_job"].assert_not_called()
    send.assert_called_once_with("tasks.run_job", args=[7])


def test_unknown_folder_creates_path_job_with_normalized_options(patched):
    send = _send_task()
    out = analyze_dispatch.enqueue_analyze(
        previews_dir="/y/Previews",
        send_task=send,
        force_full_rerun=True,
    )
    assert out["job_type"] == "ANALYZE_PATH"
    kwargs = patched["create_analyze_path_job"].call_args.kwargs
    assert kwargs["source_dir"] == "/y/Previews"
    assert kwargs["force_full_rerun"] is True
    assert kwargs["enable_checkpoint"] is False
    patched["create_job"].assert_not_called()
    send.assert_called_once_with("tasks.run_job", args=[8])


def test_existing_runnable_job_is_reused_without_dispatch(patched):
    patched["find_runnable_analyze_job_id"].return_value = 42
    send = _send_task()
    out = analyze_dispatch.enqueue_analyze(previews_dir="/z/Previews", send_task=send)
    assert out == {
        "status": "already_running",
        "job_id": 42,
        "job_trace_id": "old-trace",
        "request_trace_id": out["request_trace_id"],
    }
    patched["create_job"].assert_not_called()
    patched["create_analyze_path_job"].assert_not_called()
    send.assert_not_called()
