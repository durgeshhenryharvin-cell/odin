"""Template engines, deck validate/render, downloads, and the dashboard page."""
import enginepath  # noqa: F401
import base64
import hashlib
import hmac
import os
import time
import traceback
import urllib.parse
from pathlib import Path

import render as rnd
from schema import validate
from templates import level_slide_estimates, list_engines

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse

import auth
import paths
from config import settings
from models import DeckReq, PreviewReq

router = APIRouter()
STATIC = Path(__file__).resolve().parent.parent / "static"

# Microsoft's hosted Office viewer. It downloads the file named by ?src= (which
# must be URL-encoded and publicly reachable) and renders it the way PowerPoint
# would — so users who open decks in real PowerPoint can preview that layout.
OFFICE_EMBED = "https://view.officeapps.live.com/op/embed.aspx?src="


def _safe_deck_name(name: str) -> str:
    """Reject anything that isn't a plain basename inside DECKS_DIR."""
    if not name or "/" in name or "\\" in name or ".." in name:
        raise HTTPException(400, "bad name")
    return name


def _mint_preview_token(name: str) -> str:
    """Sign `name` + an expiry into an unguessable, tamper-proof token. The token
    is what appears in the public (login-free) preview URL, so it both authorizes
    the fetch and bounds it to one file for a short window."""
    exp = int(time.time()) + max(60, settings.preview_ttl)
    payload = f"{name}|{exp}".encode("utf-8")
    body = base64.urlsafe_b64encode(payload).rstrip(b"=")
    sig = hmac.new(settings.preview_secret.encode("utf-8"), body, hashlib.sha256).digest()
    sig = base64.urlsafe_b64encode(sig).rstrip(b"=")
    return f"{body.decode()}.{sig.decode()}"


def _verify_preview_token(token: str) -> str:
    """Reverse of `_mint_preview_token`. Returns the filename if the signature is
    valid and unexpired; raises 403/410 otherwise."""
    try:
        body_s, sig_s = token.split(".", 1)
        body = body_s.encode("utf-8")
        want = hmac.new(settings.preview_secret.encode("utf-8"), body, hashlib.sha256).digest()
        got = base64.urlsafe_b64decode(sig_s + "=" * (-len(sig_s) % 4))
    except Exception:
        raise HTTPException(403, "bad token")
    if not hmac.compare_digest(want, got):
        raise HTTPException(403, "bad token")
    try:
        name, exp = base64.urlsafe_b64decode(body + b"=" * (-len(body) % 4)).decode().split("|", 1)
    except Exception:
        raise HTTPException(403, "bad token")
    if time.time() > int(exp):
        raise HTTPException(410, "link expired")
    return _safe_deck_name(name)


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


@router.get("/api/preview/{name}")
def preview_pdf(name: str, user: dict = Depends(auth.require("download"))):
    """Serve a rendered PDF INLINE (not as an attachment) so the browser renders it
    in an <iframe> for viewing without downloading. Same auth as /api/download."""
    name = _safe_deck_name(name)
    if not name.lower().endswith(".pdf"):
        raise HTTPException(400, "not a PDF")
    path = paths.DECKS_DIR / name
    if not path.exists():
        raise HTTPException(404, "not found")
    # `inline` (not `attachment`) tells the browser to render the PDF in the
    # <iframe> instead of downloading it. filename is required for Starlette to
    # emit the Content-Disposition header at all.
    return FileResponse(str(path), media_type="application/pdf",
                        filename=name, content_disposition_type="inline")


@router.post("/api/decks/pptx-preview")
def pptx_preview(req: PreviewReq, user: dict = Depends(auth.require("download"))):
    """Mint a Microsoft Office Online viewer URL for a rendered .pptx so it can be
    previewed exactly as PowerPoint renders it (not the LibreOffice PDF). Returns
    the embed URL to drop into an <iframe>. Requires ODIN_PUBLIC_BASE_URL to be set,
    because Microsoft's servers fetch the file over the public internet."""
    if not settings.public_base_url:
        raise HTTPException(
            409,
            "PowerPoint preview is not configured. Set ODIN_PUBLIC_BASE_URL to this "
            "server's public https URL so Microsoft's viewer can fetch the file.")
    name = _safe_deck_name(req.name)
    if not name.lower().endswith((".pptx", ".ppt")):
        raise HTTPException(400, "not a PowerPoint file")
    if not (paths.DECKS_DIR / name).exists():
        raise HTTPException(404, "not found")
    token = _mint_preview_token(name)
    public_url = f"{settings.public_base_url}/api/pubdeck/{token}"
    embed_url = OFFICE_EMBED + urllib.parse.quote(public_url, safe="")
    return {"embed_url": embed_url, "expires_in": max(60, settings.preview_ttl)}


@router.get("/api/pubdeck/{token}")
def pubdeck(token: str):
    """PUBLIC, login-free download of a single .pptx behind a signed, short-lived
    token. This is the URL handed to Microsoft's Office Online viewer — it is NOT
    auth-gated (Microsoft's servers can't log in), so access is bounded entirely by
    the token's signature and expiry. Anyone with the link can fetch the file until
    it expires; keep ODIN_PREVIEW_TTL short for sensitive content."""
    name = _verify_preview_token(token)
    path = paths.DECKS_DIR / name
    if not path.exists():
        raise HTTPException(404, "not found")
    return FileResponse(
        str(path), filename=name,
        media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation")


@router.get("/dashboard")
def dashboard():
    # Page shell is public like /admin; the client-side guard in dashboard.html
    # redirects non-admins, and the data API (/api/metrics) is admin-gated.
    return FileResponse(str(STATIC / "dashboard.html"))
