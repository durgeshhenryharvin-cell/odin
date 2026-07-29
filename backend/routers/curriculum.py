"""Curriculum: upload+parse (deterministic), and the parsed-outline history."""
import enginepath  # noqa: F401
import hashlib
import io

import metrics
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pypdf import PdfReader

import auth
import repositories as repo
from lang_lesson import CEFR_LEVELS
from models import CourseRef, TitleReq
from services import parsing
from services import retitle as retitlesvc

router = APIRouter()

# A course level is one value named on either ladder: the ISCED 2011 academic ladder
# (0–9), or — for a language course — the CEFR proficiency ladder (A1–C2), whose ids
# come from the engine that defines them. Both must be accepted here: an unknown
# level is silently rewritten to DEFAULT_LEVEL below, so a ladder missing from this
# set would turn a beginner course into a doctoral one with no error shown.
LEVELS = {f"isced{n}" for n in range(10)} | {cid for cid, _ in CEFR_LEVELS}
DEFAULT_LEVEL = "isced8"


@router.post("/api/parse")
async def parse(file: UploadFile = File(...), force: bool = False,
                level: str = Form(DEFAULT_LEVEL),
                user: dict = Depends(auth.require("upload"))):
    level = level if level in LEVELS else DEFAULT_LEVEL
    raw = await file.read()
    try:
        reader = PdfReader(io.BytesIO(raw))
        text = "\n".join(p.extract_text() or "" for p in reader.pages)
    except Exception as e:
        raise HTTPException(400, f"Could not read PDF: {e}")
    if len(text.strip()) < 40:
        raise HTTPException(422, "No extractable text (scanned image?).")

    # course_id = hash of the PDF text → the SAME curriculum maps to the same
    # record. Return the cached outline unless the parser version changed.
    course_id = hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]
    if not force:
        rec = repo.read_history_record(course_id)
        if rec and rec.get("parser_version") == parsing.PARSER_VERSION:
            rec["cached"] = True
            # Re-parsing the same PDF with a different level updates the tag.
            if rec.get("level") != level:
                rec["level"] = level
                repo.update_history_fields(course_id, {"level": level})
            # This user also uploaded it → they now own/see it in their history.
            repo.add_course_owner(course_id, user.get("email"))
            metrics.set_context(course_id=course_id, course=rec.get("course_title"))
            metrics.record("parse_cached")
            return rec

    metrics.set_context(course_id=course_id)
    result = parsing.parse_curriculum_text(text)
    if not result["modules"]:
        raise HTTPException(422, "No 'Module N' headings found — is this a "
                                 "Module/Sub-Module curriculum PDF?")
    try:
        metrics.record("parse_code")   # deterministic parse (0 tokens)
    except Exception:
        pass
    result["course_id"] = course_id
    result["cached"] = False
    result["level"] = level
    # Every bullet IS a sub-module, so counts should match exactly. A shortfall
    # means pypdf mangled the table — surface it rather than silently truncate.
    src_bullets = parsing.count_bullets(text)
    got_subs = sum(len(m.get("subs", []) or []) for m in result["modules"])
    if src_bullets and got_subs < src_bullets:
        result["parse_warning"] = (
            f"Extracted {got_subs} sub-modules but the curriculum lists {src_bullets} "
            f"bulleted items — {src_bullets - got_subs} may be missing (PDF layout).")
    try:
        repo.save_parsed(course_id, result, text, file.filename,
                         parsing.PARSER_VERSION, owner=user.get("email"))
    except Exception:
        result["course_id"] = None
    return result


@router.get("/api/history")
def history(user: dict = Depends(auth.current_user)):
    """Previously-parsed curricula. A user sees only their own courses; an admin
    sees every course (each tagged with its owner)."""
    return {"courses": repo.list_history(email=user.get("email"),
                                         is_admin=user.get("is_admin", False))}


@router.get("/api/history/{course_id}")
def history_get(course_id: str, user: dict = Depends(auth.current_user)):
    if not repo.user_owns_course(course_id, user.get("email"), user.get("is_admin", False)):
        raise HTTPException(403, "This course belongs to another user.")
    rec = repo.read_history_record(course_id)
    if rec is None:
        raise HTTPException(404, "not in history")
    return rec


@router.post("/api/history/{course_id}/title")
def history_set_title(course_id: str, req: TitleReq,
                      user: dict = Depends(auth.require("upload"))):
    """Rename a course. Saves the title, then re-renders decks already generated so
    their banner shows the new name — poll the title-status endpoint for progress.

    Gated on `upload`, the permission that already means 'may change what a course
    is', and on owning the course."""
    if not repo.user_owns_course(course_id, user.get("email"), user.get("is_admin", False)):
        raise HTTPException(403, "This course belongs to another user.")
    r = retitlesvc.rename(course_id, req.title, rerender=req.rerender)
    if not r.get("ok"):
        raise HTTPException(400, r.get("error", "Could not rename this course."))
    return r


@router.get("/api/history/{course_id}/title-status")
def history_title_status(course_id: str, user: dict = Depends(auth.current_user)):
    """Progress of the re-render kicked off by a rename (done/total/failed)."""
    if not repo.user_owns_course(course_id, user.get("email"), user.get("is_admin", False)):
        raise HTTPException(403, "This course belongs to another user.")
    return retitlesvc.status(course_id)


@router.post("/api/history/delete")
def history_delete(req: CourseRef, user: dict = Depends(auth.current_user)):
    if not repo.user_owns_course(req.course_id, user.get("email"), user.get("is_admin", False)):
        raise HTTPException(403, "This course belongs to another user.")
    repo.delete_history(req.course_id)
    return {"ok": True}
