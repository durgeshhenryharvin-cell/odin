"""CRM catalog browsing — search courses, open a module/sub-module tree, sync.

Read-only against the Henry Harvin CRM. Everything is served from the local
cache written by services/crm.sync(); nothing here calls the CRM per request
except /api/crm/sync itself. See services/crm.py for the cache layout.
"""
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

import auth
from logs import get_logger
from services import crm as crmsvc
from services import crm_content as contentsvc
from services import crm_push as pushsvc
from services import crm_audit

router = APIRouter()
STATIC = Path(__file__).resolve().parent.parent / "static"
log = get_logger(__name__)


@router.get("/api/crm/status")
def crm_status(user: dict = Depends(auth.current_user)):
    """Last sync time and catalog size — drives the page's header strip."""
    return crmsvc.status()


@router.get("/api/crm/metrics")
def crm_metrics(user: dict = Depends(auth.current_user)):
    """Catalog-wide KPIs: CRM shape, Odin coverage, and generation ETA."""
    return crmsvc.metrics()


@router.get("/api/crm/courses")
def crm_courses(q: str = "", limit: int = 60, offset: int = 0,
                user: dict = Depends(auth.current_user)):
    """Search the cached catalog. `q` matches all terms against the course name."""
    return crmsvc.search(q=q, limit=min(max(limit, 1), 200), offset=max(offset, 0))


@router.get("/api/crm/course/{cid}")
def crm_course(cid: str, user: dict = Depends(auth.current_user)):
    """One course's full module → sub-module tree."""
    c = crmsvc.course(cid)
    if not c:
        raise HTTPException(404, "Course not in the cached catalog — try a sync.")
    return c


# ── CRM content — the files the CRM actually holds ──────────────────────────
# Unlike everything above, these hit the CRM LIVE (there is no catalog dump of
# content, and no bulk endpoint). services/crm_content.py caches each answer for
# a minute so expanding and collapsing a tree doesn't hammer it.
@router.get("/api/crm/content/course/{cid}")
def crm_content_course(cid: str, user: dict = Depends(auth.current_user)):
    """Files attached at module level under one CRM course."""
    return contentsvc.for_course(cid)


@router.get("/api/crm/content/submodule/{sid}")
def crm_content_submodule(sid: str, user: dict = Depends(auth.current_user)):
    """Files attached to one CRM sub-module."""
    return contentsvc.for_submodule(sid)


class ContentBatchReq(BaseModel):
    submodule_ids: list[int | str] = []


@router.post("/api/crm/content/submodules")
def crm_content_batch(req: ContentBatchReq, user: dict = Depends(auth.current_user)):
    """Content for a whole module's worth of sub-modules in one round trip.

    POST rather than GET because the id list routinely exceeds what belongs in a
    query string — a module can carry dozens of sub-modules."""
    return contentsvc.for_submodules(req.submodule_ids)


class LinkReq(BaseModel):
    course_id: str                       # Odin course id
    crm_course_id: int | str | None = None


@router.post("/api/crm/preview-link")
def crm_preview(req: LinkReq, user: dict = Depends(auth.require("upload"))):
    """Dry run: what linking would map, module by module. Writes nothing."""
    if req.crm_course_id is None:
        raise HTTPException(400, "crm_course_id is required")
    r = crmsvc.preview(req.course_id, req.crm_course_id)
    if not r.get("ok"):
        raise HTTPException(404, r.get("error", "Could not build a mapping."))
    return r


@router.post("/api/crm/link")
def crm_link(req: LinkReq, user: dict = Depends(auth.require("upload"))):
    """Store the CRM ids on an Odin course and every module / sub-module under it.

    Local-only — nothing is sent to the CRM."""
    if req.crm_course_id is None:
        raise HTTPException(400, "crm_course_id is required")
    r = crmsvc.link(req.course_id, req.crm_course_id)
    if not r.get("ok"):
        raise HTTPException(404, r.get("error", "Could not link."))
    rep = r.get("report") or {}
    crm_audit.record("link", user.get("email"), req.course_id, r.get("crm_course_name", ""),
                     r.get("crm_course_id"),
                     mapped={"modules": rep.get("mapped_modules"), "subs": rep.get("mapped_subs")})
    return r


