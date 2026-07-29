"""Odin → CRM push: create course / module / sub-module rows in the CRM.

The write counterpart of services/crm.py (which only reads). It POSTs to the CRM's
three create endpoints, in order, and stores each id the CRM mints back onto Odin's
records via the mapping layer:

    course/store        {course_name}                 → course_id
    course/module/store {course_id, title, ...}        → module_id
    course/sub-module/store {module_id, title, ...}     → submodule_id

Then, for every sub-module that has a generated deck, its PPTX + PDF are uploaded
(multipart) to course/sub-module/content/store so the CRM holds the actual files,
not just the structure.

Two safety properties, both deliberate:

  • Duplicate-safe by construction. A node that ALREADY has a CRM id is skipped —
    never re-created. So a course that is fully mapped (every node has an id, e.g.
    one linked from the read catalog) pushes NOTHING. Only missing rows are created.
    This is why the mapping layer doubles as the duplicate guard.

    The one deliberate exception is `force_new`, behind its own button and its own
    confirmation: it archives the stored ids and clears them, so the same guard
    then sees an unmapped course and builds a second, independent copy in the CRM.

  • Never sends Odin's own ids. Only the CRM's own PARENT id + human content go up.
    The CRM's required `crm_course_id` on course/store is a short human course CODE
    (initials of the title, e.g. "FOA"), shown in brackets after the name — not an
    Odin id; module/sub-module rows carry no Odin id at all. The CRM's auto-increment
    assigns each new id, which Odin stores back as the link.

  • Hard interlock. Real POSTs go out only when settings.crm_push_enabled is true.
    Otherwise every call is forced to dry-run, so an accidental click can't write to
    a live CRM. `plan()` never sends regardless.
"""
import copy
import json
import urllib.parse
import urllib.request

import requests   # for multipart file upload (deck content)

import paths
import repositories
from config import settings
from logs import get_logger

log = get_logger(__name__)

# Response id lives under different keys across endpoints/wrappers — try the likely
# ones rather than hard-coding one shape we haven't confirmed. Confirmed shapes:
# content/store answers {"status":true,"message":"Content saved","content_id":53868},
# which is why `content_id` is here — without it a saved upload reads as a failure
# and gets re-sent on the next push.
_ID_KEYS = ("id", "course_id", "module_id", "submodule_id", "sub_module_id",
            "content_id", "crm_course_id", "crm_module_id", "crm_submodule_id")


def _extract_id(payload) -> int | None:
    """Pull the newly-created row's id out of a CRM response, tolerantly.

    Handles {id:..}, {course_id:..}, {data:{id:..}}, {status:true,data:{..}} and
    similar. Returns None if nothing id-shaped is found — the push records the row
    as created-but-id-unknown so the user knows to re-sync rather than assuming a
    silent success."""
    if isinstance(payload, dict):
        for k in _ID_KEYS:
            v = payload.get(k)
            if isinstance(v, int) or (isinstance(v, str) and v.isdigit()):
                return int(v)
        for nest in ("data", "result", "course", "module", "submodule"):
            if isinstance(payload.get(nest), dict):
                got = _extract_id(payload[nest])
                if got is not None:
                    return got
    return None


def _post(path: str, data: dict) -> dict:
    """POST form-encoded data to the CRM. Returns {ok, status, id, body}.

    The write endpoints are authenticated (the read endpoint isn't): without the
    Bearer token every call comes back 401. Laravel reads course_id/module_id from
    the merged query+body bag, so sending them in the body is fine."""
    url = f"{settings.crm_push_base.rstrip('/')}/{path.lstrip('/')}"
    body = urllib.parse.urlencode({k: ("" if v is None else v) for k, v in data.items()}).encode()
    headers = {"Content-Type": "application/x-www-form-urlencoded",
               "Accept": "application/json",
               "User-Agent": "Odin/0.2 (crm-push)"}
    if settings.crm_token:
        headers["Authorization"] = f"Bearer {settings.crm_token}"
    req = urllib.request.Request(url, data=body, method="POST", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=settings.crm_push_timeout) as r:
            raw = r.read().decode("utf-8", "replace")
            status = r.status
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace") if e.fp else ""
        status = e.code
    except Exception as e:
        return {"ok": False, "status": 0, "id": None, "error": str(e), "body": None}
    try:
        parsed = json.loads(raw)
    except Exception:
        parsed = raw
    ok = 200 <= status < 300
    return {"ok": ok, "status": status, "id": _extract_id(parsed) if ok else None,
            "body": parsed}


