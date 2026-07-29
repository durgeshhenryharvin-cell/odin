"""Odin v2 — CRM content (the files the CRM actually holds).

services/crm.py reads the CRM's *structure* — course → module → sub-module titles
and ids. It says nothing about CONTENT. Two further read endpoints do:

    GET course/ppts?course_id=<id>                → files attached to a course's modules
    GET course/sub-module/ppts?submodule_id=<id>  → files attached to ONE sub-module

Both are unauthenticated and answer a bare JSON ARRAY of content records:

    [{"id":54251, "title":"…",
      "file_path":     "https://…cloudfront.net/images/1785224297896946368.pptx",
      "file_path_new":  null,                    ← null on most real rows
      "module_id":28279, "module":"…",
      "submodule_id":142625, "submodule":"…",
      "url":           "https://…cloudfront.net/images/1785224297896946368.pptx"}]

`url` is the CRM's own file_path_new → file_path coalesce, so it is the only file
field worth reading; the other two are traps.

Three facts drive everything below:

  • The endpoint is named "ppts" but returns ANY file type — live data holds .docx
    and .xlsx. Nothing here may assume PowerPoint; `kind` classifies every row and
    `viewer` is None for anything that cannot be previewed.

  • The files sit on a PUBLIC CloudFront bucket. That is exactly what Microsoft's
    Office Online viewer needs — it fetches the file from its own servers, so a
    localhost URL can never work. This is why decks pushed to the CRM can be
    previewed here while /api/decks/pptx-preview still cannot (it would need
    ODIN_PUBLIC_BASE_URL and a publicly reachable host).

  • There is NO bulk endpoint. Content costs one request per sub-module, so a
    200-sub-module course costs 200 calls. Two defences: `for_submodules()` fans
    them out concurrently server-side so the page pays one round trip per module,
    and every answer is cached briefly.
"""
import json
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

from config import settings
from logs import get_logger

log = get_logger(__name__)

# Microsoft's hosted Office viewer — the same service routers/assets.py uses for
# locally rendered decks. It renders Office formats from a PUBLIC url; it does NOT
# accept PDF (browsers render those natively), which is why _viewer() splits them.
OFFICE_EMBED = "https://view.officeapps.live.com/op/embed.aspx?src="

# These responses are a few hundred bytes, unlike the ~9 MB catalog — so the
# catalog's 120s timeout would only mean waiting two minutes on a dead host. Kept
# as a constant rather than a setting: there is nothing here worth tuning per site.
_TIMEOUT = 20

# How long a content answer is reused. Short — the point of this page is to show
# what the CRM holds *now*, so a stale answer is worse than a second request. It
# exists to stop expand/collapse cycles hammering the CRM, nothing more.
_TTL = 60

# Bounds on the concurrent fan-out. Modules top out around 25 sub-modules, so 8
# workers empties one in ~3 waves while staying polite to the CRM.
_WORKERS = 8
_MAX_BATCH = 80

# file extension → what it is. Anything absent is "other": listed, never previewed.
_KINDS = {
    "pptx": "powerpoint", "ppt": "powerpoint", "ppsx": "powerpoint",
    "pdf": "pdf",
    "docx": "word", "doc": "word",
    "xlsx": "excel", "xls": "excel", "csv": "excel",
}
_OFFICE = {"powerpoint", "word", "excel"}


def _base() -> str:
    """API root, derived from the configured catalog URL so both read paths follow
    the same host and prefix without a second setting to keep in sync."""
    u = settings.crm_url
    return u[:u.rindex("/course/")] if "/course/" in u else u.rsplit("/", 2)[0]


def _get(path: str, **params) -> list:
    """GET one content endpoint and return its list of records."""
    url = f"{_base()}/{path}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"Accept": "application/json",
                                               "User-Agent": "Odin/0.2 (crm-content)"})
    with urllib.request.urlopen(req, timeout=_TIMEOUT) as r:
        data = json.loads(r.read().decode("utf-8"))
    # A bare array is what the CRM sends today. Tolerate a wrapped shape too, so a
    # future {status, data:[…]} standardisation degrades to empty rather than a 500.
    if isinstance(data, dict):
        for k in ("data", "content", "ppts", "list", "result"):
            if isinstance(data.get(k), list):
                return data[k]
        return []
    return data if isinstance(data, list) else []


def _ext(url: str) -> str:
    last = urllib.parse.urlparse(url or "").path.rsplit("/", 1)[-1]
    return last.rsplit(".", 1)[-1].lower() if "." in last else ""