@router.post("/api/crm/unlink")
def crm_unlink(req: LinkReq, user: dict = Depends(auth.require("upload"))):
    r = crmsvc.unlink(req.course_id)
    if not r.get("ok"):
        raise HTTPException(404, r.get("error", "Could not unlink."))
    crm_audit.record("unlink", user.get("email"), req.course_id, "")
    return r


@router.get("/api/crm/audit")
def crm_audit_log(user: dict = Depends(auth.require_admin), limit: int = 300):
    """Who pushed / linked what, and when. Admin-only."""
    return {"events": crm_audit.recent(min(max(limit, 1), 1000))}


class PushReq(BaseModel):
    course_id: str                       # Odin course id
    dry_run: bool = True
    force_new: bool = False              # create a SECOND CRM course, ignoring the link
    formats: list[str] = ["ppt"]        # deck file types to upload: "ppt" and/or "pdf"


@router.get("/api/crm/push-plan/{course_id}")
def crm_push_plan(course_id: str, force_new: bool = False, formats: str = "ppt",
                  user: dict = Depends(auth.require("upload"))):
    """What a push would create vs skip — no network call.

    force_new=1 plans the create-new variant: stored ids ignored, so everything
    counts as a create. `formats` is a comma list of deck types to upload
    ("ppt", "pdf")."""
    fmts = tuple(f for f in (formats or "ppt").split(",") if f in ("ppt", "pdf")) or ("ppt",)
    r = pushsvc.plan(course_id, force_new=force_new, formats=fmts)
    if not r.get("ok"):
        raise HTTPException(404, r.get("error", "Course not found."))
    return {**r, "enabled": pushsvc.settings.crm_push_enabled,
            "target": pushsvc.settings.crm_push_base}


@router.post("/api/crm/push")
def crm_push(req: PushReq, user: dict = Depends(auth.require("upload"))):
    """Create the missing course / module / sub-module rows in the CRM.

    Only creates nodes that don't already carry a CRM id, so it can't duplicate —
    unless force_new is set, which deliberately builds a whole new course in the CRM
    and re-uploads every deck under it.
    Real POSTs require ODIN_CRM_PUSH_ENABLED=1; otherwise this is forced to dry-run."""
    fmts = tuple(f for f in (req.formats or ["ppt"]) if f in ("ppt", "pdf")) or ("ppt",)
    r = pushsvc.push(req.course_id, dry_run=req.dry_run, force_new=req.force_new,
                     formats=fmts)
    if not r.get("ok") and r.get("error"):
        raise HTTPException(404, r["error"])
    if r.get("live"):        # log real writes only — a preview creates nothing
        pl = r.get("plan") or {}
        action = "push-new" if req.force_new else ("push-pdf" if fmts == ("pdf",) else "push")
        crm_audit.record(action, user.get("email"), req.course_id,
                         pl.get("course_title", ""), pl.get("crm_course_id"),
                         created=r.get("created"), ok=r.get("ok"), errors=r.get("errors"))
    return r


@router.post("/api/crm/sync")
def crm_sync(user: dict = Depends(auth.require("upload"))):
    """Re-pull the whole CRM catalog (~9 MB, 3–10s) and rewrite the cache.
    Gated on `upload` — it's the permission that already means 'may bring new
    curriculum into Odin'."""
    try:
        return {"ok": True, **crmsvc.sync()}
    except Exception as e:
        log.warning("CRM sync failed: %s", e)
        raise HTTPException(502, f"Could not reach the CRM: {e}")


@router.get("/catalog")
def catalog_page():
    # Page shell is public like /dashboard; the client-side guard redirects
    # anyone not signed in, and every data API above requires a session.
    return FileResponse(str(STATIC / "catalog.html"))


@router.get("/crm")
def crm_page():
    """CRM Content — the CRM-first view. Same public-shell / guarded-data pattern
    as /catalog above."""
    return FileResponse(str(STATIC / "crm.html"))