def _post_file(path: str, fields: dict, file_path: str) -> dict:
    """Multipart POST — form fields + the file under `file_path`. The CRM stores the
    bytes directly, so it never needs to reach back to Odin. Uses requests because
    urllib multipart is painful. Returns {ok, status, id, body}."""
    url = f"{settings.crm_push_base.rstrip('/')}/{path.lstrip('/')}"
    headers = {"Accept": "application/json", "User-Agent": "Odin/0.2 (crm-push)"}
    if settings.crm_token:
        headers["Authorization"] = f"Bearer {settings.crm_token}"
    try:
        with open(file_path, "rb") as fh:
            r = requests.post(url, data={k: ("" if v is None else v) for k, v in fields.items()},
                              files={"file_path": (file_path.rsplit("/", 1)[-1], fh)},
                              headers=headers, timeout=settings.crm_push_timeout * 4)
        status = r.status_code
        try:
            body = r.json()
        except Exception:
            body = r.text
    except Exception as e:
        return {"ok": False, "status": 0, "id": None, "body": str(e)[:200]}
    ok = 200 <= status < 300
    return {"ok": ok, "status": status, "id": _extract_id(body) if ok else None, "body": body}


def _key_taken(r: dict) -> bool:
    """True when course/store refused because crm_course_id is already used.

    The CRM enforces uniqueness on that column ("The crm course id has already been
    taken"), which is what stops a second copy from reusing Odin's plain course id."""
    if r.get("status") != 422:
        return False
    body = str(r.get("body") or "").lower()
    return "already been taken" in body and "crm_course_id" in body


def _course_keys(course_title: str) -> list:
    """Short course-CODE candidates for the CRM's `crm_course_id` field.

    That field is NOT an internal id — the CRM shows it in brackets after the course
    name, e.g. "Fellowship in Orthopedic Arthroscopy (FOA)". So the value is a human
    short code: the initials of the title's significant words, uppercased. It must be
    unique, and initials collide easily, so a numbered fallback (FOA, FOA2, FOA3, …)
    is returned; the caller sends them in order until the CRM accepts one."""
    stop = {"in", "of", "and", "the", "for", "to", "a", "an", "on", "with",
            "by", "at", "from", "&"}
    words = [w for w in course_title.replace("-", " ").replace("/", " ").split()
             if w and w[0].isalpha() and w.lower() not in stop]
    base = "".join(w[0] for w in words).upper()[:6] or "C"
    return [base] + [f"{base}{n}" for n in range(2, 14)]


def _strip_crm(rec: dict) -> dict:
    """A copy of the course record with every CRM id removed.

    Lets a "create new" run be planned/previewed as if the course had never been
    pushed, so every node classifies as `create`. In-memory only — the stored
    record is untouched until a LIVE create-new push archives it for real."""
    out = copy.deepcopy(rec)
    out["crm_course_id"] = None
    for m in out.get("modules") or []:
        m["crm_module_id"] = None
        for s in m.get("subs") or []:
            s["crm_submodule_id"] = None
            s["crm_content"] = None
    return out


