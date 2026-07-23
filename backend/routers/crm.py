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


@router.get("/api/crm/push-plan/{course_id}")
def crm_push_plan(course_id: str, user: dict = Depends(auth.require("upload"))):
    """What a push would create vs skip — no network call."""
    r = pushsvc.plan(course_id)
    if not r.get("ok"):
        raise HTTPException(404, r.get("error", "Course not found."))
    return {**r, "enabled": pushsvc.settings.crm_push_enabled,
            "target": pushsvc.settings.crm_push_base}


@router.post("/api/crm/push")
def crm_push(req: PushReq, user: dict = Depends(auth.require("upload"))):
    """Create the missing course / module / sub-module rows in the CRM.

    Only creates nodes that don't already carry a CRM id, so it can't duplicate.
    Real POSTs require ODIN_CRM_PUSH_ENABLED=1; otherwise this is forced to dry-run."""
    r = pushsvc.push(req.course_id, dry_run=req.dry_run)
    if not r.get("ok") and r.get("error"):
        raise HTTPException(404, r["error"])
    if r.get("live"):        # log real writes only — a preview creates nothing
        pl = r.get("plan") or {}
        crm_audit.record("push", user.get("email"), req.course_id,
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
