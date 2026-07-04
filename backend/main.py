"""Odin v2 — FastAPI backend.

Pipeline: parse curriculum PDF → generate content JSON (parallel, gold Module-3
pedagogy) → deterministic validate → render gold-format PPTX/PDF via sif_engine.

No per-module Python is ever authored; the format is engine-locked, so this is
fast and the output always matches the gold modules.

Run (port 1201 — required):
    uvicorn main:app --reload --port 1201
"""
import asyncio
import hashlib
import io
import json
import os
import re
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

# Make the v2 engine importable.
ENGINE = Path(__file__).resolve().parent.parent / "engine"
sys.path.insert(0, str(ENGINE))

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from pypdf import PdfReader

import generate as gen          # Claude → deck JSON (parallel)
import render as rnd            # deck JSON → formatted PPTX/PDF
import images as imgbank        # verified-asset cache (image_spec → file)
import metrics                  # usage + quality event log (dashboard)
from schema import validate     # deterministic gates
from templates import list_engines   # pluggable slide-format engines (dropdown)

GEN_DIR = Path(__file__).resolve().parent.parent / "generated"
GEN_DIR.mkdir(exist_ok=True)
DECKS_DIR = GEN_DIR / "decks"
DECKS_DIR.mkdir(exist_ok=True)
CURRIC_DIR = GEN_DIR / "curricula"   # full curriculum text, kept server-side (never round-tripped)
CURRIC_DIR.mkdir(exist_ok=True)
HISTORY_DIR = GEN_DIR / "history"    # parsed course outlines, so a curriculum is parsed ONCE
HISTORY_DIR.mkdir(exist_ok=True)


def _history_path(course_id: str) -> Path:
    return HISTORY_DIR / f"{course_id}.json"


def _load_curriculum(course_id: str | None) -> str:
    """Return the stored curriculum text for a course_id, or '' if none."""
    if not course_id:
        return ""
    p = CURRIC_DIR / f"{course_id}.txt"
    try:
        return p.read_text(encoding="utf-8") if p.exists() else ""
    except Exception:
        return ""


def _load_course_title(course_id: str | None) -> str:
    if not course_id:
        return ""
    p = CURRIC_DIR / f"{course_id}.title"
    try:
        return p.read_text(encoding="utf-8").strip() if p.exists() else ""
    except Exception:
        return ""


def _fellowship_label(course_title: str) -> str:
    """Turn a parsed course title into the banner's '… Fellowship in X' label,
    dropping any leading 'Swiss IMR by Henry Harvin' so the banner isn't doubled."""
    t = (course_title or "").strip()
    i = t.lower().find("fellowship")
    return t[i:].strip() if i != -1 else t

