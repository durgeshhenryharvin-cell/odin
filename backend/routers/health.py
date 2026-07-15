"""Health / readiness."""
import enginepath  # noqa: F401
import generate as gen
import templates

from fastapi import APIRouter

import db as mongodb
import preflight
from services import generation as gensvc

router = APIRouter()


@router.get("/api/health")
def health():
    return {"status": "ok", "version": "0.2.0", "model": gen.MODEL,
            "engine": templates.default_engine_id(), "ready": gensvc.cli_ok(),
            "reference": "gold Module 3", "mongo": mongodb.status()}


@router.get("/api/preflight")
def preflight_check():
    """Environment doctor — reports whether each external dependency (claude CLI,
    libreoffice, pdfinfo, mongodb) is available on THIS machine. Use it right after
    a fresh checkout to see what still needs installing."""
    checks = preflight.check_environment()
    return {"ok": all(c["ok"] for c in checks if c["required"]), "checks": checks}


@router.get("/api/providers")
def providers():
    """Live status of each generation backend (Claude CLI + local Odin model),
    so the UI's provider switch can show what's actually available."""
    return {"providers": gensvc.provider_status(), "default": "claude"}