def _filename(url: str) -> str:
    """Basename for display, with the CRM's upload-timestamp prefix stripped:
    '1785152710_Sub-Module_1.1_History.pptx' → 'Sub-Module_1.1_History.pptx'.

    Only strips a leading run of digits followed by '_', so the legacy
    '/images/1785224297896946368.pptx' form (no underscore) is left intact."""
    name = urllib.parse.unquote(urllib.parse.urlparse(url or "").path.rsplit("/", 1)[-1])
    head, sep, tail = name.partition("_")
    return tail if (sep and tail and head.isdigit() and len(head) >= 9) else name


def _viewer(url: str, kind: str) -> str | None:
    """The URL to drop in an <iframe>, or None if this file cannot be previewed.

    Office formats go through Microsoft's viewer, which downloads the file onto its
    own servers first — fine here, because CloudFront is public and anonymous. PDFs
    are handed over directly: browsers render them natively and the Office viewer
    rejects them."""
    if not url:
        return None
    if kind in _OFFICE:
        return OFFICE_EMBED + urllib.parse.quote(url, safe="")
    if kind == "pdf":
        return url
    return None


def _row(r: dict) -> dict:
    """One CRM content record → the shape the page renders."""
    url = (r.get("url") or r.get("file_path_new") or r.get("file_path") or "").strip()
    kind = _KINDS.get(_ext(url), "other")
    return {
        "id": r.get("id"),
        "title": (r.get("title") or "").strip(),
        "url": url,
        "ext": _ext(url),
        "kind": kind,
        "filename": _filename(url),
        "viewer": _viewer(url, kind),
        "module_id": r.get("module_id"),
        "module": (r.get("module") or "").strip(),
        "submodule_id": r.get("submodule_id"),
        "submodule": (r.get("submodule") or "").strip(),
    }


def _bundle(rows: list) -> dict:
    """Normalise a record list and count what's in it.

    Rows with no usable url are dropped — the CRM does hold them, but a file
    reference that points nowhere is noise on a page about what exists."""
    files = [f for f in (_row(r) for r in rows if isinstance(r, dict)) if f["url"]]
    return {"ok": True, "files": files, "count": len(files),
            "viewable": sum(1 for f in files if f["viewer"]),
            "decks": sum(1 for f in files if f["kind"] == "powerpoint")}


_CACHE: dict = {}


def _cached(key: tuple, fetch):
    hit = _CACHE.get(key)
    now = time.time()
    if hit and now - hit[0] < _TTL:
        return hit[1]
    val = fetch()
    _CACHE[key] = (now, val)
    return val


def _safe(key: tuple, fetch, what: str) -> dict:
    """Fetch + normalise, turning any transport failure into a reportable answer.

    The page renders one of these per sub-module; a raised exception would take out
    a whole module's row, so a failed lookup degrades to an empty, flagged bundle."""
    try:
        return _bundle(_cached(key, fetch))
    except Exception as e:
        log.warning("CRM content (%s) failed: %s", what, e)
        return {"ok": False, "error": str(e), "files": [], "count": 0,
                "viewable": 0, "decks": 0}


# ── public API ──────────────────────────────────────────────────────────────
def for_course(course_id) -> dict:
    """Files attached at MODULE level under one course."""
    return _safe(("course", str(course_id)),
                 lambda: _get("course/ppts", course_id=course_id),
                 f"course {course_id}")


def for_submodule(submodule_id) -> dict:
    """Files attached to ONE sub-module — the deck-level view."""
    return _safe(("sub", str(submodule_id)),
                 lambda: _get("course/sub-module/ppts", submodule_id=submodule_id),
                 f"sub-module {submodule_id}")


def for_submodules(ids: list) -> dict:
    """Content for MANY sub-modules at once, keyed by id (as a string).

    The CRM has no bulk endpoint, so this still costs one request per id — but it
    issues them CONCURRENTLY from the server rather than serially from the browser,
    and answers in one response. Opening a 25-sub-module module is then a single
    round trip for the page instead of 25.

    Over-long lists are truncated rather than refused, and the cut is reported so
    the page can say so instead of silently showing less than it was asked for."""
    wanted = [str(i).strip() for i in (ids or []) if str(i).strip()]
    ids_ = wanted[:_MAX_BATCH]
    out: dict = {}
    if not ids_:
        return {"ok": True, "content": out, "truncated": 0}
    with ThreadPoolExecutor(max_workers=_WORKERS) as ex:
        futs = {ex.submit(for_submodule, i): i for i in ids_}
        for f in as_completed(futs):
            sid = futs[f]
            try:
                out[sid] = f.result()
            except Exception as e:                      # belt-and-braces; _safe already catches
                log.warning("CRM content batch (%s) failed: %s", sid, e)
                out[sid] = {"ok": False, "error": str(e), "files": [],
                            "count": 0, "viewable": 0, "decks": 0}
    return {"ok": True, "content": out, "truncated": len(wanted) - len(ids_)}