app = FastAPI(title="Odin v2 API", version="0.2.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


def _cli_ok() -> bool:
    return gen._CLI.exists()


@app.get("/api/health")
def health():
    return {"status": "ok", "version": "0.2.0", "model": gen.MODEL,
            "engine_dir": rnd.ENGINE_DIR, "ready": _cli_ok(),
            "reference": "gold Module 3"}


# ── Parse curriculum PDF → course → modules → sub-modules ───────────────────
# Bump when the parse logic changes so cached outlines from an older parser are
# re-parsed automatically. v3: deterministic (no-LLM) parser — each bulleted "Sub
# Module Name" line is its own sub-module; stable, instant, zero tokens.
PARSER_VERSION = 3

_BULLET = r"[●•▪‣⁃◦∙]"                       # sub-module bullet marks
_MODULE_HDR = re.compile(r"\bModule\s+(\d+)\b", re.I)


def _clean(s: str) -> str:
    """Collapse pypdf's doubled spaces/newlines and trim marks/punctuation."""
    return re.sub(r"\s+", " ", (s or "").replace("®", " ")).strip(" \t\n\r-–—:•●")


def _parse_curriculum_text(text: str) -> dict:
    """Deterministic curriculum parser — NO LLM. The PDF is a Module/Sub-Module
    table: each 'Module N' heading owns the bulleted lines beneath it, and EVERY
    bullet is one sub-module. Pure rules → same input always yields the same output,
    instant, zero tokens. Handles pypdf column-scramble by (a) taking the module
    name from the first non-bullet line in the block wherever it lands, and (b)
    stripping any leaked module name back out of a bullet's text."""
    matches = list(_MODULE_HDR.finditer(text))
    modules = []
    for i, mo in enumerate(matches):
        no = int(mo.group(1))
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        block = text[mo.end():end]
        # module name = first non-empty, non-bullet line in the block
        name = ""
        for line in block.splitlines():
            t = line.strip()
            if not t or re.match(_BULLET, t):
                continue
            name = _clean(t)
            if name:
                break
        # sub-modules = every bullet in the block (drop a leaked module name)
        subs = []
        for seg in re.split(_BULLET, block):
            title = _clean(seg)
            if name and name in title:
                title = _clean(title.replace(name, " "))
            if title:
                subs.append({"title": title, "topics": [], "status": "ready"})
        modules.append({"no": no, "title": name or f"Module {no}", "subs": subs})
    # course title = header text before the first 'Module N', minus column labels
    head = text[:matches[0].start()] if matches else text
    head = re.sub(r"sub\s*module\s+name", " ", head, flags=re.I)
    head = re.sub(r"module\s+name", " ", head, flags=re.I)
    head = re.sub(r"module\s+no\.?", " ", head, flags=re.I)
    head = re.sub(r"duration.*?months", " ", head, flags=re.I)
    return {"course_title": _clean(head) or "Curriculum", "modules": modules}


@app.post("/api/parse")
async def parse(file: UploadFile = File(...), force: bool = False):
    raw = await file.read()
    try:
        reader = PdfReader(io.BytesIO(raw))
        text = "\n".join(p.extract_text() or "" for p in reader.pages)
    except Exception as e:
        raise HTTPException(400, f"Could not read PDF: {e}")
    if len(text.strip()) < 40:
        raise HTTPException(422, "No extractable text (scanned image?).")

    # course_id is a hash of the PDF text → the SAME curriculum maps to the same
    # record. If we've parsed it before, return the cached outline. Bumping
    # PARSER_VERSION invalidates outlines from an older parser so a fixed parser
    # automatically re-parses stale curricula once, with no user action.
    course_id = hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]
    if not force and _history_path(course_id).exists():
        try:
            rec = json.loads(_history_path(course_id).read_text())
            if rec.get("parser_version") == PARSER_VERSION:
                rec["cached"] = True
                metrics.set_context(course_id=course_id, course=rec.get("course_title"))
                metrics.record("parse_cached")
                return rec
        except Exception:
            pass

    metrics.set_context(course_id=course_id)
    result = _parse_curriculum_text(text)
    if not result["modules"]:
        raise HTTPException(422, "No 'Module N' headings found — is this a "
                                 "Module/Sub-Module curriculum PDF?")
    try:
        metrics.record("parse_code")   # deterministic parse (0 tokens)
    except Exception:
        pass
    result["course_id"] = course_id
    result["cached"] = False
    # Every bullet IS a sub-module, so the count should match exactly. A shortfall
    # means pypdf mangled the table badly — surface it rather than silently truncate.
    src_bullets = len(re.findall(_BULLET, text))
    got_subs = sum(len(m.get("subs", []) or []) for m in result["modules"])
    if src_bullets and got_subs < src_bullets:
        result["parse_warning"] = (
            f"Extracted {got_subs} sub-modules but the curriculum lists {src_bullets} "
            f"bulleted items — {src_bullets - got_subs} may be missing (PDF layout).")
    # Persist: (a) full curriculum text for grounding, (b) the parsed OUTLINE in
    # history so this curriculum is never parsed again — reopen and continue.
    try:
        (CURRIC_DIR / f"{course_id}.txt").write_text(text, encoding="utf-8")
        (CURRIC_DIR / f"{course_id}.title").write_text(
            result.get("course_title", ""), encoding="utf-8")
        record = {**result, "filename": file.filename,
                  "parser_version": PARSER_VERSION,
                  "parsed_at": datetime.now().strftime("%Y-%m-%d %H:%M")}
        _history_path(course_id).write_text(json.dumps(record, ensure_ascii=False))
    except Exception:
        result["course_id"] = None
    return result


# ── Curriculum history (parsed once, reusable) ─────────────────────────────
@app.get("/api/history")
def history():
    """List previously-parsed curricula so the user can resume without re-parsing."""
    out = []
    for f in HISTORY_DIR.glob("*.json"):
        try:
            r = json.loads(f.read_text())
        except Exception:
            continue
        mods = r.get("modules", []) or []
        out.append({
            "course_id": r.get("course_id"),
            "course_title": r.get("course_title", ""),
            "filename": r.get("filename", ""),
            "modules": len(mods),
            "subs": sum(len(m.get("subs", []) or []) for m in mods),
            "parsed_at": r.get("parsed_at", ""),
        })
    out.sort(key=lambda x: x.get("parsed_at") or "", reverse=True)
    return {"courses": out}


@app.get("/api/history/{course_id}")
def history_get(course_id: str):
    """Return the full saved outline for a course, to restore it without parsing."""
    p = _history_path(course_id)
    if not p.exists():
        raise HTTPException(404, "not in history")
    return json.loads(p.read_text())


class CourseRef(BaseModel):
    course_id: str


@app.post("/api/history/delete")
def history_delete(req: CourseRef):
    """Remove a curriculum from history (and its stored text)."""
    for p in (_history_path(req.course_id),
              CURRIC_DIR / f"{req.course_id}.txt",
              CURRIC_DIR / f"{req.course_id}.title"):
        try:
            p.unlink()
        except Exception:
            pass
    return {"ok": True}


# ── Generate content JSON (streamed progress) ──────────────────────────────
class GenReq(BaseModel):
    subnum: str
    title: str
    topics: list[str] = []
    curriculum_text: str = ""
    course_id: str | None = None   # server-side curriculum handle from /api/parse
    fellowship: str | None = None  # course banner override; else derived from course title
    model: str | None = None
    engine: str | None = None   # template/format engine id (from the frontend dropdown)
    render: bool = True   # also render to PPTX/PDF when generation+validation pass
    resume: bool = False  # continue from a stopped run's saved progress
    img_agent: bool = True   # Option 1 — token-free image agent (default ON)
    img_ai: bool = False     # Option 2 — AI vision-verified images (costs tokens)


