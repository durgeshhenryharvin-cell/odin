"""Rename a course — the stored title AND the banner on decks already rendered.

The course title is not just a label. Generation bakes it into every deck as
`deck["fellowship"]` (via paths.fellowship_label), and the engine prints that on
each slide, so a rename that only touched the record would leave every existing
PPTX/PDF showing the old name.

Re-rendering here is cheap and safe: it re-labels the STORED deck JSON and renders
it again — no model calls, no image sourcing (images are already attached to the
JSON), and the output filenames are built from the sub-module number + title, never
the course, so filenames, deck_index records and download links are all unchanged.

It still costs a LibreOffice conversion per deck (seconds each, and a course can
hold hundreds), so the re-render runs on a background thread and the caller polls
status(). The title itself is saved synchronously — that part is instant.
"""
import json
import threading

import enginepath  # noqa: F401  (must precede engine imports; sets sys.path)
import render as rnd          # deck JSON → formatted PPTX/PDF

import paths
import repositories
from logs import get_logger

log = get_logger(__name__)

# course_id → progress of the running/last re-render. In-memory by design: it is
# UI progress, not state worth persisting; a restart just means no progress to show
# while the titles on disk are already correct.
_JOBS: dict[str, dict] = {}
_LOCK = threading.Lock()


def deck_files(course_id: str) -> list:
    """Stored content JSONs for a course — one per generated deck."""
    return sorted(paths.GEN_DIR.glob(f"deck_{course_id}__*.json"))


def status(course_id: str) -> dict:
    with _LOCK:
        return dict(_JOBS.get(course_id) or
                    {"running": False, "done": 0, "total": 0, "failed": 0, "errors": []})


def _set(course_id: str, **kw) -> None:
    with _LOCK:
        _JOBS.setdefault(course_id, {"running": False, "done": 0, "total": 0,
                                     "failed": 0, "errors": []}).update(kw)


def _bump(course_id: str, key: str) -> None:
    with _LOCK:
        _JOBS[course_id][key] += 1


def rename(course_id: str, new_title: str, rerender: bool = True) -> dict:
    """Save the new course title, then re-render already-generated decks.

    Returns immediately: the title is persisted before this returns, the decks are
    re-rendered in the background. Poll status() for progress."""
    new_title = (new_title or "").strip()
    if not new_title:
        return {"ok": False, "error": "A course title cannot be empty."}
    if len(new_title) > 300:
        return {"ok": False, "error": "That title is too long (max 300 characters)."}

    rec = repositories.read_history_record(course_id)
    if not rec:
        return {"ok": False, "error": f"Odin course {course_id} not found."}
    old_title = rec.get("course_title", "")

    # Both stores must move together: the record is what the UI and the CRM push
    # read, the .title sidecar is what paths.load_course_title() (generation, the
    # download-all ZIP name) reads. Leaving one behind means the next deck is
    # generated under the old name.
    repositories.update_history_fields(course_id, {"course_title": new_title})
    try:
        (paths.CURRIC_DIR / f"{course_id}.title").write_text(new_title, encoding="utf-8")
    except Exception:
        log.exception("could not write the .title sidecar for %s", course_id)

    decks = deck_files(course_id)
    if not rerender or not decks:
        _set(course_id, running=False, done=0, total=0, failed=0, errors=[])
        return {"ok": True, "title": new_title, "old_title": old_title,
                "decks": 0, "rerender": False}

    with _LOCK:
        if (_JOBS.get(course_id) or {}).get("running"):
            return {"ok": False, "error": "A re-render is already running for this course."}
        _JOBS[course_id] = {"running": True, "done": 0, "total": len(decks),
                            "failed": 0, "errors": [], "title": new_title}
    threading.Thread(target=_rerender_worker, args=(course_id, new_title, decks),
                     daemon=True, name=f"odin-retitle-{course_id[:8]}").start()
    return {"ok": True, "title": new_title, "old_title": old_title,
            "decks": len(decks), "rerender": True}


def _rerender_worker(course_id: str, new_title: str, decks: list) -> None:
    label = paths.fellowship_label(new_title)
    for f in decks:
        try:
            deck = json.loads(f.read_text(encoding="utf-8"))
            deck["fellowship"] = label
            f.write_text(json.dumps(deck, indent=2, ensure_ascii=False), encoding="utf-8")
            # Same call generation makes, so the deck comes out byte-for-byte as it
            # would have if it had been generated under the new title.
            rnd.render_deck(deck, str(paths.DECKS_DIR), engine=deck.get("engine"))
            _bump(course_id, "done")
        except Exception as e:
            # One bad deck must not stop the rest — the others still need the new
            # banner. The JSON is already re-labelled either way, so a later
            # regeneration or retry picks it up.
            _bump(course_id, "failed")
            with _LOCK:
                _JOBS[course_id]["errors"].append(f"{f.stem}: {str(e)[:160]}")
            log.warning("retitle re-render failed for %s: %s", f.name, e)
    _set(course_id, running=False)
    log.info("retitle re-render finished for %s: %s", course_id, status(course_id))
