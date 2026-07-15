"""Monitoring metrics: aggregated summary + a non-destructive baseline reset."""
import enginepath  # noqa: F401
from datetime import datetime

import metrics
from fastapi import APIRouter, Depends

import auth
import paths

router = APIRouter()
_BASELINE = paths.GEN_DIR / "metrics_since.txt"


def _get_baseline() -> str | None:
    try:
        return (_BASELINE.read_text(encoding="utf-8").strip() or None)
    except Exception:
        return None


@router.get("/api/metrics")
def metrics_summary(all: bool = False, user: dict = Depends(auth.require_admin)):
    """Aggregated metrics (admin only). Defaults to counts since the last Reset
    baseline; pass ?all=true for all-time."""
    return metrics.summarize(since=None if all else _get_baseline())


@router.post("/api/metrics/reset")
def metrics_reset(user: dict = Depends(auth.require_admin)):
    """Set the monitoring baseline to now (non-destructive: full log kept)."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        _BASELINE.write_text(now, encoding="utf-8")
    except Exception:
        pass
    return {"ok": True, "since": now}