# Live jobs keyed by sub-module number, so /api/stop can cancel one mid-run.
JOBS: dict[str, "gen.Job"] = {}

# The Claude subscription throttles CONCURRENT CLI calls — running two decks at
# once makes every section stall and time out. So generation is serialized: at
# most ODIN_MAX_CONCURRENT_DECKS run at a time (default 1); the rest queue and
# stream a "Queued…" status until a slot frees. This removes the whole class of
# contention timeouts no matter how the user clicks. Raise only on a plan that
# tolerates real concurrency.
import threading as _threading
GEN_SLOTS = _threading.Semaphore(int(os.environ.get("ODIN_MAX_CONCURRENT_DECKS", "1")))


def _key(course_id: str | None, subnum: str) -> str:
    """Stable per-deck identity = course_id + sub-module number. Two DIFFERENT
    courses that happen to share a sub-module number (e.g. both have a '1.1') get
    different files and different in-memory job state, so one course can never
    reuse another course's stale deck. `none` stands in for a missing course_id."""
    return f"{(course_id or 'none')}__{subnum.replace('.', '_')}"


def _deck_path(key: str) -> Path:
    return GEN_DIR / f"deck_{key}.json"


def _deck_quality(deck: dict) -> dict:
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


def _partial_path(key: str) -> Path:
    return GEN_DIR / f"deck_{key}_partial.json"


# ── Resumable-job index ────────────────────────────────────────────────────
# A small sidecar per sub-module holding the context needed to RESUME it after
# any interruption (token limit, network drop, power-off, app/server close). It
# survives on disk, so on reopen the UI can list resumable decks and continue
# them with no re-parse — this is what makes a crashed run pick up where it left.
JOBS_DIR = GEN_DIR / "jobs"
JOBS_DIR.mkdir(exist_ok=True)


def _job_path(key: str) -> Path:
    return JOBS_DIR / f"{key}.json"


# ── Completed-deck index (per course_id + subnum, so it survives reloads and is
# correct even when two courses share a sub-module number like "1.1") ──────────
DECKIDX_DIR = GEN_DIR / "deck_index"
DECKIDX_DIR.mkdir(exist_ok=True)


def _deckidx_path(course_id: str | None, subnum: str) -> Path:
    return DECKIDX_DIR / f"{(course_id or 'none')}__{subnum.replace('.', '_')}.json"


def _record_deck(req: "GenReq", deck: dict, pdf: str, pptx: str, pages: int, images: int):
    """Persist a completed deck so the UI can show ✓ + downloads on reload/reopen."""
    try:
        q = _deck_quality(deck)
        rec = {"course_id": req.course_id, "subnum": req.subnum, "title": req.title,
               "pdf": pdf, "pptx": pptx, "pages": pages, "images": images,
               "engine": req.engine, "quality": q.get("quality"), "slides": q.get("slides"),
               "completed_at": datetime.now().strftime("%Y-%m-%d %H:%M")}
        _deckidx_path(req.course_id, req.subnum).write_text(json.dumps(rec, ensure_ascii=False))
    except Exception:
        pass


def _write_job(req: "GenReq", status: str, message: str | None = None):
    try:
        rec = {
            "subnum": req.subnum, "title": req.title, "topics": req.topics,
            "course_id": req.course_id, "fellowship": req.fellowship,
            "model": req.model, "engine": req.engine, "render": req.render,
            "status": status,
            # persisted so a batch job can be fully rebuilt after a server restart
            "img_agent": req.img_agent, "img_ai": req.img_ai,
        }
        if message is not None:
            rec["message"] = message
        _job_path(_key(req.course_id, req.subnum)).write_text(json.dumps(rec, ensure_ascii=False))
    except Exception:
        pass


def _stamp_job(key: str, **updates):
    """Best-effort: merge fields (status/message/…) into an existing job file so
    /api/jobs (and the polling UI) can show what a background batch job is doing.
    `key` is the course-scoped id from _key()."""
    p = _job_path(key)
    try:
        d = json.loads(p.read_text())
    except Exception:
        return
    d.update(updates)
    try:
        p.write_text(json.dumps(d, ensure_ascii=False))
    except Exception:
        pass


def _set_job_message(key: str, message: str):
    _stamp_job(key, message=message)


def _clear_job(key: str):
    for p in (_job_path(key), _partial_path(key)):
        try:
            p.unlink()
        except Exception:
            pass


