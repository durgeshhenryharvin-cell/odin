"""Odin v2 — data access for curricula + completed-deck records.

Wraps the filesystem store and mirrors to Mongo, so routers/services don't touch
files or Mongo directly. (Deck/job lifecycle during generation lives in
services/generation.py, which owns the runtime state.)
"""
import json
from datetime import datetime

import paths
import db as mongodb
from logs import get_logger

log = get_logger(__name__)


# ── curricula (parsed outlines + full text) ─────────────────────────────────
def read_history_record(course_id: str) -> dict | None:
    p = paths.history_path(course_id)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text())
    except Exception:
        return None


def save_parsed(course_id: str, result: dict, text: str, filename: str,
                parser_version: int) -> dict:
    """Persist a freshly-parsed curriculum: full text + title + outline record,
    and mirror to Mongo. Returns the stored record."""
    (paths.CURRIC_DIR / f"{course_id}.txt").write_text(text, encoding="utf-8")
    (paths.CURRIC_DIR / f"{course_id}.title").write_text(
        result.get("course_title", ""), encoding="utf-8")
    record = {**result, "filename": filename, "parser_version": parser_version,
              "parsed_at": datetime.now().strftime("%Y-%m-%d %H:%M")}
    paths.history_path(course_id).write_text(json.dumps(record, ensure_ascii=False))
    mongodb.save_curriculum(course_id, record, text)   # best-effort mirror
    return record


def update_history_fields(course_id: str, fields: dict) -> None:
    """Patch a few fields on a stored curriculum record (file + Mongo mirror)."""
    p = paths.history_path(course_id)
    try:
        rec = json.loads(p.read_text())
    except Exception:
        return
    rec.update(fields)
    p.write_text(json.dumps(rec, ensure_ascii=False))
    try:
        mongodb.save_curriculum(course_id, rec, None)   # best-effort mirror
    except Exception:
        pass


def list_history() -> list[dict]:
    out = []
    for f in paths.HISTORY_DIR.glob("*.json"):
        try:
            r = json.loads(f.read_text())
        except Exception:
            continue
        mods = r.get("modules", []) or []
        out.append({
            "course_id": r.get("course_id"),
            "course_title": r.get("course_title", ""),
            "filename": r.get("filename", ""),
            "level": r.get("level", ""),
            "modules": len(mods),
            "subs": sum(len(m.get("subs", []) or []) for m in mods),
            "parsed_at": r.get("parsed_at", ""),
        })
    out.sort(key=lambda x: x.get("parsed_at") or "", reverse=True)
    return out


def delete_history(course_id: str):
    for p in (paths.history_path(course_id),
              paths.CURRIC_DIR / f"{course_id}.txt",
              paths.CURRIC_DIR / f"{course_id}.title"):
        try:
            p.unlink()
        except Exception:
            pass


# ── completed-deck index (per course) ───────────────────────────────────────
def list_course_decks(course_id: str) -> list[dict]:
    out = []
    for f in paths.DECKIDX_DIR.glob(f"{course_id}__*.json"):
        try:
            out.append(json.loads(f.read_text()))
        except Exception:
            pass
    return out
