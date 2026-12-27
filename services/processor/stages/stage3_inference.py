"""Stage3 calls to the inference client: request metadata, submission, response triage."""
from __future__ import annotations

import logging
from concurrent.futures import Future
from typing import Any, Mapping, Protocol

import requests

from inference.types import inference_status_ok

_RETRYABLE_HTTP_CODES = (429, 502, 503, 504)
_RETRYABLE_ERROR_HINTS = (
    "timeout",
    "timed out",
    "connection",
    "reset",
    "503",
    "429",
    "502",
    "524",
    "queue",
    "wait exceeded",
    "temporarily",
    "broken pipe",
    "eof",
)


class Stage3InferenceClient(Protocol):
    """What Stage3 needs from :class:`inference.client.InferenceClient`."""

    def predict(self, image_path: str, prompt: str, **kwargs: Any) -> dict[str, Any]: ...

    def predict_future(self, image_path: str, prompt: str, **kwargs: Any) -> Future[dict[str, Any]]: ...


def inference_call_kwargs(
    log_context: Mapping[str, Any] | None,
    metadata: Mapping[str, Any] | None,
    *,
    priority: int,
) -> dict[str, Any]:
    """Keyword arguments shared by ``predict`` and ``predict_future``."""
    ctx = log_context or {}
    return {
        "priority": priority,
        **{k: ctx.get(k) for k in ("trace_id", "job_id", "session_id", "photo_id", "worker_id", "provider")},
        "model_name": ctx.get("model"),
        "inference_extra_metadata": dict(metadata) if metadata else None,
    }


def stage3_inference_request_metadata(
    config: Mapping[str, Any],
    extra: Mapping[str, Any] | None = None,
    *,
    mode: str = "full",
) -> dict[str, Any]:
    """Attach Route-B transport constraints without leaking provider concerns into prompts.

    ``mode`` picks the image resolution sent to the cloud VLM: the fast pass only needs a
    quick rank, so it uses a smaller thumbnail than the full dimensional pass. Image tokens
    scale with pixel area, so this is the main cloud cost/latency lever.
    """
    out = dict(extra or {})
    out.setdefault("json_mode", True)
    model_cfg = config.get("model") if isinstance(config.get("model"), Mapping) else {}
    if "seed" not in out and model_cfg.get("seed") is not None:
        try:
            out["seed"] = int(model_cfg["seed"])
        except (TypeError, ValueError):
            pass
    route_b = ((config.get("stage3") or {}).get("route_b") or {})
    if not isinstance(route_b, Mapping) or not bool(route_b.get("enabled", False)):
        return out
    out["json_mode"] = True

    def _side(raw: Any, default: int) -> int:
        try:
            return max(640, min(2048, int(raw)))
        except (TypeError, ValueError):
            return default

    full_side = _side(route_b.get("thumbnail_max_side"), 1280)
    if str(mode).lower() == "fast":
        raw_fast = route_b.get("thumbnail_max_side_fast")
        out["vlm_thumbnail_max_side"] = (
            _side(raw_fast, min(896, full_side)) if raw_fast is not None else min(896, full_side)
        )
    else:
        out["vlm_thumbnail_max_side"] = full_side
    return out


def exception_retryable(exc: BaseException) -> bool:
    if isinstance(exc, (requests.Timeout, requests.ConnectionError, requests.exceptions.ChunkedEncodingError)):
        return True
    if isinstance(exc, requests.HTTPError):
        return getattr(getattr(exc, "response", None), "status_code", None) in _RETRYABLE_HTTP_CODES
    return False


def response_ok(response: Mapping[str, Any]) -> bool:
    return inference_status_ok(str(response.get("status") or ""))


def response_retryable(response: Mapping[str, Any]) -> bool:
    err = str(response.get("error") or "").lower()
    return not response_ok(response) and any(hint in err for hint in _RETRYABLE_ERROR_HINTS)


def response_degraded(response: Mapping[str, Any]) -> bool:
    return (
        bool(response.get("is_fallback"))
        or str(response.get("status") or "").strip().upper() == "DEGRADED"
        or bool((response.get("metadata") or {}).get("degraded"))
    )


def queue_observability(client: Any) -> dict[str, Any]:
    """Queue saturation snapshot, or ``{}`` when the client does not expose one."""
    snapshot = getattr(client, "inference_queue_observability", None)
    if not callable(snapshot):
        return {}
    try:
        return snapshot()
    except Exception:
        logging.getLogger(__name__).debug("inference_queue_observability failed", exc_info=True)
        return {}