# ── Core generate→validate→images→render pipeline (connection-independent) ──
# Extracted so BOTH the live SSE endpoint and the background batch worker run the
# exact same steps. `emit(event, **fields)` receives progress/terminal events;
# the caller registers JOBS[subnum] and writes the initial "running" job file.
def _generate_job(req: "GenReq", job: "gen.Job", emit) -> str:
    """Run the pipeline and return the terminal outcome
    ("done" | "paused" | "stopped" | "error") so a caller (the batch worker) can
    decide whether to auto-resume. The live SSE caller ignores the return value."""
    slot = False
    outcome = "error"
    t0 = time.time()
    key = _key(req.course_id, req.subnum)
    partial = _partial_path(key)
    deckfile = _deck_path(key)
    metrics.set_context(course_id=req.course_id,
                        course=_load_course_title(req.course_id), subnum=req.subnum)
    try:
        if not GEN_SLOTS.acquire(blocking=False):
            emit("progress", message="Queued — another deck is generating; will start automatically…")
            while not GEN_SLOTS.acquire(timeout=2):
                if job.cancelled():
                    raise gen.Cancelled()
        slot = True
        curriculum = req.curriculum_text or _load_curriculum(req.course_id)
        if req.resume and not partial.exists() and deckfile.exists():
            emit("progress", message="Resuming — content complete, finishing images & render…")
            deck = json.loads(deckfile.read_text())
        else:
            deck = gen.generate_deck(
                req.subnum, req.title, req.topics, curriculum,
                model=req.model, progress=lambda m: emit("progress", message=m),
                job=job, partial_path=str(partial), resume=req.resume)
        label = _fellowship_label(req.fellowship or _load_course_title(req.course_id))
        if label:
            deck["fellowship"] = label
        if req.engine:
            deck["engine"] = req.engine   # record the chosen format on the deck
        # The output FILENAME must track the curriculum outline (this exact
        # sub-module number + name), not the model's reworded deck title. These
        # dedicated fields are used only by the renderer for the file base; the
        # on-slide title (deck["title"]) is left untouched.
        deck["submodule_num"] = req.subnum
        deck["submodule_title"] = req.title
        deckfile.write_text(json.dumps(deck, indent=2, ensure_ascii=False))
        report = deck.get("_validation", validate(deck))
        emit("validated", ok=report["ok"], errors=report["errors"],
             warnings=report["warnings"], est_slides=report.get("est_slides"))
        if req.render:
            img_mode = ("both" if req.img_agent and req.img_ai
                        else "ai" if req.img_ai
                        else "agent" if req.img_agent else None)
            if img_mode:
                lbl = {"agent": "free agent", "ai": "AI vision", "both": "agent + AI"}[img_mode]
                emit("progress", message=f"Sourcing slide images ({lbl})…")
                stats = imgbank.attach_auto(
                    deck, say=lambda m: emit("progress", message=m),
                    mode=img_mode, target=12, should_cancel=job.cancelled)
                if stats.get("cancelled"):
                    raise gen.Cancelled()
                hits = stats.get("image_hits", 0)
                if hits < 8:
                    emit("progress", message=f"⚠ only {hits} images found "
                         f"(target ≥8) — rest use the clinical-pearl layout")
            else:
                hits = 0
                emit("progress", message="Images off — using clinical-pearl layout.")
            deckfile.write_text(json.dumps(deck, indent=2, ensure_ascii=False))
            emit("progress", message=f"Rendering PDF… ({hits} real images)")
            pptx, pdf, pages = rnd.render_deck(deck, str(DECKS_DIR), engine=req.engine)
            _record_deck(req, deck, os.path.basename(pdf), os.path.basename(pptx), pages, hits)
            emit("done", pdf=os.path.basename(pdf), pptx=os.path.basename(pptx),
                 pages=pages, subnum=req.subnum, validation=report, images=hits)
        else:
            emit("done", subnum=req.subnum, validation=report, pdf=None)
        try:
            metrics.record("deck", ms=int((time.time() - t0) * 1000),
                           ok=report.get("ok"), warnings=len(report.get("warnings", [])),
                           repairs=(report.get("repair_attempts") or 0),
                           **_deck_quality(deck))
        except Exception:
            pass
        _clear_job(key)
        outcome = "done"
    except gen.Paused as p:
        outcome = "paused"
        _write_job(req, "paused")
        emit("paused", subnum=req.subnum, reason=str(p.reason),
             resumable=partial.exists() or deckfile.exists())
    except gen.Cancelled:
        outcome = "stopped"
        _write_job(req, "stopped")
        emit("stopped", subnum=req.subnum,
             resumable=partial.exists() or deckfile.exists())
    except Exception as e:
        outcome = "error"
        traceback.print_exc()
        _write_job(req, "error")
        emit("error", message=str(e),
             resumable=partial.exists() or deckfile.exists())
    finally:
        if slot:
            GEN_SLOTS.release()
        JOBS.pop(key, None)
    return outcome


# ── Server-side batch queue (one click → whole course, connection-independent) ─
# The queue lives in the SERVER, not the browser: closing the tab / browser does
# NOT cancel these. A single worker drains them one at a time (still gated by
# GEN_SLOTS), so the whole course generates unattended as long as the server runs.
import queue as _queue

BATCH_Q: "_queue.Queue[GenReq]" = _queue.Queue()
BATCH_QUEUED: set = set()          # subnums waiting in the batch queue (not yet running)
BATCH_CANCELLED: set = set()       # queued subnums the user removed before they ran
_BATCH_LOCK = _threading.Lock()
_BATCH_WORKER_UP = False

