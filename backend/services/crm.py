"""Odin v2 — Henry Harvin CRM catalog (read-only pull + local cache).

The CRM exposes its whole catalog at one unpaginated, unauthenticated endpoint:

    GET /portal-new/api/course/modules  →  {status, courses:[{id, course_name,
        modules:[{id, course_id, title, submodules:[{id, module_id, title}]}]}]}

That response is ~9 MB and takes 3–10s, so it is NEVER fetched per request.
`sync()` pulls it once and explodes it onto disk the way the rest of Odin stores
things (see paths.py):

    generated/crm/index.json          light list — id, name, counts (search reads this)
    generated/crm/courses/<id>.json   one full module/sub-module tree per course

Search hits the small index; opening a course reads one small file. Nothing large
is held in memory, so the catalog page stays instant between syncs.

Read-only by design: the CRM has no write endpoint (POST returns 405), so this
module only pulls. Pushing decks back is a separate, later concern.
"""
import json
import re
import urllib.request
from datetime import datetime
from difflib import SequenceMatcher

import paths
from config import settings
from logs import get_logger

log = get_logger(__name__)


# ── local title normalisation ───────────────────────────────────────────────
# CRM and Odin titles never match byte-for-byte. Two known, systematic causes:
#   • Odin keeps the "Swiss IMR by Henry Harvin" banner from the PDF's first line;
#     the CRM stores the bare course name.
#   • Singular/plural drift ("Pediatric" vs "Pediatrics") — the CRM is sometimes
#     the one that differs from the source document.
# So we normalise both sides, then fuzzy-match. This is only ever used to *display*
# a suggested link on the catalog page — never to key data. Real linkage will be
# the CRM's own ids once courses are ingested with them.
_BRAND = re.compile(r"^\s*(swiss\s*imr\s*(by\s*henry\s*harvin)?|client\s*curriculum.*?-)\s*",
                    re.I)


def _norm(title: str) -> str:
    t = _BRAND.sub("", (title or "").strip())
    t = re.sub(r"[^a-z0-9 ]+", " ", t.lower())
    t = re.sub(r"\b(\w+?)s\b", r"\1", t)          # crude de-plural: pediatrics→pediatric
    return re.sub(r"\s+", " ", t).strip()


def _similar(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b).ratio()


