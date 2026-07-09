"""Completed decks: list per course + delete."""
from fastapi import APIRouter

import repositories as repo
from models import DeckRef
from services import generation as gensvc

router = APIRouter()


@router.get("/api/decks/{course_id}")
def decks(course_id: str):
    """Completed decks for a course, so the UI marks done sub-modules with ✓."""
    return {"decks": repo.list_course_decks(course_id)}


@router.post("/api/decks/delete")
def delete_deck(req: DeckRef):
    return gensvc.delete_deck(req.subnum, req.course_id)
