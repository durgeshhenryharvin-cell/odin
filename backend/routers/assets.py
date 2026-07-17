"""Template engines, deck validate/render, downloads, and the dashboard page."""
import enginepath  # noqa: F401
import os
import traceback
from pathlib import Path

import render as rnd
from schema import validate
from templates import level_slide_estimates, list_engines

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse

import auth
import paths
from models import DeckReq

router = APIRouter()
STATIC = Path(__file__).resolve().parent.parent / "static"


@router.get("/api/engines")
def engines():
    """List selectable template/format engines for the frontend dropdown, plus the
    per-level slide estimate so the 'Est. slides' KPI can reflect level + theme."""
    return {"engines": list_engines(), "default": rnd.default_engine_id(),
            "slide_estimates": level_slide_estimates()}


@router.post("/api/validate")
def validate_deck(req: DeckReq):
    return validate(req.deck)


@router.post("/api/render")
def render_only(req: DeckReq, user: dict = Depends(auth.require("generate"))):
    try:
        pptx, pdf, pages = rnd.render_deck(req.deck, str(paths.DECKS_DIR), engine=req.engine)
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(500, f"Render failed: {e}")
    return {"ok": True, "pdf": os.path.basename(pdf), "pptx": os.path.basename(pptx),
            "pages": pages, "download_pdf": f"/api/download/{os.path.basename(pdf)}"}


@router.get("/api/download/{name}")
def download(name: str, user: dict = Depends(auth.require("download"))):
    if "/" in name or ".." in name:
        raise HTTPException(400, "bad name")
    path = paths.DECKS_DIR / name
    if not path.exists():
        raise HTTPException(404, "not found")
    return FileResponse(str(path), filename=name)


@router.get("/dashboard")
def dashboard():
    # Page shell is public like /admin; the client-side guard in dashboard.html
    # redirects non-admins, and the data API (/api/metrics) is admin-gated.
    return FileResponse(str(STATIC / "dashboard.html"))