# A batch job that hits gen.Paused (usage limit / network) has no browser to drive
# the resume, so the SERVER auto-resumes it after a backoff — this is what keeps an
# unattended overnight run alive through a nightly usage-limit reset. Pending waits
# are tracked so Stop can cancel them.
BATCH_RETRY_TIMERS: dict = {}      # key -> _threading.Timer for a pending resume
BATCH_RETRY_COUNT: dict = {}       # key -> consecutive pauses (escalating backoff)
_PAUSE_BACKOFF = [60, 120, 300, 600, 900, 1800]   # seconds; last value is the cap
# NOTE: JOBS / BATCH_QUEUED / BATCH_CANCELLED / BATCH_RETRY_* are all keyed by the
# course-scoped _key(course_id, subnum), never by the bare sub-module number — so
# two courses that share a '1.1' have independent job state.


def _with_resume(req: "GenReq") -> "GenReq":
    """A copy of req with resume=True (the partial is on disk after a pause)."""
    return req.model_copy(update={"resume": True})


def _schedule_batch_retry(req: "GenReq"):
    """Re-queue a paused sub-module after an escalating backoff so the batch drains
    itself through transient usage-limit / network pauses with no user action."""
    key = _key(req.course_id, req.subnum)
    with _BATCH_LOCK:
        n = BATCH_RETRY_COUNT.get(key, 0)
        BATCH_RETRY_COUNT[key] = n + 1
    delay = _PAUSE_BACKOFF[min(n, len(_PAUSE_BACKOFF) - 1)]
    mins = max(1, round(delay / 60))
    _stamp_job(key, status="paused",
               message=f"Paused (usage/network) — auto-resuming in ~{mins} min…")

    def _fire():
        with _BATCH_LOCK:
            BATCH_RETRY_TIMERS.pop(key, None)
        _enqueue_batch(_with_resume(req))

    t = _threading.Timer(delay, _fire)
    t.daemon = True
    with _BATCH_LOCK:
        old = BATCH_RETRY_TIMERS.pop(key, None)
        if old:
            old.cancel()
        BATCH_RETRY_TIMERS[key] = t
    t.start()


def _cancel_batch_retry(key: str) -> bool:
    """Cancel a pending pause auto-resume for one deck (user stopped it). `key` is
    the course-scoped id from _key()."""
    with _BATCH_LOCK:
        t = BATCH_RETRY_TIMERS.pop(key, None)
        BATCH_RETRY_COUNT.pop(key, None)
    if t:
        t.cancel()
        return True
    return False


def _batch_emit(key: str):
    """A progress sink for batch jobs: persist the latest line to the job file so
    the polling UI can display it (terminal events are handled by _generate_job)."""
    def emit(event, **fields):
        if "message" in fields:
            _set_job_message(key, fields["message"])
    return emit


def _batch_worker():
    while True:
        req = BATCH_Q.get()
        key = _key(req.course_id, req.subnum)
        try:
            with _BATCH_LOCK:
                BATCH_QUEUED.discard(key)
                cancelled = key in BATCH_CANCELLED
                BATCH_CANCELLED.discard(key)
            if cancelled:                    # user removed it before it ran
                _cancel_batch_retry(key)
                _write_job(req, "stopped")
                continue
            if key in JOBS:
                continue                     # already running (e.g. via live SSE)
            # skip if it completed while it sat in the queue
            if _deckidx_path(req.course_id, req.subnum).exists():
                _clear_job(key)
                continue
            job = gen.Job()
            JOBS[key] = job
            _write_job(req, "running")
            outcome = _generate_job(req, job, _batch_emit(key))
            if outcome == "paused":
                _schedule_batch_retry(req)   # server-side auto-resume with backoff
            else:
                with _BATCH_LOCK:            # done / stopped / error → reset backoff
                    BATCH_RETRY_COUNT.pop(key, None)
        except Exception:
            traceback.print_exc()
        finally:
            BATCH_Q.task_done()


def _ensure_batch_worker():
    global _BATCH_WORKER_UP
    with _BATCH_LOCK:
        if _BATCH_WORKER_UP:
            return
        _BATCH_WORKER_UP = True
    _threading.Thread(target=_batch_worker, daemon=True, name="odin-batch").start()


def _enqueue_batch(req: "GenReq") -> bool:
    """Queue one sub-module for background generation. Returns False if it's
    already running or already queued (deduped)."""
    key = _key(req.course_id, req.subnum)
    with _BATCH_LOCK:
        if key in JOBS or key in BATCH_QUEUED:
            return False
        BATCH_CANCELLED.discard(key)   # a fresh enqueue clears a stale cancel
        BATCH_QUEUED.add(key)
    _write_job(req, "queued", message="Queued for batch generation…")
    BATCH_Q.put(req)
    _ensure_batch_worker()
    return True


class StopReq(BaseModel):
    subnum: str
    course_id: str | None = None   # scope to the right course (two courses may share '1.1')


