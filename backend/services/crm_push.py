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

  • Never sends a row's own id. Only the PARENT id + content go up; the CRM's
    auto-increment assigns the new id, so a push can't collide with an existing one.

  • Hard interlock. Real POSTs go out only when settings.crm_push_enabled is true.
    Otherwise every call is forced to dry-run, so an accidental click can't write to
    a live CRM. `plan()` never sends regardless.
"""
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
# ones rather than hard-coding one shape we haven't confirmed.
_ID_KEYS = ("id", "course_id", "module_id", "submodule_id", "sub_module_id",
            "crm_course_id", "crm_module_id", "crm_submodule_id")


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


# ── planning (no network) ────────────────────────────────────────────────────
def plan(course_id: str) -> dict:
    """What a push WOULD do, without sending anything. Every node is classified
    as `skip` (already has a CRM id) or `create` (missing one)."""
    rec = repositories.read_history_record(course_id)
    if not rec:
        return {"ok": False, "error": f"Odin course {course_id} not found."}

    course_has = bool(rec.get("crm_course_id"))
    steps = {"course": "skip" if course_has else "create",
             "modules_create": 0, "modules_skip": 0,
             "subs_create": 0, "subs_skip": 0,
             "content_upload": 0, "content_skip": 0}
    # decks available to upload: a rendered deck whose sub-module title matches.
    have_decks = {}
    for f in paths.DECKIDX_DIR.glob(f"{course_id}__*.json"):
        try:
            have_decks[json.loads(f.read_text()).get("subnum")] = True
        except Exception:
            pass
    submap = {f"{mi}.{si}": s
              for mi, m in enumerate(rec.get("modules") or [], 1)
              for si, s in enumerate(m.get("subs") or [], 1)}
    for subnum in have_decks:
        s = submap.get(subnum)
        if not s:
            continue
        if s.get("crm_content"):
            steps["content_skip"] += 1
        else:
            steps["content_upload"] += 1     # 1+ files (ppt/pdf) per deck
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
            "steps": steps, "rows": rows,
            "will_create": bool(steps["course"] == "create" or steps["modules_create"]
                                or steps["subs_create"] or steps["content_upload"])}


# ── push ─────────────────────────────────────────────────────────────────────
def push(course_id: str, dry_run: bool = True) -> dict:
    """Create the missing course / module / sub-module rows in the CRM.

    dry_run (or crm_push_enabled being off) means: walk the plan and report, but
    send nothing. A real run persists each id the instant it comes back, so an
    interrupted push never loses what it already created and a re-run resumes."""
    rec = repositories.read_history_record(course_id)
    if not rec:
        return {"ok": False, "error": f"Odin course {course_id} not found."}

    live = bool(settings.crm_push_enabled) and not dry_run
    log_lines, created = [], {"course": 0, "modules": 0, "subs": 0, "content": 0}
    errors = []

    def note(msg):
        log_lines.append(msg)

    # 1. course — only if it isn't already in the CRM
    crm_course_id = rec.get("crm_course_id")
    if not crm_course_id:
        if live:
            # crm_course_id is a REQUIRED external key — the CRM stores Odin's own
            # course id alongside the new course, which is exactly the two-way link
            # we want. course_id here is Odin's hash (the function argument).
            r = _post("course/store", {"course_name": rec.get("course_title", ""),
                                       "crm_course_id": course_id})
            if r["ok"] and r["id"]:
                crm_course_id = r["id"]
                repositories.merge_crm_ids(course_id, crm_course_id=crm_course_id)
                created["course"] = 1
                note(f"course → created crm id {crm_course_id}")
            else:
                errors.append(f"course/store failed (HTTP {r['status']}): "
                              f"{str(r.get('body'))[:200]}")
                return _result(course_id, created, errors, log_lines, live, dry_run)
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
                    "course_id": crm_course_id,          # CRM's numeric course id
                    "crm_course_id": course_id,          # Odin's external course id
                    "crm_module_id": m.get("id"),        # Odin's external module id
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
                    "module_id": crm_mod,                # CRM's numeric module id
                    "crm_module_id": m.get("id"),        # Odin's external module id
                    "crm_submodule_id": s.get("id"),     # Odin's external sub-module id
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
        if s.get("crm_content"):
            note(f"    content {d.get('subnum')} → skip (already uploaded)")
            continue
        title = d.get("title") or s.get("title", "")
        pushed = {}
        for kind, fname in (("ppt", d.get("pptx")),):   # PPT only — PDF not sent to the CRM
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
                if r["ok"]:
                    pushed[kind] = r.get("id")
                    created["content"] += 1
                    note(f"    content {d.get('subnum')} {kind} → id {r.get('id')}")
                else:
                    errors.append(f"content {d.get('subnum')} {kind} failed "
                                  f"(HTTP {r['status']}): {str(r.get('body'))[:120]}")
            else:
                note(f"    content {d.get('subnum')} {kind} → WOULD upload {fname}")
        if live and pushed:
            repositories.set_submodule_content(course_id, s["id"], pushed)

    return _result(course_id, created, errors, log_lines, live, dry_run)


def _result(course_id, created, errors, log_lines, live, dry_run):
    return {"ok": not errors, "course_id": course_id, "live": live,
            "dry_run": not live,
            "enabled": bool(settings.crm_push_enabled),
            "created": created, "errors": errors, "log": log_lines,
            "plan": plan(course_id)}
