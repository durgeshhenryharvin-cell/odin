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


# ── CRM mapping ─────────────────────────────────────────────────────────────
def set_crm_link(course_id: str, crm_course_id: int | str | None,
                 modules: dict | None = None, submodules: dict | None = None) -> dict | None:
    """Attach CRM ids to a course and to each of its modules / sub-modules.

    `modules`/`submodules` are {odin node id → CRM id}, as produced by
    services.crm.build_mapping. Nodes missing from the mapping are set back to
    None rather than left stale, so a re-link to a different CRM course can never
    leave a node pointing at the previous one. Passing crm_course_id=None unlinks
    the whole course."""
    p = paths.history_path(course_id)
    try:
        rec = json.loads(p.read_text())
    except Exception:
        return None
    modules, submodules = modules or {}, submodules or {}
    rec["crm_course_id"] = int(crm_course_id) if crm_course_id else None
    rec["crm_linked_at"] = (datetime.now().strftime("%Y-%m-%d %H:%M")
                            if crm_course_id else None)
    for m in rec.get("modules") or []:
        m["crm_module_id"] = modules.get(m.get("id"))
        for s in m.get("subs") or []:
            s["crm_submodule_id"] = submodules.get(s.get("id"))
    p.write_text(json.dumps(rec, ensure_ascii=False))
    try:
        mongodb.save_curriculum(course_id, rec, None)   # best-effort mirror
    except Exception:
        pass
    return rec


def merge_crm_ids(course_id: str, crm_course_id: int | str | None = None,
                  modules: dict | None = None, submodules: dict | None = None) -> dict | None:
    """Set the CRM ids that are provided, leave the rest untouched.

    Unlike set_crm_link (which rewrites every node from a full mapping), this MERGES
    — so the push can persist each id the moment the CRM returns it, and a failure
    halfway through keeps everything already created. modules/submodules are
    {odin node id → CRM id}."""
    p = paths.history_path(course_id)
    try:
        rec = json.loads(p.read_text())
    except Exception:
        return None
    modules, submodules = modules or {}, submodules or {}
    if crm_course_id is not None:
        rec["crm_course_id"] = int(crm_course_id)
        rec["crm_linked_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    for m in rec.get("modules") or []:
        if m.get("id") in modules:
            m["crm_module_id"] = modules[m["id"]]
        for s in m.get("subs") or []:
            if s.get("id") in submodules:
                s["crm_submodule_id"] = submodules[s["id"]]
    p.write_text(json.dumps(rec, ensure_ascii=False))
    try:
        mongodb.save_curriculum(course_id, rec, None)
    except Exception:
        pass
    return rec


def reset_crm_ids(course_id: str) -> dict | None:
    """Archive the course's current CRM mapping and clear it.

    Used by a "create new" push: the push skips any node that already carries a CRM
    id, so clearing the ids is what makes it see an unmapped course and create the
    whole tree again under a brand-new CRM course.

    Nothing is thrown away — the old ids (course, modules, sub-modules, uploaded
    content) move onto `rec["crm_history"]`, newest last. They still exist in the
    CRM, which has no delete endpoint, so keeping them is the only way to know
    afterwards which course a previous push created."""
    p = paths.history_path(course_id)
    try:
        rec = json.loads(p.read_text())
    except Exception:
        return None
    prev = {"crm_course_id": rec.get("crm_course_id"),
            "external_key": rec.get("crm_external_key"),
            "linked_at": rec.get("crm_linked_at"),
            "archived_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "modules": {}, "submodules": {}, "content": {}}
    for m in rec.get("modules") or []:
        if m.get("crm_module_id"):
            prev["modules"][m.get("id")] = m["crm_module_id"]
        m["crm_module_id"] = None
        for s in m.get("subs") or []:
            if s.get("crm_submodule_id"):
                prev["submodules"][s.get("id")] = s["crm_submodule_id"]
            if s.get("crm_content"):
                prev["content"][s.get("id")] = s["crm_content"]
            s["crm_submodule_id"] = None
            s["crm_content"] = None
    if prev["crm_course_id"] or prev["modules"] or prev["submodules"]:
        rec["crm_history"] = (rec.get("crm_history") or []) + [prev]
    rec["crm_course_id"] = None
    rec["crm_linked_at"] = None
    rec["crm_external_key"] = None
    p.write_text(json.dumps(rec, ensure_ascii=False))
    try:
        mongodb.save_curriculum(course_id, rec, None)
    except Exception:
        pass
    return rec


def set_submodule_content(course_id: str, sub_local_id: str, content: dict) -> None:
    """Record the CRM content ids returned when a sub-module's deck file(s) were
    uploaded, e.g. {'ppt': 501, 'pdf': 502}. Its presence marks the deck as pushed,
    so a re-run skips it (no duplicate uploads)."""
    p = paths.history_path(course_id)
    try:
        rec = json.loads(p.read_text())
    except Exception:
        return
    for m in rec.get("modules") or []:
        for s in m.get("subs") or []:
            if s.get("id") == sub_local_id:
                s["crm_content"] = {**(s.get("crm_content") or {}), **content}
    p.write_text(json.dumps(rec, ensure_ascii=False))
    try:
        mongodb.save_curriculum(course_id, rec, None)
    except Exception:
        pass


def crm_submodule_id(course_id: str, subnum: str) -> int | None:
    """CRM sub-module id for a '<module>.<index>' sub-number, or None if the course
    isn't linked. Used to stamp completed decks with their CRM counterpart."""
    rec = read_history_record(course_id)
    if not rec or not rec.get("crm_course_id"):
        return None
    try:
        mi, si = (int(x) for x in str(subnum).split("."))
    except (ValueError, TypeError):
        return None
    mod = next((m for m in rec.get("modules") or [] if m.get("no") == mi), None)
    subs = (mod or {}).get("subs") or []
    return subs[si - 1].get("crm_submodule_id") if 0 < si <= len(subs) else None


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