@app.post("/api/stop")
def stop(req: StopReq):
    """Cancel an in-flight generation; the partial progress is kept for Resume.
    Also removes the deck from the background batch queue if it's waiting there."""
    key = _key(req.course_id, req.subnum)
    with _BATCH_LOCK:
        was_queued = key in BATCH_QUEUED
        if was_queued:
            BATCH_CANCELLED.add(key)   # worker will skip it when reached
    # a deck waiting out a pause-retry backoff isn't in JOBS or the queue — kill its timer
    retry_cancelled = _cancel_batch_retry(key)
    if retry_cancelled:
        _stamp_job(key, status="stopped", message="Stopped — resume when ready.")
    job = JOBS.get(key)
    if job:
        job.cancel()
        return {"ok": True, "stopping": True}
    if was_queued or retry_cancelled:
        return {"ok": True, "stopping": True, "note": "removed from batch queue"}
    return {"ok": True, "stopping": False, "note": "no active job"}


@app.get("/api/status/{subnum}")
def status(subnum: str, course_id: str | None = None):
    """Report whether a sub-module is running and/or resumable (has saved work)."""
    key = _key(course_id, subnum)
    return {"running": key in JOBS,
            "resumable": _partial_path(key).exists() or _deck_path(key).exists()}


@app.get("/api/jobs")
def jobs():
    """List sub-modules with saved progress to resume (after a crash/close/limit)."""
    out = []
    for f in sorted(JOBS_DIR.glob("*.json")):
        try:
            d = json.loads(f.read_text())
        except Exception:
            continue
        key = _key(d.get("course_id"), d.get("subnum", ""))
        done = total = 0
        p = _partial_path(key)
        if p.exists():
            try:
                snap = json.loads(p.read_text())
                total = len(snap.get("_stubs") or [])
                done = sum(1 for s in (snap.get("sections") or []) if s)
            except Exception:
                pass
        d["sections_done"], d["sections_total"] = done, total
        d["running"] = key in JOBS
        out.append(d)
    return {"jobs": out}


class DiscardReq(BaseModel):
    subnum: str
    course_id: str | None = None


@app.post("/api/discard")
def discard(req: DiscardReq):
    """Drop a resumable job's saved progress (the user chose not to continue it)."""
    _clear_job(_key(req.course_id, req.subnum))
    return {"ok": True}


@app.post("/api/jobs/clear")
def jobs_clear():
    """Remove ALL saved resumable jobs in one shot — the bulk version of /api/discard,
    powering the 'Discard all' button on the Resume panel. Drains any still-queued
    sub-modules, cancels pending pause-retry timers, stops anything mid-run, and
    deletes every job + partial file so the whole list clears."""
    cleared = []
    # empty the waiting batch queue so drained items aren't re-picked
    while True:
        try:
            r = BATCH_Q.get_nowait()
        except _queue.Empty:
            break
        with _BATCH_LOCK:
            BATCH_QUEUED.discard(_key(r.course_id, r.subnum))
        BATCH_Q.task_done()
    # clear each saved job: cancel if running / waiting a retry, then drop its files
    for f in list(JOBS_DIR.glob("*.json")):
        try:
            d = json.loads(f.read_text())
            sn, cid = d.get("subnum"), d.get("course_id")
        except Exception:
            sn = cid = None
        if not sn:
            try:
                f.unlink()
            except Exception:
                pass
            continue
        key = _key(cid, sn)
        job = JOBS.get(key)
        if job:
            job.cancel()
        _cancel_batch_retry(key)
        with _BATCH_LOCK:
            BATCH_QUEUED.discard(key)
            BATCH_CANCELLED.add(key)   # if it's still in-flight in the worker, skip it
        _clear_job(key)
        cleared.append(sn)
    return {"ok": True, "cleared": cleared, "count": len(cleared)}


@app.get("/api/decks/{course_id}")
def decks(course_id: str):
    """Completed decks for a course, so the UI marks done sub-modules with ✓ +
    downloads whenever the outline is drawn (survives reload / reopen)."""
    out = []
    for f in DECKIDX_DIR.glob(f"{course_id}__*.json"):
        try:
            out.append(json.loads(f.read_text()))
        except Exception:
            pass
    return {"decks": out}


class DeckRef(BaseModel):
    course_id: str | None = None
    subnum: str


@app.post("/api/decks/delete")
def delete_deck(req: DeckRef):
    """Delete a generated sub-module: its rendered PDF/PPTX, completion record,
    deck JSON, and any in-progress state — so it reverts to not-generated."""
    idx = _deckidx_path(req.course_id, req.subnum)
    rec = None
    try:
        if idx.exists():
            rec = json.loads(idx.read_text())
    except Exception:
        pass
    if rec:                       # remove the rendered files
        for fn in (rec.get("pdf"), rec.get("pptx")):
            if fn and "/" not in fn and ".." not in fn:
                try:
                    (DECKS_DIR / fn).unlink()
                except Exception:
                    pass
    key = _key(req.course_id, req.subnum)
    job = JOBS.get(key)           # cancel if it's mid-run
    if job:
        job.cancel()
    for p in (idx, _deck_path(key), _partial_path(key), _job_path(key)):
        try:
            p.unlink()
        except Exception:
            pass
    return {"ok": True}


