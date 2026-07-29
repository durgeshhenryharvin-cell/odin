"""Odin v2 — API request models (pydantic).

Centralized so routers and services share one definition of each payload.
"""
from pydantic import BaseModel


class GenReq(BaseModel):
    subnum: str
    title: str
    topics: list[str] = []
    curriculum_text: str = ""
    course_id: str | None = None   # server-side curriculum handle from /api/parse
    fellowship: str | None = None  # course banner override; else derived from course title
    provider: str = "claude"       # model backend: "claude" (CLI) or "local" (self-hosted Odin, WIP)
    model: str | None = None
    engine: str | None = None      # template/format engine id (from the frontend dropdown)
    render: bool = True            # also render to PPTX/PDF when generation+validation pass
    resume: bool = False           # continue from a stopped run's saved progress
    img_agent: bool = True         # Option 1 — token-free image agent (default ON)
    img_ai: bool = False           # Option 2 — AI vision-verified images (costs tokens)
    owner: str | None = None       # email of the user who initiated it (audit / "my decks")


class SubItem(BaseModel):
    subnum: str
    title: str
    topics: list[str] = []
    engine: str | None = None      # per-sub-module template override (else course default)


class CourseGenReq(BaseModel):
    subs: list[SubItem]
    course_id: str | None = None
    fellowship: str | None = None
    provider: str = "claude"       # model backend: "claude" (CLI) or "local" (self-hosted Odin, WIP)
    model: str | None = None
    engine: str | None = None      # template/format engine id for the whole course
    render: bool = True
    img_agent: bool = True
    img_ai: bool = False
    skip_completed: bool = True     # don't re-generate decks already finished


class CourseRef(BaseModel):
    course_id: str


class StopReq(BaseModel):
    subnum: str
    course_id: str | None = None   # scope to the right course (two courses may share '1.1')


class DiscardReq(BaseModel):
    subnum: str
    course_id: str | None = None


class DeckRef(BaseModel):
    course_id: str | None = None
    subnum: str


class DeckReq(BaseModel):
    deck: dict
    engine: str | None = None      # template/format engine id (else deck["engine"]/default)


class PreviewReq(BaseModel):
    name: str                      # basename of a rendered .pptx under generated/decks/


class TitleReq(BaseModel):
    title: str
    rerender: bool = True          # also re-render existing decks under the new title