# ── fetch + cache ───────────────────────────────────────────────────────────
def _fetch() -> dict:
    req = urllib.request.Request(settings.crm_url,
                                 headers={"Accept": "application/json",
                                          "User-Agent": "Odin/0.2 (catalog-sync)"})
    with urllib.request.urlopen(req, timeout=settings.crm_timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _clean(s: str) -> str:
    """CRM titles carry stray \\r\\n and doubled spaces from however they were
    imported. Strip them here so every consumer sees one tidy string."""
    return re.sub(r"\s+", " ", (s or "").replace("\r", " ").replace("\n", " ")).strip()


def sync() -> dict:
    """Pull the CRM catalog and rewrite the local cache. Returns a status dict.

    Written index-last: if the fetch or a per-course write dies partway, the old
    index still points at a coherent set of course files rather than a half-built
    one."""
    payload = _fetch()
    courses = payload.get("courses") or []
    if not courses:
        raise RuntimeError("CRM returned no courses")

    paths.CRM_COURSES_DIR.mkdir(parents=True, exist_ok=True)
    index, empties = [], 0
    for c in courses:
        cid = c.get("id")
        if cid is None:
            continue
        mods = []
        for m in (c.get("modules") or []):
            subs = [{"id": s.get("id"), "title": _clean(s.get("title"))}
                    for s in (m.get("submodules") or [])]
            mods.append({"id": m.get("id"), "title": _clean(m.get("title")), "submodules": subs})
        nsubs = sum(len(m["submodules"]) for m in mods)
        if not mods:
            empties += 1
        name = _clean(c.get("course_name"))
        (paths.CRM_COURSES_DIR / f"{cid}.json").write_text(
            json.dumps({"id": cid, "course_name": name, "modules": mods},
                       ensure_ascii=False), encoding="utf-8")
        index.append({"id": cid, "course_name": name, "norm": _norm(name),
                      "modules": len(mods), "subs": nsubs})

    index.sort(key=lambda x: x["course_name"].lower())
    meta = {"synced_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "source": settings.crm_url, "courses": len(index),
            "modules": sum(c["modules"] for c in index),
            "subs": sum(c["subs"] for c in index),
            "empty_courses": empties}
    paths.CRM_INDEX.write_text(json.dumps({**meta, "list": index}, ensure_ascii=False),
                               encoding="utf-8")
    log.info("CRM sync: %(courses)s courses, %(modules)s modules, %(subs)s sub-modules "
             "(%(empty_courses)s courses have no modules)", meta)
    return meta


_IDX: dict = {"mtime": None, "data": {}}


def _index() -> dict:
    """Parsed index.json, cached on the file's mtime. It is ~500 KB and read on
    every row of every request, so re-parsing it each time dominated the KPI
    endpoint (5s of pure json.loads). A sync rewrites the file, which bumps the
    mtime and invalidates this by itself."""
    try:
        mt = paths.CRM_INDEX.stat().st_mtime
    except OSError:
        return {}
    if _IDX["mtime"] != mt:
        try:
            _IDX.update(mtime=mt,
                        data=json.loads(paths.CRM_INDEX.read_text(encoding="utf-8")))
        except Exception:
            return {}
    return _IDX["data"]


def status() -> dict:
    idx = _index()
    if not idx:
        return {"synced": False, "courses": 0}
    return {"synced": True, **{k: v for k, v in idx.items() if k != "list"}}


# ── local (Odin-side) courses, for the "already in Odin" column ──────────────
def _local_courses() -> list[dict]:
    out = []
    for f in paths.HISTORY_DIR.glob("*.json"):
        try:
            r = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        cid = r.get("course_id")
        if not cid:
            continue
        mods = r.get("modules") or []
        out.append({
            "course_id": cid,
            "title": r.get("course_title", ""),
            "norm": _norm(r.get("course_title", "")),
            "level": r.get("level", ""),
            "subs": sum(len(m.get("subs") or []) for m in mods),
            "decks_done": len(list(paths.DECKIDX_DIR.glob(f"{cid}__*.json"))),
            "crm_course_id": r.get("crm_course_id"),
        })
    return out


_ASSIGN: dict = {"key": None, "map": {}}


def _assign(locals_: list[dict]) -> dict:
    """Map CRM course id → Odin course_id, at most ONE CRM course per Odin course.

    Matching runs Odin→CRM, not CRM→Odin, because the CRM genuinely contains
    duplicate course names (e.g. 'Fellowship in Regional Anesthesia' exists as both
    3342 and 3405). Matching the other way let one Odin course claim several CRM
    rows, which double-counted its decks in the KPIs. Ties break toward the CRM
    course with more sub-modules — the populated row is the useful one.

    Cached on (sync time, local course titles): a full pass is ~3.3k × N ratio
    calls, too slow to repeat on every search request, but it only changes when
    the catalog is re-synced or a curriculum is parsed."""
    idx = _index()
    key = (idx.get("synced_at"),
           tuple(sorted((l["course_id"], l["norm"], str(l.get("crm_course_id")))
                        for l in locals_)))
    if _ASSIGN["key"] == key:
        return _ASSIGN["map"]

    # A stored crm_course_id is a decision someone made — it always wins over a
    # guess, and its Odin course is removed from the fuzzy pass so it can't also
    # be suggested somewhere else.
    out, guessing = {}, []
    for l in locals_:
        if l.get("crm_course_id"):
            out[int(l["crm_course_id"])] = l["course_id"]
        else:
            guessing.append(l)

    # Only on a miss: sorting 3k+ rows per call was the second hot spot.
    rows = sorted(idx.get("list") or [], key=lambda r: -r["subs"])
    for l in guessing:
        best, score = None, 0.0
        for r in rows:
            if r["id"] in out:                 # already claimed by a stored link
                continue
            s = 1.0 if r["norm"] == l["norm"] else _similar(l["norm"], r["norm"])
            if s > score:                      # rows are subs-desc, so ties keep the fuller course
                best, score = r, s
        if best and score >= 0.90:             # strict — a wrong link is worse than none
            out[best["id"]] = l["course_id"]
    _ASSIGN.update(key=key, map=out)
    return out


def _match(cid, name: str, locals_: list[dict]) -> dict | None:
    """The Odin course linked to this CRM course id, or None.

    `exact` compares the RAW titles, not the normalised ones, so the UI can flag
    that the two systems spell this course differently (e.g. CRM 'Pediatrics' vs
    Odin 'Pediatric'). Matching is normalised; the flag is honest about drift."""
    odin_id = _assign(locals_).get(cid)
    if not odin_id:
        return None
    best = next((l for l in locals_ if l["course_id"] == odin_id), None)
    if not best:
        return None
    return {"course_id": best["course_id"], "title": best["title"], "level": best["level"],
            "subs": best["subs"], "decks_done": best["decks_done"],
            "exact": _clean(best["title"]) == _clean(name),
            # linked = the mapping is STORED on the Odin record; otherwise this is
            # only a title-similarity suggestion the user hasn't committed to.
            "linked": str(best.get("crm_course_id") or "") == str(cid)}


# ── query API ───────────────────────────────────────────────────────────────
def search(q: str = "", limit: int = 60, offset: int = 0) -> dict:
    """Courses matching every whitespace-separated term in `q` (AND, case-
    insensitive, matched against the normalised name so 'pediatrics critical'
    finds 'Pediatric Critical Care')."""
    idx = _index()
    rows = idx.get("list") or []
    terms = [_norm(t) for t in (q or "").split() if t.strip()]
    if terms:
        rows = [r for r in rows
                if all(t in r["norm"] or t in str(r["id"]) for t in terms)]
    total = len(rows)
    page = rows[offset:offset + max(1, limit)]

    locals_ = _local_courses()
    out = []
    for r in page:
        out.append({"id": r["id"], "course_name": r["course_name"],
                    "modules": r["modules"], "subs": r["subs"],
                    "odin": _match(r["id"], r["course_name"], locals_)})
    return {"total": total, "offset": offset, "limit": limit, "courses": out,
            "status": status()}


# ── mapping: Odin tree ↔ CRM tree ───────────────────────────────────────────
def _align(odin_nodes: list[dict], crm_nodes: list[dict]) -> list[tuple]:
    """Pair up two ordered lists of nodes → [(odin_node, crm_node|None, how)].

    Title first, position second. Title-matching survives insertions and reorders,
    which position cannot; position then catches the leftovers whose wording drifted
    between the two systems. Anything still unpaired maps to None rather than being
    forced onto a wrong partner — an unmapped node is recoverable, a mis-mapped one
    silently attaches a deck to the wrong topic."""
    used, pairs = set(), []
    by_norm: dict[str, list[int]] = {}
    for i, c in enumerate(crm_nodes):
        by_norm.setdefault(_norm(c.get("title", "")), []).append(i)

    # pass 1 — exact (normalised) title
    for o in odin_nodes:
        hit = next((i for i in by_norm.get(_norm(o.get("title", "")), []) if i not in used), None)
        if hit is not None:
            used.add(hit)
        pairs.append([o, hit])

    # pass 2 — positional fallback for whatever pass 1 left
    for p, o in zip(pairs, odin_nodes):
        if p[1] is None:
            i = odin_nodes.index(o)
            if i < len(crm_nodes) and i not in used:
                used.add(i)
                p[1] = i
                p.append("position")
            else:
                p.append("none")
        else:
            p.append("title")
    return [(p[0], crm_nodes[p[1]] if p[1] is not None else None, p[2]) for p in pairs]


def build_mapping(record: dict, crm_course_id: int | str) -> dict:
    """Work out which CRM module/sub-module each Odin node corresponds to.

    Pure — returns the mapping and a report, writes nothing. The caller decides
    whether to persist it (see repositories.set_crm_link)."""
    crm = course(crm_course_id)
    if not crm:
        return {"ok": False, "error": f"CRM course {crm_course_id} is not in the cached catalog."}

    o_mods = record.get("modules") or []
    c_mods = crm.get("modules") or []
    mods_map, subs_map = {}, {}
    rows, by_title, by_pos, unmapped = [], 0, 0, 0

    for o_mod, c_mod, how in _align(o_mods, c_mods):
        if c_mod:
            mods_map[o_mod["id"]] = c_mod["id"]
        o_subs, c_subs = o_mod.get("subs") or [], (c_mod or {}).get("submodules") or []
        sub_rows = []
        for o_sub, c_sub, s_how in _align(o_subs, c_subs):
            if c_sub:
                subs_map[o_sub["id"]] = c_sub["id"]
                by_title += s_how == "title"
                by_pos += s_how == "position"
            else:
                unmapped += 1
            sub_rows.append({"odin_title": o_sub.get("title", ""),
                             "crm_title": (c_sub or {}).get("title"),
                             "crm_id": (c_sub or {}).get("id"), "how": s_how})
        rows.append({"no": o_mod.get("no"), "odin_title": o_mod.get("title", ""),
                     "crm_title": (c_mod or {}).get("title"),
                     "crm_id": (c_mod or {}).get("id"), "how": how,
                     "subs": sub_rows})

    total_subs = sum(len(m.get("subs") or []) for m in o_mods)
    return {"ok": True, "crm_course_id": int(crm_course_id),
            "crm_course_name": crm.get("course_name", ""),
            "modules": mods_map, "submodules": subs_map,
            "report": {"odin_modules": len(o_mods), "crm_modules": len(c_mods),
                       "odin_subs": total_subs, "crm_subs": crm.get("total_subs", 0),
                       "mapped_modules": len(mods_map), "mapped_subs": len(subs_map),
                       "by_title": by_title, "by_position": by_pos, "unmapped": unmapped,
                       "rows": rows}}


def link(course_id: str, crm_course_id: int | str) -> dict:
    """Map an Odin course onto a CRM course and persist the ids on every node."""
    import repositories                       # local import — repositories imports paths, not us
    rec = repositories.read_history_record(course_id)
    if not rec:
        return {"ok": False, "error": f"Odin course {course_id} not found."}
    m = build_mapping(rec, crm_course_id)
    if not m.get("ok"):
        return m
    repositories.set_crm_link(course_id, m["crm_course_id"], m["modules"], m["submodules"])
    _ASSIGN["key"] = None                      # course→CRM assignment just changed
    log.info("CRM link: odin %s → crm %s (%s modules, %s sub-modules mapped)",
             course_id, m["crm_course_id"], len(m["modules"]), len(m["submodules"]))
    return {"ok": True, "crm_course_id": m["crm_course_id"],
            "crm_course_name": m["crm_course_name"], "report": m["report"]}


def unlink(course_id: str) -> dict:
    """Drop a course's CRM ids — its own and every module / sub-module's."""
    import repositories
    if not repositories.set_crm_link(course_id, None):
        return {"ok": False, "error": f"Odin course {course_id} not found."}
    _ASSIGN["key"] = None
    return {"ok": True}


def preview(course_id: str, crm_course_id: int | str) -> dict:
    """What linking WOULD map, without writing anything."""
    import repositories
    rec = repositories.read_history_record(course_id)
    if not rec:
        return {"ok": False, "error": f"Odin course {course_id} not found."}
    return build_mapping(rec, crm_course_id)


def metrics() -> dict:
    """Catalog-wide numbers for the page's KPI row: the CRM's own shape, how much
    of it Odin has, and what generating the rest would cost in wall-clock time.

    Reads only index.json (already has per-course counts), so it stays cheap even
    though it spans all ~3.3k courses."""
    idx = _index()
    rows = idx.get("list") or []
    if not rows:
        return {"synced": False}

    with_mods = [r for r in rows if r["modules"]]
    empty = len(rows) - len(with_mods)
    subs_total = sum(r["subs"] for r in rows)
    biggest = max(rows, key=lambda r: r["subs"])

    # Duplicate course names in the CRM — same name, different id (e.g. 'Fellowship
    # in Regional Anesthesia' is both 3342 and 3405). Any title-based sync would
    # pick one arbitrarily, so surface the count rather than let it stay invisible.
    seen: dict[str, list] = {}
    for r in rows:
        seen.setdefault(r["norm"], []).append(r)
    dupes = {k: v for k, v in seen.items() if len(v) > 1}
    dupe_examples = [{"name": v[0]["course_name"],
                      "ids": [x["id"] for x in v],
                      "subs": [x["subs"] for x in v]}
                     for v in sorted(dupes.values(), key=lambda v: -len(v))[:8]]

    # ── Odin overlap ────────────────────────────────────────────────────────
    locals_ = _local_courses()
    matched, done_subs, matched_subs = [], 0, 0
    for r in rows:
        m = _match(r["id"], r["course_name"], locals_)
        if not m:
            continue
        matched.append({"crm_id": r["id"], "crm_name": r["course_name"],
                        "odin_id": m["course_id"], "subs": r["subs"],
                        "decks_done": m["decks_done"], "level": m["level"],
                        "name_matches": m["exact"]})
        done_subs += m["decks_done"]
        matched_subs += r["subs"]

    # Odin courses that no CRM course matched — parsed from a PDF but not in the
    # catalog (or named too differently to match). Worth surfacing: they are the
    # rows a future CRM push would have to create rather than update.
    linked = {m["odin_id"] for m in matched}
    unlinked = [{"course_id": l["course_id"], "title": l["title"], "subs": l["subs"],
                 "decks_done": l["decks_done"]} for l in locals_
                if l["course_id"] not in linked]

    try:
        import metrics as engine_metrics
        deck_ms = engine_metrics.avg_deck_ms()
    except Exception:
        deck_ms = 270_000

    remaining = max(matched_subs - done_subs, 0)
    return {
        "synced": True,
        "synced_at": idx.get("synced_at", ""),
        # CRM shape
        "courses": len(rows),
        "courses_with_modules": len(with_mods),
        "courses_empty": empty,
        "empty_pct": round(100 * empty / len(rows)),
        "modules": sum(r["modules"] for r in rows),
        "subs": subs_total,
        "avg_modules": round(sum(r["modules"] for r in with_mods) / max(len(with_mods), 1), 1),
        "avg_subs": round(subs_total / max(len(with_mods), 1), 1),
        "biggest": {"id": biggest["id"], "name": biggest["course_name"],
                    "modules": biggest["modules"], "subs": biggest["subs"]},
        "duplicate_names": len(dupes),
        "duplicate_courses": sum(len(v) for v in dupes.values()),
        "duplicate_examples": dupe_examples,
        # Odin overlap
        "in_odin": len(matched),
        "odin_subs": matched_subs,
        "decks_done": done_subs,
        "coverage_pct": round(100 * done_subs / matched_subs) if matched_subs else 0,
        "catalog_pct": round(100 * done_subs / subs_total, 2) if subs_total else 0,
        "remaining_subs": remaining,
        "avg_deck_ms": deck_ms,
        "eta_hours": round(remaining * deck_ms / 3_600_000, 1),
        # full-catalog scale, for planning
        "all_eta_hours": round(subs_total * deck_ms / 3_600_000),
        "matched": sorted(matched, key=lambda m: -m["subs"]),
        "unlinked": sorted(unlinked, key=lambda u: -u["decks_done"]),
    }


def course(cid: int | str) -> dict | None:
    """Full module → sub-module tree for one CRM course, with the matched Odin
    course (if any) and per-sub-module deck status attached."""
    p = paths.CRM_COURSES_DIR / f"{cid}.json"
    if not p.exists():
        return None
    try:
        c = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None

    name = c.get("course_name", "")
    local = _match(c.get("id"), name, _local_courses())
    # When the course is mapped, deck status and the Odin node id come from the
    # stored crm_submodule_id — real identity. Only fall back to the positional
    # sub-number for a course that is merely *suggested*, not yet mapped.
    done_pos: set[str] = set()
    done_crm: set = set()
    odin_by_crm: dict = {}
    if local:
        import repositories
        pre = f"{local['course_id']}__"
        for f in paths.DECKIDX_DIR.glob(f"{pre}*.json"):
            done_pos.add(f.name[len(pre):-len(".json")])
            try:
                sid = json.loads(f.read_text(encoding="utf-8")).get("crm_submodule_id")
            except Exception:
                sid = None
            if sid is not None:
                done_crm.add(sid)
        if local.get("linked"):
            rec = repositories.read_history_record(local["course_id"]) or {}
            odin_by_crm = {s["crm_submodule_id"]: s["id"]
                           for m in rec.get("modules") or []
                           for s in m.get("subs") or []
                           if s.get("crm_submodule_id") is not None}

    total = generated = 0
    for mi, m in enumerate(c.get("modules") or [], 1):
        for si, s in enumerate(m.get("submodules") or [], 1):
            total += 1
            s["subnum"] = f"{mi}.{si}"          # display label only — never a key
            s["odin_id"] = odin_by_crm.get(s.get("id"))
            s["generated"] = (s["id"] in done_crm) if odin_by_crm else (f"{mi}_{si}" in done_pos)
            generated += s["generated"]
    return {**c, "odin": local, "total_subs": total, "generated": generated,
            "linked": bool(local and local.get("linked"))}