# ── Monitoring dashboard ───────────────────────────────────────────────────
_BASELINE = GEN_DIR / "metrics_since.txt"


def _get_baseline() -> str | None:
    try:
        return (_BASELINE.read_text(encoding="utf-8").strip() or None)
    except Exception:
        return None


@app.get("/api/metrics")
def metrics_summary(all: bool = False):
    """Aggregated metrics. By default counts from the last Reset baseline; pass
    ?all=true for all-time."""
    return metrics.summarize(since=None if all else _get_baseline())


@app.post("/api/metrics/reset")
def metrics_reset():
    """Set the monitoring baseline to now — the dashboard then counts from here
    (non-destructive: the full log is kept, just filtered)."""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        _BASELINE.write_text(now, encoding="utf-8")
    except Exception:
        pass
    return {"ok": True, "since": now}


@app.get("/dashboard")
def dashboard():
    return FileResponse(str(Path(__file__).resolve().parent / "static" / "dashboard.html"))


@app.post("/api/generate-stream")
async def generate_stream(req: GenReq):
    """Generate → validate → (optionally) render, streaming progress as SSE."""
    if not _cli_ok():
        raise HTTPException(503, "Claude CLI not found.")
    queue: asyncio.Queue = asyncio.Queue()
    loop = asyncio.get_event_loop()

    def emit(event: str, **fields):
        loop.call_soon_threadsafe(queue.put_nowait, {"event": event, **fields})

    # Dedupe: never run the same sub-module twice at once (the #1 cause of the
    # contention timeouts). A second start is refused with a clear message. If the
    # deck is waiting in the background batch queue, pull it out so this live run
    # takes over (no double-generation).
    key = _key(req.course_id, req.subnum)
    with _BATCH_LOCK:
        BATCH_QUEUED.discard(key)
    if key in JOBS:
        async def busy():
            yield ("data: " + json.dumps({"event": "error",
                   "message": "This sub-module is already generating — Stop it first, "
                              "or wait for it to finish."}) + "\n\n")
        return StreamingResponse(busy(), media_type="text/event-stream")

    job = gen.Job()
    JOBS[key] = job
    _write_job(req, "running")   # durable resume context (survives crash/close)

    def work():
        # Same pipeline the batch worker runs; stream its events to the client.
        _generate_job(req, job, emit)
        loop.call_soon_threadsafe(queue.put_nowait, None)

    async def stream():
        loop.run_in_executor(None, work)
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                yield f"data: {json.dumps(item)}\n\n"
        finally:
            # Client disconnected (tab closed / navigated away) or stream ended →
            # cancel so the worker never keeps running orphaned (and burning quota).
            job.cancel()

    return StreamingResponse(stream(), media_type="text/event-stream")


# ── Batch: one click → generate a whole course in the background ────────────
class SubItem(BaseModel):
    subnum: str
    title: str
    topics: list[str] = []
    engine: str | None = None   # per-sub-module template override (else course default)


class CourseGenReq(BaseModel):
    subs: list[SubItem]
    course_id: str | None = None
    fellowship: str | None = None
    model: str | None = None
    engine: str | None = None     # template/format engine id for the whole course
    render: bool = True
    img_agent: bool = True
    img_ai: bool = False
    skip_completed: bool = True   # don't re-generate decks already finished


@app.post("/api/generate-course")
def generate_course(req: CourseGenReq):
    """Queue every listed sub-module for BACKGROUND generation. Returns at once.
    The server owns the queue, so it keeps running even if the browser closes —
    the whole course generates unattended while the server is up. Poll /api/jobs
    and /api/decks/{course_id} to watch progress."""
    if not _cli_ok():
        raise HTTPException(503, "Claude CLI not found.")
    queued, skipped, done = [], [], []
    for s in req.subs:
        if req.skip_completed and _deckidx_path(req.course_id, s.subnum).exists():
            done.append(s.subnum)
            continue
        gr = GenReq(
            subnum=s.subnum, title=s.title, topics=s.topics,
            course_id=req.course_id, fellowship=req.fellowship, model=req.model,
            engine=s.engine or req.engine,   # per-sub template, else course default
            render=req.render, img_agent=req.img_agent, img_ai=req.img_ai,
            # continue a partially-generated deck instead of restarting it (scoped
            # to THIS course, so it never resumes another course's stale deck)
            resume=(_partial_path(_key(req.course_id, s.subnum)).exists()
                    or _deck_path(_key(req.course_id, s.subnum)).exists()),
        )
        (queued if _enqueue_batch(gr) else skipped).append(s.subnum)
    return {"queued": queued, "skipped": skipped, "already_done": done,
            "count": len(queued)}