# ── planning (no network) ────────────────────────────────────────────────────
def plan(course_id: str, force_new: bool = False, formats: tuple = ("ppt",)) -> dict:
    """What a push WOULD do, without sending anything. Every node is classified
    as `skip` (already has a CRM id) or `create` (missing one).

    force_new ignores the stored ids, so everything reads `create` — that is what a
    push onto a brand-new CRM course would do. `formats` is which deck file types the
    content phase would upload ("ppt", "pdf"); counting is per-format, so a course
    whose PPTs are already up still shows its PDFs as pending."""
    rec = repositories.read_history_record(course_id)
    if not rec:
        return {"ok": False, "error": f"Odin course {course_id} not found."}

    # The course this would duplicate away from — shown in the confirmation so the
    # user sees exactly which existing CRM course is being left behind.
    previous_crm_course_id = rec.get("crm_course_id")
    if force_new:
        rec = _strip_crm(rec)

    course_has = bool(rec.get("crm_course_id"))
    steps = {"course": "skip" if course_has else "create",
             "modules_create": 0, "modules_skip": 0,
             "subs_create": 0, "subs_skip": 0,
             "content_upload": 0, "content_skip": 0}
    # decks available to upload: a rendered deck whose sub-module title matches.
    have_decks = {}
    for f in paths.DECKIDX_DIR.glob(f"{course_id}__*.json"):
        try:
            d = json.loads(f.read_text())
            have_decks[d.get("subnum")] = d
        except Exception:
            pass
    submap = {f"{mi}.{si}": s
              for mi, m in enumerate(rec.get("modules") or [], 1)
              for si, s in enumerate(m.get("subs") or [], 1)}
    for subnum, d in have_decks.items():
        s = submap.get(subnum)
        if not s:
            continue
        existing = s.get("crm_content") or {}
        # Count per requested format: PPT already up but PDF not yet → PDF pending.
        for kind in formats:
            fname = d.get("pptx") if kind == "ppt" else d.get("pdf")
            if not fname:
                continue
            if existing.get(kind):
                steps["content_skip"] += 1
            else:
                steps["content_upload"] += 1
    rows = []
    for m in rec.get("modules") or []:
        m_has = bool(m.get("crm_module_id"))
        steps["modules_skip" if m_has else "modules_create"] += 1
        srows = []
        for s in m.get("subs") or []:
            s_has = bool(s.get("crm_submodule_id"))
            steps["subs_skip" if s_has else "subs_create"] += 1
            srows.append({"title": s.get("title", ""), "action": "skip" if s_has else "create",
                          "crm_id": s.get("crm_submodule_id")})
        rows.append({"no": m.get("no"), "title": m.get("title", ""),
                     "action": "skip" if m_has else "create",
                     "crm_id": m.get("crm_module_id"), "subs": srows})

    return {"ok": True, "course_id": course_id,
            "course_title": rec.get("course_title", ""),
            "crm_course_id": rec.get("crm_course_id"),
            "force_new": force_new, "formats": list(formats),
            "previous_crm_course_id": previous_crm_course_id,
            "steps": steps, "rows": rows,
            "will_create": bool(steps["course"] == "create" or steps["modules_create"]
                                or steps["subs_create"] or steps["content_upload"])}


