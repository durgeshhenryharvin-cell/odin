"""Odin v2 — filesystem layout + pure path/format helpers.

All the `generated/` directories and the functions that turn a (course_id, subnum)
into a stable file path live here. No engine, no Mongo, no runtime state — just
paths and small pure helpers, so any module can import this safely.
"""
import json
from pathlib import Path

# generated/ is the on-disk store (gitignored). Kept as the render pipeline's
# source of truth; Mongo mirrors it (see db.py / repositories.py).
GEN_DIR = Path(__file__).resolve().parent.parent / "generated"
GEN_DIR.mkdir(exist_ok=True)
DECKS_DIR = GEN_DIR / "decks"
DECKS_DIR.mkdir(exist_ok=True)
CURRIC_DIR = GEN_DIR / "curricula"   # full curriculum text, kept server-side
CURRIC_DIR.mkdir(exist_ok=True)
HISTORY_DIR = GEN_DIR / "history"    # parsed course outlines (parse ONCE)
HISTORY_DIR.mkdir(exist_ok=True)
JOBS_DIR = GEN_DIR / "jobs"          # resumable-job sidecars
JOBS_DIR.mkdir(exist_ok=True)
DECKIDX_DIR = GEN_DIR / "deck_index"  # completed-deck records (per course+subnum)
DECKIDX_DIR.mkdir(exist_ok=True)
CRM_DIR = GEN_DIR / "crm"            # cached Henry Harvin CRM catalog (read-only pull)
CRM_DIR.mkdir(exist_ok=True)
CRM_COURSES_DIR = CRM_DIR / "courses"  # one module/sub-module tree per CRM course id
CRM_COURSES_DIR.mkdir(exist_ok=True)
CRM_INDEX = CRM_DIR / "index.json"   # light id/name/counts list — what search reads


def key(course_id: str | None, subnum: str) -> str:
    """Stable per-deck identity = course_id + sub-module number. Two DIFFERENT
    courses that share a sub-module number (e.g. both '1.1') get different files
    and independent state. `none` stands in for a missing course_id."""
    return f"{(course_id or 'none')}__{subnum.replace('.', '_')}"


def history_path(course_id: str) -> Path:
    return HISTORY_DIR / f"{course_id}.json"


def deck_path(k: str) -> Path:
    return GEN_DIR / f"deck_{k}.json"


def partial_path(k: str) -> Path:
    return GEN_DIR / f"deck_{k}_partial.json"


def job_path(k: str) -> Path:
    return JOBS_DIR / f"{k}.json"


def deckidx_path(course_id: str | None, subnum: str) -> Path:
    return DECKIDX_DIR / f"{(course_id or 'none')}__{subnum.replace('.', '_')}.json"


def load_curriculum(course_id: str | None) -> str:
    """Return the stored curriculum text for a course_id, or '' if none."""
    if not course_id:
        return ""
    p = CURRIC_DIR / f"{course_id}.txt"
    try:
        return p.read_text(encoding="utf-8") if p.exists() else ""
    except Exception:
        return ""


def load_course_title(course_id: str | None) -> str:
    if not course_id:
        return ""
    p = CURRIC_DIR / f"{course_id}.title"
    try:
        return p.read_text(encoding="utf-8").strip() if p.exists() else ""
    except Exception:
        return ""


def load_level(course_id: str | None, default: str = "isced8") -> str:
    """The ISCED course level tagged at parse time, or `default` if none/unknown."""
    if not course_id:
        return default
    try:
        import json
        rec = json.loads(history_path(course_id).read_text(encoding="utf-8"))
        lvl = rec.get("level")
        return lvl if isinstance(lvl, str) and lvl else default
    except Exception:
        return default


def fellowship_label(course_title: str) -> str:
    """Turn a parsed course title into the banner's '… Fellowship in X' label,
    dropping any leading 'Swiss IMR by Henry Harvin' so the banner isn't doubled."""
    t = (course_title or "").strip()
    i = t.lower().find("fellowship")
    return t[i:].strip() if i != -1 else t


def deck_quality(deck: dict) -> dict:
    """Content-quality snapshot for the dashboard (from the finished deck)."""
    slides = [sl for s in deck.get("sections", []) for sl in s.get("slides", [])]
    n = len(slides) or 1
    cites = sum(1 for sl in slides if sl.get("src"))
    nums = sum(1 for sl in slides if any(any(c.isdigit() for c in b)
                                         for b in sl.get("bullets", [])))
    pearls = sum(1 for sl in slides if (sl.get("pearl") or {}).get("body"))
    imgs = sum(1 for sl in slides if sl.get("image"))
    cite_pct, num_pct, pearl_pct = (round(100 * x / n) for x in (cites, nums, pearls))
    quality = round((cite_pct + num_pct + pearl_pct) / 3)   # 0–100 composite
    return {"slides": len(slides), "cite_pct": cite_pct, "num_pct": num_pct,
            "pearl_pct": pearl_pct, "images": imgs, "quality": quality}