@app.post("/api/generate-course/clear-queue")
def generate_course_clear_queue():
    """Remove every sub-module WAITING in the batch queue, but leave the deck that
    is currently generating running. Each drained deck keeps its partial progress,
    so it can still be resumed (or re-queued) individually later. This is the
    'clear the backlog' action, distinct from 'Stop batch' which also halts the
    running deck."""
    drained = []
    while True:
        try:
            r = BATCH_Q.get_nowait()
        except _queue.Empty:
            break
        with _BATCH_LOCK:
            BATCH_QUEUED.discard(_key(r.course_id, r.subnum))
        _write_job(r, "stopped", message="Removed from queue — resume when ready.")
        drained.append(r.subnum)
        BATCH_Q.task_done()
    # also cancel decks waiting out a pause-retry backoff (they'd re-enter the queue)
    retried = []
    for k in list(BATCH_RETRY_TIMERS.keys()):
        if _cancel_batch_retry(k):
            _stamp_job(k, status="stopped", message="Removed from queue — resume when ready.")
            retried.append(k)
    return {"ok": True, "drained": drained, "cancelled_retries": retried,
            "count": len(drained) + len(retried)}


@app.post("/api/generate-course/stop")
def generate_course_stop():
    """Cancel the whole batch: drain the queue and stop the running deck. Partial
    progress is kept, so each can still be resumed individually."""
    drained = []
    while True:
        try:
            r = BATCH_Q.get_nowait()
        except _queue.Empty:
            break
        with _BATCH_LOCK:
            BATCH_QUEUED.discard(_key(r.course_id, r.subnum))
        _write_job(r, "stopped")
        drained.append(r.subnum)
        BATCH_Q.task_done()
    # cancel any decks waiting out a pause-retry backoff (not in queue or JOBS)
    retried = []
    for k in list(BATCH_RETRY_TIMERS.keys()):
        if _cancel_batch_retry(k):
            _stamp_job(k, status="stopped", message="Stopped — resume when ready.")
            retried.append(k)
    running = []
    for k, job in list(JOBS.items()):
        job.cancel()
        running.append(k)
    return {"ok": True, "drained": drained, "stopped_running": running,
            "cancelled_retries": retried}


def _migrate_legacy_job_files():
    """One-time upgrade: legacy job files were named by sub-module number alone
    (e.g. '5_1.json'). Rename each to the course-scoped '<course>__5_1.json' so
    two courses can't share one file and /api/jobs never lists a stale duplicate.
    Runs once at startup; already-scoped names are left untouched."""
    for f in list(JOBS_DIR.glob("*.json")):
        try:
            d = json.loads(f.read_text())
            sn = d.get("subnum")
        except Exception:
            continue
        if not sn:
            continue
        key = _key(d.get("course_id"), sn)
        if f.name != f"{key}.json":
            try:
                _job_path(key).write_text(f.read_text())
                f.unlink()
            except Exception:
                pass


@app.on_event("startup")
def _resume_batch_on_startup():
    """After a restart, re-queue anything that was mid-batch (status queued,
    running, or paused — a pending auto-resume whose timer was lost to the bounce)
    so an overnight run survives a server bounce with no lost work."""
    _migrate_legacy_job_files()
    for f in sorted(JOBS_DIR.glob("*.json")):
        try:
            d = json.loads(f.read_text())
        except Exception:
            continue
        if d.get("status") not in ("queued", "running", "paused"):
            continue
        sn = d.get("subnum")
        if not sn:
            continue
        key = _key(d.get("course_id"), sn)
        if key in JOBS:
            continue
        gr = GenReq(
            subnum=sn, title=d.get("title", ""), topics=d.get("topics") or [],
            course_id=d.get("course_id"), fellowship=d.get("fellowship"),
            model=d.get("model"), engine=d.get("engine"), render=d.get("render", True),
            img_agent=d.get("img_agent", True), img_ai=d.get("img_ai", False),
            resume=_partial_path(key).exists() or _deck_path(key).exists(),
        )
        _enqueue_batch(gr)


# ── Validate / render existing deck JSON ───────────────────────────────────
class DeckReq(BaseModel):
    deck: dict
    engine: str | None = None   # template/format engine id (else deck["engine"]/default)


@app.get("/api/engines")
def engines():
    """List the selectable template/format engines for the frontend dropdown."""
    return {"engines": list_engines(), "default": rnd.default_engine_id()}


@app.post("/api/validate")
def validate_deck(req: DeckReq):
    return validate(req.deck)


@app.post("/api/render")
def render_only(req: DeckReq):
    try:
        pptx, pdf, pages = rnd.render_deck(req.deck, str(DECKS_DIR), engine=req.engine)
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(500, f"Render failed: {e}")
    return {"ok": True, "pdf": os.path.basename(pdf), "pptx": os.path.basename(pptx),
            "pages": pages, "download_pdf": f"/api/download/{os.path.basename(pdf)}"}


@app.get("/api/download/{name}")
def download(name: str):
    if "/" in name or ".." in name:
        raise HTTPException(400, "bad name")
    path = DECKS_DIR / name
    if not path.exists():
        raise HTTPException(404, "not found")
    return FileResponse(str(path), filename=name)


# Serve the single-page UI at / (mounted last so /api/* wins).
app.mount("/", StaticFiles(directory=str(Path(__file__).resolve().parent / "static"), html=True), name="ui")
