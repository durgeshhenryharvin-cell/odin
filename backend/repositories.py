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
                parser_version: int, owner: str | None = None) -> dict:
    """Persist a freshly-parsed curriculum: full text + title + outline record,
    and mirror to Mongo. Returns the stored record. `owner` (the parsing user's
    email) is recorded so each user sees only their own courses."""
    (paths.CURRIC_DIR / f"{course_id}.txt").write_text(text, encoding="utf-8")
    (paths.CURRIC_DIR / f"{course_id}.title").write_text(
        result.get("course_title", ""), encoding="utf-8")
    record = {**result, "filename": filename, "parser_version": parser_version,
              "owner": owner, "owners": [owner] if owner else [],
              "parsed_at": datetime.now().strftime("%Y-%m-%d %H:%M")}
    paths.history_path(course_id).write_text(json.dumps(record, ensure_ascii=False))
    mongodb.save_curriculum(course_id, record, text)   # best-effort mirror
    return record


def course_owners(course_id: str) -> list[str]:
    """Emails that own a course (parsed it). Tolerates legacy single-`owner`."""
    rec = read_history_record(course_id)
    if not rec:
        return []
    owners = rec.get("owners")
    if owners is None:
        owners = [rec["owner"]] if rec.get("owner") else []
    return [o for o in owners if o]


def add_course_owner(course_id: str, owner: str | None) -> None:
    """Record that `owner` has also parsed this (content-hashed) curriculum, so two
    users who upload the same PDF each see it in their own history."""
    if not owner:
        return
    owners = course_owners(course_id)
    if owner not in owners:
        owners.append(owner)
        update_history_fields(course_id, {"owners": owners})


def user_owns_course(course_id: str, email: str | None, is_admin: bool = False) -> bool:
    """True if `email` may see this course: admin, a recorded owner, or the user
    generated at least one of its decks."""
    if is_admin:
        return True
    if not email:
        return False
    if email in course_owners(course_id):
        return True
    return any(d.get("owner") == email for d in list_course_decks(course_id))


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


def list_history(email: str | None = None, is_admin: bool = False) -> list[dict]:
    """Parsed curricula. A normal user sees only courses they own (parsed OR
    generated a deck for); an admin sees every course with its owner + progress."""
    out = []
    for f in paths.HISTORY_DIR.glob("*.json"):
        try:
            r = json.loads(f.read_text())
        except Exception:
            continue
        cid = r.get("course_id")
        owners = r.get("owners")
        if owners is None:
            owners = [r["owner"]] if r.get("owner") else []
        decks = list_course_decks(cid) if cid else []
        if not is_admin:
            owns = (email in owners) or any(d.get("owner") == email for d in decks)
            if not owns:
                continue
        mods = r.get("modules", []) or []
        out.append({
            "course_id": cid,
            "course_title": r.get("course_title", ""),
            "filename": r.get("filename", ""),
            "level": r.get("level", ""),
            "modules": len(mods),
            "subs": sum(len(m.get("subs", []) or []) for m in mods),
            "decks_done": len(decks),
            "owner": owners[0] if owners else "",
            "owners": owners,
            "parsed_at": r.get("parsed_at", ""),
        })
    out.sort(key=lambda x: x.get("parsed_at") or "", reverse=True)
    return out


def admin_overview() -> dict:
    """Admin monitoring: every course with its owner + completed/total decks, plus
    a per-user rollup (how many courses and decks each user generated)."""
    courses, by_user = [], {}
    for f in paths.HISTORY_DIR.glob("*.json"):
        try:
            r = json.loads(f.read_text())
        except Exception:
            continue
        cid = r.get("course_id")
        owners = r.get("owners")
        if owners is None:
            owners = [r["owner"]] if r.get("owner") else []
        mods = r.get("modules", []) or []
        subs = sum(len(m.get("subs", []) or []) for m in mods)
        decks = list_course_decks(cid) if cid else []
        gen_by = {}
        last = ""
        for d in decks:
            o = d.get("owner") or "—"
            gen_by[o] = gen_by.get(o, 0) + 1
            last = max(last, d.get("completed_at", ""))
        courses.append({
            "course_id": cid,
            "title": r.get("course_title", ""),
            "owner": owners[0] if owners else "—",
            "owners": owners,
            "subs": subs,
            "done": len(decks),
            "gen_by": gen_by,
            "last_activity": last or r.get("parsed_at", ""),
            "parsed_at": r.get("parsed_at", ""),
        })
        for o, c in gen_by.items():
            u = by_user.setdefault(o, {"decks": 0, "courses": set()})
            u["decks"] += c
            u["courses"].add(cid)
        for o in owners:            # count courses a user parsed even with 0 decks
            by_user.setdefault(o, {"decks": 0, "courses": set()})["courses"].add(cid)
    users = [{"email": o, "decks": v["decks"], "courses": len(v["courses"])}
             for o, v in by_user.items()]
    courses.sort(key=lambda x: x.get("last_activity") or "", reverse=True)
    users.sort(key=lambda x: (-x["decks"], -x["courses"]))
    return {"courses": courses, "users": users}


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
