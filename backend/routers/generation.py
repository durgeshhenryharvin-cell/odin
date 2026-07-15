"""Generation: live SSE, background batch, job control. Thin HTTP glue over
services.generation (which owns the runtime state)."""
from fastapi import APIRouter, Depends

import auth
from models import CourseGenReq, DiscardReq, GenReq, StopReq
from services import generation as gensvc

router = APIRouter()


@router.post("/api/generate-stream")
async def generate_stream(req: GenReq, user: dict = Depends(auth.require("generate"))):
    req.owner = user.get("email")
    return await gensvc.generate_stream(req)


@router.post("/api/generate-course")
def generate_course(req: CourseGenReq, user: dict = Depends(auth.require("generate"))):
    return gensvc.queue_course(req, owner=user.get("email"))


@router.post("/api/generate-course/clear-queue")
def generate_course_clear_queue():
    return gensvc.clear_queue()


@router.post("/api/generate-course/stop")
def generate_course_stop():
    return gensvc.stop_batch()


@router.post("/api/stop")
def stop(req: StopReq):
    return gensvc.stop_one(req.subnum, req.course_id)


@router.get("/api/status/{subnum}")
def status(subnum: str, course_id: str | None = None):
    return gensvc.status(subnum, course_id)


@router.get("/api/jobs")
def jobs(user: dict = Depends(auth.current_user)):
    all_jobs = gensvc.list_jobs()
    if user.get("is_admin"):
        return {"jobs": all_jobs}
    email = user.get("email")
    return {"jobs": [j for j in all_jobs if j.get("owner") == email]}


@router.post("/api/discard")
def discard(req: DiscardReq):
    gensvc.discard(req.subnum, req.course_id)
    return {"ok": True}


@router.post("/api/jobs/clear")
def jobs_clear():
    return gensvc.clear_all_jobs()
