"""Shared HTTP security helpers: path allowlists, ops auth, CORS, rate limits."""
from __future__ import annotations

import ipaddress
import logging
import os
from pathlib import Path
from typing import Optional, Sequence

from fastapi import Header, HTTPException, Request

logger = logging.getLogger(__name__)


def path_is_under_roots(abs_path: Path, roots: Sequence[Path]) -> bool:
    """True when ``abs_path`` resolves under one of ``roots`` (symlink-aware).

    Works for existing files/dirs and for not-yet-created paths (uses resolved string).
    """
    try:
        p = abs_path.expanduser().resolve(strict=False)
    except OSError:
        return False
    try:
        p_real = os.path.realpath(p) if p.exists() else os.path.normpath(str(p))
    except OSError:
        p_real = os.path.normpath(str(p))

    for root in roots:
        try:
            r = root.expanduser().resolve(strict=False)
        except OSError:
            continue
        try:
            p.relative_to(r)
            return True
        except ValueError:
            pass
        try:
            r_real = os.path.realpath(r) if r.exists() else os.path.normpath(str(r))
        except OSError:
            continue
        if p_real == r_real or p_real.startswith(r_real + os.sep):
            return True
    return False


def is_loopback_host(host: str | None) -> bool:
    if not host:
        return False
    h = host.strip().lower()
    if h in {"localhost", "127.0.0.1", "::1", "testclient"}:
        return True
    try:
        return ipaddress.ip_address(h.split("%")[0]).is_loopback
    except ValueError:
        return False


def cors_allow_origins() -> list[str]:
    """Explicit CORS origins (never ``*`` with credentials)."""
    raw = (os.environ.get("LIVEHOUSE_CORS_ORIGINS") or "").strip()
    if raw:
        return [x.strip() for x in raw.split(",") if x.strip()]
    lab = (os.environ.get("LIVEHOUSE_LAB_URL") or "http://127.0.0.1:3000").rstrip("/")
    origins = [lab, "http://127.0.0.1:3000", "http://localhost:3000"]
    # Dedupe preserving order.
    seen: set[str] = set()
    out: list[str] = []
    for o in origins:
        if o not in seen:
            seen.add(o)
            out.append(o)
    return out


def ops_token_configured() -> str:
    return (
        (os.environ.get("LIVEHOUSE_OPS_TOKEN") or "").strip()
        or (os.environ.get("LIVEHOUSE_INFRA_TOKEN") or "").strip()
    )


def _bearer(authorization: Optional[str]) -> str:
    if not authorization:
        return ""
    parts = authorization.split(None, 1)
    if len(parts) == 2 and parts[0].lower() == "bearer":
        return parts[1].strip()
    return authorization.strip()


def require_ops_auth(
    request: Request,
    x_livehouse_ops_token: Optional[str] = Header(default=None, alias="X-Livehouse-Ops-Token"),
    x_luma_token: Optional[str] = Header(default=None, alias="X-Luma-Token"),
    authorization: Optional[str] = Header(default=None),
) -> None:
    """Gate mutating ops / infra routes.

    - If ``LIVEHOUSE_OPS_TOKEN`` / ``LIVEHOUSE_INFRA_TOKEN`` is set → require matching header.
    - Else allow only loopback (or ``LIVEHOUSE_ALLOW_INSECURE_LOCAL=1``).
    """
    expected = ops_token_configured()
    provided = (
        (x_livehouse_ops_token or "").strip()
        or (x_luma_token or "").strip()
        or _bearer(authorization)
    )
    if expected:
        if provided != expected:
            raise HTTPException(status_code=401, detail="invalid or missing ops token")
        return

    client_host = request.client.host if request.client else None
    allow_insecure = (os.environ.get("LIVEHOUSE_ALLOW_INSECURE_LOCAL") or "").strip() in {
        "1",
        "true",
        "TRUE",
        "yes",
        "YES",
    }
    if allow_insecure or is_loopback_host(client_host):
        return
    raise HTTPException(
        status_code=401,
        detail="set LIVEHOUSE_OPS_TOKEN for non-local infra/ops access",
    )


def require_ingest_auth(
    request: Request,
    x_luma_token: Optional[str] = Header(default=None, alias="X-Luma-Token"),
) -> None:
    """Fail-closed ingest auth unless explicitly opened for local demos."""
    expected = (os.environ.get("LIVEHOUSE_INGEST_TOKEN") or "").strip()
    provided = (x_luma_token or "").strip()
    if expected:
        if provided != expected:
            raise HTTPException(status_code=401, detail="invalid or missing X-Luma-Token")
        return

    client_host = request.client.host if request.client else None
    allow_insecure = (os.environ.get("LIVEHOUSE_ALLOW_INSECURE_LOCAL") or "").strip() in {
        "1",
        "true",
        "TRUE",
        "yes",
        "YES",
    }
    if allow_insecure or is_loopback_host(client_host):
        logger.warning(
            "ingest auth open (no LIVEHOUSE_INGEST_TOKEN); client=%s",
            client_host,
        )
        return
    raise HTTPException(
        status_code=503,
        detail="LIVEHOUSE_INGEST_TOKEN is not configured",
    )
