"""Completed decks: list per course + delete + bundle-download."""
import enginepath  # noqa: F401  (puts engine/ on sys.path for `metrics`)
import os
import re
import tempfile
import zipfile

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

import auth
import metrics
import paths
import repositories as repo
from models import DeckRef
from services import generation as gensvc

router = APIRouter()


@router.get("/api/decks/{course_id}")
def decks(course_id: str, user: dict = Depends(auth.current_user)):
    """Completed decks for a course, so the UI marks done sub-modules with ✓.

    Scoped: a user sees decks only for a course they own; an admin sees any.
    `avg_deck_ms` (mean real generation time per deck) feeds the Course-outline
    ETA badges — per module and course total."""
    if not repo.user_owns_course(course_id, user.get("email"), user.get("is_admin", False)):
        raise HTTPException(403, "This course belongs to another user.")
    return {"decks": repo.list_course_decks(course_id),
            "avg_deck_ms": metrics.avg_deck_ms()}


def _course_slug(course_id: str) -> str:
    """A filesystem-safe folder/zip name from the course title (fallback: id)."""
    title = paths.load_course_title(course_id) or f"course_{course_id}"
    s = re.sub(r"[^\w\s-]", "", title).strip()
    s = re.sub(r"\s+", "_", s)
    return (s or f"course_{course_id}")[:80]


def _subkey(rec: dict) -> list:
    """Sort key so '2.1' precedes '11.4' (numeric, not lexical)."""
    nums = re.findall(r"\d+", rec.get("subnum", ""))
    return [int(n) for n in nums] or [0]


@router.get("/api/decks/{course_id}/download-all")
def download_all(course_id: str, user: dict = Depends(auth.require("download"))):
    """Bundle every generated deck (PDF + PPTX) for a course into ONE zip.

    Scoped to the course owner (admins may download any).
    All files sit inside a single course-named folder in the archive, so it
    extracts as one tidy folder. Built to a temp file and streamed, then the
    temp file is removed once the response finishes."""
    if not repo.user_owns_course(course_id, user.get("email"), user.get("is_admin", False)):
        raise HTTPException(403, "This course belongs to another user.")
    records = repo.list_course_decks(course_id)
    if not records:
        raise HTTPException(404, "No generated decks for this course yet.")
    records.sort(key=_subkey)
    folder = _course_slug(course_id)

    tmp = tempfile.NamedTemporaryFile(prefix="odin_course_", suffix=".zip", delete=False)
    added = 0
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            for r in records:
                for fn in (r.get("pdf"), r.get("pptx")):
                    if not fn or "/" in fn or ".." in fn:
                        continue
                    p = paths.DECKS_DIR / fn
                    if p.exists():
                        z.write(str(p), arcname=f"{folder}/{fn}")
                        added += 1
        tmp.close()
    except Exception:
        tmp.close()
        try:
            os.unlink(tmp.name)
        except OSError:
            pass
        raise
    if not added:
        os.unlink(tmp.name)
        raise HTTPException(404, "Deck files are missing on disk — try regenerating.")
    return FileResponse(tmp.name, media_type="application/zip",
                        filename=f"{folder}.zip",
                        background=BackgroundTask(os.unlink, tmp.name))


@router.post("/api/decks/delete")
def delete_deck(req: DeckRef, user: dict = Depends(auth.current_user)):
    if not repo.user_owns_course(req.course_id, user.get("email"), user.get("is_admin", False)):
        raise HTTPException(403, "This course belongs to another user.")
    return gensvc.delete_deck(req.subnum, req.course_id)