# ── push ─────────────────────────────────────────────────────────────────────
def push(course_id: str, dry_run: bool = True, force_new: bool = False,
         formats: tuple = ("ppt",)) -> dict:
    """Create the missing course / module / sub-module rows in the CRM.

    `formats` chooses which deck file types the content phase uploads — any of
    ("ppt", "pdf"). Dedup is per-format, so pushing formats=("pdf",) onto a course
    whose PPTs are already up adds the PDFs without touching or re-sending the PPTs.

    dry_run (or crm_push_enabled being off) means: walk the plan and report, but
    send nothing. A real run persists each id the instant it comes back, so an
    interrupted push never loses what it already created and a re-run resumes.

    force_new creates a SECOND course in the CRM instead of topping up the one this
    course is already linked to. The stored ids are archived and cleared first, so
    the skip-if-mapped guard below sees an unmapped course and re-creates the whole
    tree — course, every module, every sub-module, and every deck re-uploaded —
    under a brand-new CRM id. The course a previous push created stays in the CRM
    (there is no delete endpoint); it is kept on the record under `crm_history`."""
    rec = repositories.read_history_record(course_id)
    if not rec:
        return {"ok": False, "error": f"Odin course {course_id} not found."}

    live = bool(settings.crm_push_enabled) and not dry_run
    # "Create new" runs against a stripped COPY, so every node below reads as
    # unmapped and gets created. The stored ids are deliberately left on disk until
    # the CRM has actually accepted the new course — see the archive step in the
    # course branch. A create that fails must never leave the course unlinked.
    previous_crm_course_id = rec.get("crm_course_id")
    if force_new:
        rec = _strip_crm(rec)
    log_lines, created = [], {"course": 0, "modules": 0, "subs": 0, "content": 0}
    errors = []

    def note(msg):
        log_lines.append(msg)

    # 1. course — only if it isn't already in the CRM
    crm_course_id = rec.get("crm_course_id")
    if not crm_course_id:
        if live:
            # crm_course_id is the short human course code the CRM shows in brackets
            # after the name (e.g. "… (FOA)"). It must be unique, so _course_keys
            # offers the initials then numbered fallbacks (FOA, FOA2, …) and we send
            # them in order until the CRM accepts one. The CRM still assigns its own
            # numeric course id, which is what Odin keeps as the link.
            keys = _course_keys(rec.get("course_title", ""))
            used_key = None
            for key in keys:
                r = _post("course/store", {"course_name": rec.get("course_title", ""),
                                           "crm_course_id": key})
                used_key = key
                if not _key_taken(r):
                    break        # accepted, or failed for some other reason — stop
                note(f"course → key {key} already taken in the CRM, trying the next")
            if (force_new and r["ok"] and r["id"]
                    and r["id"] == previous_crm_course_id):
                # The CRM resolved our external key to the course it already has
                # instead of inserting a new one — crm_course_id is evidently an
                # upsert key. Nothing was created, so the mapping is left exactly as
                # it was; say so plainly rather than reporting a phantom success.
                errors.append(
                    f"course/store returned the EXISTING course {r['id']} instead of "
                    f"creating a new one — the CRM matched on crm_course_id "
                    f"(key {used_key}), so it upserts rather than inserts. No new "
                    f"course was created and nothing was changed.")
                return _result(course_id, created, errors, log_lines, live, dry_run,
                               force_new, formats)
            if r["ok"] and r["id"]:
                crm_course_id = r["id"]
                if force_new:
                    # The new course now exists, so it is finally safe to let go of
                    # the old mapping — archived, never deleted, since those rows
                    # still live in the CRM. Order matters: reset clears the record,
                    # so it has to run before the new id is merged in.
                    repositories.reset_crm_ids(course_id)
                repositories.merge_crm_ids(course_id, crm_course_id=crm_course_id)
                # Which external key this CRM course carries — without it there is no
                # way to tell later which copy is which, and the next create-new
                # cannot know which suffixes are already spent.
                repositories.update_history_fields(course_id, {"crm_external_key": used_key})
                created["course"] = 1
                note(f"course → created crm id {crm_course_id} (key {used_key})")
            elif _key_taken(r):
                errors.append(
                    f"course/store refused every external key tried "
                    f"({keys[0]}…{used_key}) — the CRM already has a course for each. "
                    + ("A course in the CRM already carries this Odin id, but this "
                       "record isn't linked to it: link it from the Catalog instead "
                       "of pushing." if not force_new else
                       "Odin has run out of unused suffixes, which means far more "
                       "copies exist in the CRM than this record knows about."))
                return _result(course_id, created, errors, log_lines, live, dry_run,
                               force_new, formats)
            else:
                errors.append(f"course/store failed (HTTP {r['status']}): "
                              f"{str(r.get('body'))[:200]}")
                return _result(course_id, created, errors, log_lines, live, dry_run,
                               force_new, formats)
        else:
            note(f"course → WOULD create ({rec.get('course_title','')[:40]})")
    else:
        note(f"course → skip (already crm id {crm_course_id})")

    # 2 + 3. modules, then their sub-modules
    mods_persist, subs_persist = {}, {}
    for m in rec.get("modules") or []:
        crm_mod = m.get("crm_module_id")
        if not crm_mod:
            if live:
                if not crm_course_id:
                    errors.append(f"module '{m.get('title','')[:30]}' — no course id to attach to")
                    continue
                r = _post("course/module/store", {
                    "course_id": crm_course_id,          # CRM's numeric course id (parent link)
                    # No Odin ids: only the CRM's own parent id + human content go up.
                    "title": m.get("title", ""),
                    "learning_objective": m.get("learning_objective", "")})
                if r["ok"] and r["id"]:
                    crm_mod = r["id"]
                    mods_persist[m["id"]] = crm_mod
                    repositories.merge_crm_ids(course_id, modules={m["id"]: crm_mod})
                    created["modules"] += 1
                    note(f"  module M{m.get('no')} → created crm id {crm_mod}")
                else:
                    errors.append(f"module/store '{m.get('title','')[:30]}' failed "
                                  f"(HTTP {r['status']}): {str(r.get('body'))[:160]}")
                    continue
            else:
                note(f"  module M{m.get('no')} → WOULD create ({m.get('title','')[:36]})")
        else:
            note(f"  module M{m.get('no')} → skip (crm id {crm_mod})")

        for s in m.get("subs") or []:
            if s.get("crm_submodule_id"):
                continue
            if live:
                if not crm_mod:
                    continue
                r = _post("course/sub-module/store", {
                    "module_id": crm_mod,                # CRM's numeric module id (parent link)
                    # No Odin ids: only the CRM's own parent id + human content go up.
                    "title": s.get("title", ""),
                    "learning_objective": s.get("learning_objective", "")})
                if r["ok"] and r["id"]:
                    subs_persist[s["id"]] = r["id"]
                    repositories.merge_crm_ids(course_id, submodules={s["id"]: r["id"]})
                    created["subs"] += 1
                else:
                    errors.append(f"sub-module/store '{s.get('title','')[:30]}' failed "
                                  f"(HTTP {r['status']}): {str(r.get('body'))[:160]}")
            else:
                note(f"    sub → WOULD create ({s.get('title','')[:40]})")

    if live and created["subs"]:
        note(f"  sub-modules → created {created['subs']}")

    # 4. content — upload each generated deck (PPTX + PDF) to its sub-module.
    # Re-read: the structure phase just wrote crm_submodule_ids we need here.
    fresh = repositories.read_history_record(course_id) or rec
    if force_new and not live:
        fresh = _strip_crm(fresh)   # preview: nothing is uploaded under the new course yet
    submap = {f"{mi}.{si}": s
              for mi, m in enumerate(fresh.get("modules") or [], 1)
              for si, s in enumerate(m.get("subs") or [], 1)}
    for f in sorted(paths.DECKIDX_DIR.glob(f"{course_id}__*.json")):
        try:
            d = json.loads(f.read_text())
        except Exception:
            continue
        s = submap.get(d.get("subnum"))
        if not s or not s.get("crm_submodule_id"):
            continue
        existing = s.get("crm_content") or {}
        title = d.get("title") or s.get("title", "")
        pushed = {}
        # One upload per requested format. Per-format dedup means a re-run skips only
        # what is already up, so PDFs can be added after the PPTs without duplicating.
        want = {"ppt": d.get("pptx"), "pdf": d.get("pdf")}
        for kind in formats:
            fname = want.get(kind)
            if existing.get(kind):
                note(f"    content {d.get('subnum')} {kind} → skip (already uploaded)")
                continue
            if not fname:
                continue
            fpath = paths.DECKS_DIR / fname
            if not fpath.exists():
                errors.append(f"content {d.get('subnum')} {kind}: file missing ({fname})")
                continue
            if live:
                r = _post_file("course/sub-module/content/store",
                               {"sub_module_id": s["crm_submodule_id"], "title": title,
                                "type": kind}, str(fpath))
                if r["ok"] and r.get("id"):
                    pushed[kind] = r.get("id")
                    created["content"] += 1
                    note(f"    content {d.get('subnum')} {kind} → id {r.get('id')}")
                elif r["ok"]:
                    # CRM accepted the POST but returned NO content id. Do NOT mark
                    # this deck as uploaded — otherwise the dedup guard skips it
                    # forever (that is the {'ppt': None} stuck-state bug). Leaving it
                    # unmarked lets the next push retry the upload.
                    errors.append(f"content {d.get('subnum')} {kind}: CRM returned no id "
                                  f"(HTTP {r['status']}); not marked uploaded, will retry. "
                                  f"body: {str(r.get('body'))[:120]}")
                else:
                    errors.append(f"content {d.get('subnum')} {kind} failed "
                                  f"(HTTP {r['status']}): {str(r.get('body'))[:120]}")
            else:
                note(f"    content {d.get('subnum')} {kind} → WOULD upload {fname}")
        if live and pushed:
            repositories.set_submodule_content(course_id, s["id"], pushed)

    return _result(course_id, created, errors, log_lines, live, dry_run, force_new, formats)


def _result(course_id, created, errors, log_lines, live, dry_run, force_new=False,
            formats=("ppt",)):
    # After a live create-new run the record already holds the new ids, so the plan
    # reflects reality as-is. A preview never touched the record, so it still has to
    # be read with the ids stripped.
    return {"ok": not errors, "course_id": course_id, "live": live,
            "dry_run": not live, "force_new": force_new, "formats": list(formats),
            "enabled": bool(settings.crm_push_enabled),
            "created": created, "errors": errors, "log": log_lines,
            "plan": plan(course_id, force_new=force_new and not live, formats=formats)}
