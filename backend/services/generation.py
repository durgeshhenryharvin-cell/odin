"""Odin v2 — deck generation + background batch subsystem.

This is the cohesive runtime core: the generate→validate→images→render pipeline,
the in-memory job registry, the connection-independent batch queue with a single
draining worker, and the pause/auto-resume machinery. Kept in ONE module because
the state (JOBS, the batch queue, retry timers, the concurrency semaphore) is
tightly coupled; splitting it across files would only add races. Routers call the
public functions at the bottom.
"""
import asyncio
import json
import os
import queue as _queue
import threading as _threading
import time
import traceback

import enginepath  # noqa: F401  (must precede engine imports; sets sys.path)
import generate as gen          # Claude → deck JSON (parallel)
import render as rnd            # deck JSON → formatted PPTX/PDF
import images as imgbank        # verified-asset cache (image_spec → file)
import metrics                  # usage + quality event log (dashboard)
from schema import validate     # deterministic gates

import paths
import db as mongodb
import repositories
from config import settings
from logs import get_logger
from models import GenReq, CourseGenReq

log = get_logger(__name__)

from fastapi.responses import StreamingResponse


# ── runtime state ───────────────────────────────────────────────────────────
# Live jobs keyed by the course-scoped key, so /api/stop can cancel one mid-run.
JOBS: dict[str, "gen.Job"] = {}

# The Claude subscription throttles CONCURRENT CLI calls — running two decks at
# once makes every section stall and time out. So generation is serialized: at
# most settings.max_concurrent_decks run at a time (default 1); the rest queue
# and stream a "Queued…" status until a slot frees.
GEN_SLOTS = _threading.Semaphore(settings.max_concurrent_decks)


def cli_ok() -> bool:
    return gen._CLI.exists()


# ── Model provider ("where generation runs") ────────────────────────────────
# "claude" → the Claude CLI (the default backend).
# "local"  → the local Odin model on Ollama (Qwen today; your fine-tune later).
# Availability is decided by the engine `providers` registry (Ollama reachable +
# model pulled), so the switch reflects reality and never silently cross-falls.
import providers  # engine registry (enginepath already on sys.path)


def provider_status() -> list[dict]:
    """Health of every backend, for the UI's provider switch."""
    try:
        return providers.list_status()
    except Exception:
        return []


def _require_provider(provider: str | None):
    """Raise a clean HTTP error if the chosen provider can't generate right now.
    Never falls back across providers — the user's choice is honored or refused."""
    from fastapi import HTTPException
    p = (provider or "claude").strip().lower()
    if p == "claude":
        if not cli_ok():
            raise HTTPException(503, "Claude CLI not found.")
        return
    if p == "local":
        if not providers.available("local"):
            loc = providers.get("local")
            raise HTTPException(503,
                "Local Odin model isn't reachable. Start Ollama and pull the model "
                f"(`ollama pull {getattr(loc, 'model', 'qwen2.5-coder:14b')}`), or switch "
                "the provider back to Claude.")
        return
    raise HTTPException(400, f"Unknown model provider: {provider!r}")


# ── deck/job persistence (owned here — it's the deck lifecycle) ──────────────
def _record_deck(req: GenReq, deck: dict, pdf: str, pptx: str, pages: int, images: int):
    """Persist a completed deck so the UI can show ✓ + downloads on reload/reopen."""
    try:
        q = paths.deck_quality(deck)
        prov = (req.provider or "claude").strip().lower()
        prov_model = (getattr(providers.get("local"), "model", None) if prov == "local"
                      else (req.model or None))          # concrete model that produced it
        rec = {"course_id": req.course_id, "subnum": req.subnum, "title": req.title,
               "pdf": pdf, "pptx": pptx, "pages": pages, "images": images,
               "engine": req.engine, "quality": q.get("quality"), "slides": q.get("slides"),
               "owner": req.owner,
               "level": deck.get("level"), "level_label": deck.get("level_label"),
               "provider": prov, "provider_model": prov_model,   # which AI made this deck
               # CRM counterpart, if this course is linked — None otherwise. Stamped
               # here so a finished deck always knows which CRM sub-module it belongs
               # to, without re-deriving it from a positional sub-number later.
               "crm_submodule_id": repositories.crm_submodule_id(req.course_id, req.subnum),
               "completed_at": time.strftime("%Y-%m-%d %H:%M")}
        paths.deckidx_path(req.course_id, req.subnum).write_text(
            json.dumps(rec, ensure_ascii=False))
        mongodb.save_deck(req.course_id, req.subnum, deck, rec)   # mirror deck CONTENT
    except Exception:
        log.exception("record_deck failed")


def _write_job(req: GenReq, status: str, message: str | None = None):
    try:
        rec = {
            "subnum": req.subnum, "title": req.title, "topics": req.topics,
            "course_id": req.course_id, "fellowship": req.fellowship,
            "provider": req.provider, "model": req.model,
            "engine": req.engine, "render": req.render,
            "status": status, "owner": req.owner,
            "img_agent": req.img_agent, "img_ai": req.img_ai,
        }
        if message is not None:
            rec["message"] = message
        paths.job_path(paths.key(req.course_id, req.subnum)).write_text(
            json.dumps(rec, ensure_ascii=False))
        mongodb.save_job(paths.key(req.course_id, req.subnum), rec)
    except Exception:
        log.exception("write_job failed")


def _stamp_job(key: str, **updates):
    """Best-effort: merge fields into an existing job file so /api/jobs shows what
    a background batch job is doing. `key` is the course-scoped id."""
    p = paths.job_path(key)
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
    for p in (paths.job_path(key), paths.partial_path(key)):
        try:
            p.unlink()
        except Exception:
            pass


# ── Core generate→validate→images→render pipeline (connection-independent) ──
def _generate_job(req: GenReq, job: "gen.Job", emit) -> str:
    """Run the pipeline and return the terminal outcome
    ("done" | "paused" | "stopped" | "error")."""
    slot = False
    outcome = "error"
    t0 = time.time()
    key = paths.key(req.course_id, req.subnum)
    partial = paths.partial_path(key)
    deckfile = paths.deck_path(key)
    metrics.set_context(course_id=req.course_id,
                        course=paths.load_course_title(req.course_id), subnum=req.subnum)
    try:
        if not GEN_SLOTS.acquire(blocking=False):
            emit("progress", message="Queued — another deck is generating; will start automatically…")
            while not GEN_SLOTS.acquire(timeout=2):
                if job.cancelled():
                    raise gen.Cancelled()
        slot = True
        curriculum = req.curriculum_text or paths.load_curriculum(req.course_id)
        if req.resume and not partial.exists() and deckfile.exists():
            emit("progress", message="Resuming — content complete, finishing images & render…")
            deck = json.loads(deckfile.read_text())
        else:
            deck = gen.generate_deck(
                req.subnum, req.title, req.topics, curriculum,
                model=req.model, progress=lambda m: emit("progress", message=m),
                job=job, partial_path=str(partial), resume=req.resume,
                provider=req.provider, level=paths.load_level(req.course_id),
                engine=req.engine)
        label = paths.fellowship_label(req.fellowship or paths.load_course_title(req.course_id))
        if label:
            deck["fellowship"] = label
        if req.engine:
            deck["engine"] = req.engine   # record the chosen format on the deck
        # The output FILENAME must track the curriculum outline (this exact
        # sub-module number + name), not the model's reworded deck title.
        deck["submodule_num"] = req.subnum
        deck["submodule_title"] = req.title
        deckfile.write_text(json.dumps(deck, indent=2, ensure_ascii=False))
        report = deck.get("_validation", validate(deck))
        # .get for warnings/est_slides: language-lesson reports (and older stored
        # reports) may omit them, and the medical validate() always includes them.
        emit("validated", ok=report.get("ok"), errors=report.get("errors", []),
             warnings=report.get("warnings", []), est_slides=report.get("est_slides"))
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
            pptx, pdf, pages = rnd.render_deck(deck, str(paths.DECKS_DIR), engine=req.engine)
            _record_deck(req, deck, os.path.basename(pdf), os.path.basename(pptx), pages, hits)
            emit("done", pdf=os.path.basename(pdf), pptx=os.path.basename(pptx),
                 pages=pages, subnum=req.subnum, validation=report, images=hits)
        else:
            emit("done", subnum=req.subnum, validation=report, pdf=None)
        try:
            metrics.record("deck", ms=int((time.time() - t0) * 1000),
                           ok=report.get("ok"), warnings=len(report.get("warnings", [])),
                           repairs=(report.get("repair_attempts") or 0),
                           level=deck.get("level"),
                           **paths.deck_quality(deck))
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
BATCH_Q: "_queue.Queue[GenReq]" = _queue.Queue()
BATCH_QUEUED: set = set()          # subnums waiting in the batch queue (not yet running)
BATCH_CANCELLED: set = set()       # queued subnums the user removed before they ran
_BATCH_LOCK = _threading.Lock()
_BATCH_WORKER_UP = False

BATCH_RETRY_TIMERS: dict = {}      # key -> _threading.Timer for a pending resume
BATCH_RETRY_COUNT: dict = {}       # key -> consecutive pauses (escalating backoff)
_PAUSE_BACKOFF = [60, 120, 300, 600, 900, 1800]   # seconds; last value is the cap


def _with_resume(req: GenReq) -> GenReq:
    """A copy of req with resume=True (the partial is on disk after a pause)."""
    return req.model_copy(update={"resume": True})


def _schedule_batch_retry(req: GenReq):
    """Re-queue a paused sub-module after an escalating backoff so the batch drains
    itself through transient usage-limit / network pauses with no user action."""
    key = paths.key(req.course_id, req.subnum)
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
    """Cancel a pending pause auto-resume for one deck (user stopped it)."""
    with _BATCH_LOCK:
        t = BATCH_RETRY_TIMERS.pop(key, None)
        BATCH_RETRY_COUNT.pop(key, None)
    if t:
        t.cancel()
        return True
    return False


def _batch_emit(key: str):
    """A progress sink for batch jobs: persist the latest line to the job file."""
    def emit(event, **fields):
        if "message" in fields:
            _set_job_message(key, fields["message"])
    return emit


def _batch_worker():
    while True:
        req = BATCH_Q.get()
        key = paths.key(req.course_id, req.subnum)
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
            if paths.deckidx_path(req.course_id, req.subnum).exists():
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


def _enqueue_batch(req: GenReq) -> bool:
    """Queue one sub-module for background generation. Returns False if it's
    already running or already queued (deduped)."""
    key = paths.key(req.course_id, req.subnum)
    with _BATCH_LOCK:
        if key in JOBS or key in BATCH_QUEUED:
            return False
        BATCH_CANCELLED.discard(key)   # a fresh enqueue clears a stale cancel
        BATCH_QUEUED.add(key)
    _write_job(req, "queued", message="Queued for batch generation…")
    BATCH_Q.put(req)
    _ensure_batch_worker()
    return True


# ── public API used by routers ──────────────────────────────────────────────
async def generate_stream(req: GenReq) -> StreamingResponse:
    """Generate → validate → (optionally) render, streaming progress as SSE."""
    _require_provider(req.provider)
    q: asyncio.Queue = asyncio.Queue()
    loop = asyncio.get_event_loop()

    def emit(event: str, **fields):
        loop.call_soon_threadsafe(q.put_nowait, {"event": event, **fields})

    # Dedupe: never run the same sub-module twice at once. If it's waiting in the
    # background batch queue, pull it out so this live run takes over.
    key = paths.key(req.course_id, req.subnum)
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
        _generate_job(req, job, emit)
        loop.call_soon_threadsafe(q.put_nowait, None)

    async def stream():
        # Deliberately does NOT cancel the job when the stream ends. Generation is
        # server-side and durable; the browser is only a VIEWER. So a refresh, a
        # closed tab or a dropped Wi-Fi lets the run continue and the deck lands
        # exactly as it would have — reconnect via /api/jobs to see it finish.
        #
        # This used to `job.cancel()` in a finally, to avoid orphaning a CLI call
        # that burns quota unwatched. But a disconnect is indistinguishable from a
        # Stop click there, so an F5 threw away minutes of work and reported it as
        # the user's own decision. The run isn't wasted — it completes and saves a
        # deck, exactly like the batch queue already does, and SECTION_TIMEOUT
        # bounds every call. Stopping stays explicit: /api/stop cancels through the
        # JOBS registry, which still holds this job.
        loop.run_in_executor(None, work)
        while True:
            item = await q.get()
            if item is None:
                break
            yield f"data: {json.dumps(item)}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream")


def queue_course(req: CourseGenReq, owner: str | None = None) -> dict:
    """Queue every listed sub-module for BACKGROUND generation. Returns at once."""
    _require_provider(req.provider)
    queued, skipped, done = [], [], []
    for s in req.subs:
        if req.skip_completed and paths.deckidx_path(req.course_id, s.subnum).exists():
            done.append(s.subnum)
            continue
        gr = GenReq(
            subnum=s.subnum, title=s.title, topics=s.topics,
            course_id=req.course_id, fellowship=req.fellowship,
            provider=req.provider, model=req.model,
            engine=s.engine or req.engine, owner=owner,
            render=req.render, img_agent=req.img_agent, img_ai=req.img_ai,
            resume=(paths.partial_path(paths.key(req.course_id, s.subnum)).exists()
                    or paths.deck_path(paths.key(req.course_id, s.subnum)).exists()),
        )
        (queued if _enqueue_batch(gr) else skipped).append(s.subnum)
    return {"queued": queued, "skipped": skipped, "already_done": done, "count": len(queued)}


def stop_one(subnum: str, course_id: str | None) -> dict:
    """Cancel an in-flight generation; partial progress is kept for Resume."""
    key = paths.key(course_id, subnum)
    with _BATCH_LOCK:
        was_queued = key in BATCH_QUEUED
        if was_queued:
            BATCH_CANCELLED.add(key)   # worker will skip it when reached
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


def status(subnum: str, course_id: str | None) -> dict:
    key = paths.key(course_id, subnum)
    return {"running": key in JOBS,
            "resumable": paths.partial_path(key).exists() or paths.deck_path(key).exists()}


def list_jobs() -> list[dict]:
    out = []
    for f in sorted(paths.JOBS_DIR.glob("*.json")):
        try:
            d = json.loads(f.read_text())
        except Exception:
            continue
        key = paths.key(d.get("course_id"), d.get("subnum", ""))
        done = total = 0
        p = paths.partial_path(key)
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
    return out


def discard(subnum: str, course_id: str | None):
    _clear_job(paths.key(course_id, subnum))


def clear_all_jobs() -> dict:
    """Remove ALL saved resumable jobs (the 'Discard all' button)."""
    cleared = []
    while True:
        try:
            r = BATCH_Q.get_nowait()
        except _queue.Empty:
            break
        with _BATCH_LOCK:
            BATCH_QUEUED.discard(paths.key(r.course_id, r.subnum))
        BATCH_Q.task_done()
    for f in list(paths.JOBS_DIR.glob("*.json")):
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
        key = paths.key(cid, sn)
        job = JOBS.get(key)
        if job:
            job.cancel()
        _cancel_batch_retry(key)
        with _BATCH_LOCK:
            BATCH_QUEUED.discard(key)
            BATCH_CANCELLED.add(key)
        _clear_job(key)
        cleared.append(sn)
    return {"ok": True, "cleared": cleared, "count": len(cleared)}


def clear_queue() -> dict:
    """Remove every sub-module WAITING in the batch queue; leave the running one."""
    drained = []
    while True:
        try:
            r = BATCH_Q.get_nowait()
        except _queue.Empty:
            break
        with _BATCH_LOCK:
            BATCH_QUEUED.discard(paths.key(r.course_id, r.subnum))
        _write_job(r, "stopped", message="Removed from queue — resume when ready.")
        drained.append(r.subnum)
        BATCH_Q.task_done()
    retried = []
    for k in list(BATCH_RETRY_TIMERS.keys()):
        if _cancel_batch_retry(k):
            _stamp_job(k, status="stopped", message="Removed from queue — resume when ready.")
            retried.append(k)
    return {"ok": True, "drained": drained, "cancelled_retries": retried,
            "count": len(drained) + len(retried)}


def stop_batch() -> dict:
    """Cancel the whole batch: drain the queue and stop the running deck."""
    drained = []
    while True:
        try:
            r = BATCH_Q.get_nowait()
        except _queue.Empty:
            break
        with _BATCH_LOCK:
            BATCH_QUEUED.discard(paths.key(r.course_id, r.subnum))
        _write_job(r, "stopped")
        drained.append(r.subnum)
        BATCH_Q.task_done()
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


def delete_deck(subnum: str, course_id: str | None) -> dict:
    """Delete a generated sub-module: rendered files, record, deck JSON, state."""
    idx = paths.deckidx_path(course_id, subnum)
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
                    (paths.DECKS_DIR / fn).unlink()
                except Exception:
                    pass
    key = paths.key(course_id, subnum)
    job = JOBS.get(key)           # cancel if it's mid-run
    if job:
        job.cancel()
    for p in (idx, paths.deck_path(key), paths.partial_path(key), paths.job_path(key)):
        try:
            p.unlink()
        except Exception:
            pass
    return {"ok": True}


# ── startup recovery ────────────────────────────────────────────────────────
def _migrate_legacy_job_files():
    """One-time upgrade: legacy job files were named by sub-module number alone
    (e.g. '5_1.json'). Rename each to the course-scoped '<course>__5_1.json'."""
    for f in list(paths.JOBS_DIR.glob("*.json")):
        try:
            d = json.loads(f.read_text())
            sn = d.get("subnum")
        except Exception:
            continue
        if not sn:
            continue
        key = paths.key(d.get("course_id"), sn)
        if f.name != f"{key}.json":
            try:
                paths.job_path(key).write_text(f.read_text())
                f.unlink()
            except Exception:
                pass


def resume_on_startup():
    """After a restart, re-queue anything that was mid-batch so an overnight run
    survives a server bounce with no lost work."""
    _migrate_legacy_job_files()
    for f in sorted(paths.JOBS_DIR.glob("*.json")):
        try:
            d = json.loads(f.read_text())
        except Exception:
            continue
        if d.get("status") not in ("queued", "running", "paused"):
            continue
        sn = d.get("subnum")
        if not sn:
            continue
        key = paths.key(d.get("course_id"), sn)
        if key in JOBS:
            continue
        gr = GenReq(
            subnum=sn, title=d.get("title", ""), topics=d.get("topics") or [],
            course_id=d.get("course_id"), fellowship=d.get("fellowship"),
            provider=d.get("provider", "claude"),
            model=d.get("model"), engine=d.get("engine"), render=d.get("render", True),
            img_agent=d.get("img_agent", True), img_ai=d.get("img_ai", False),
            owner=d.get("owner"),
            resume=paths.partial_path(key).exists() or paths.deck_path(key).exists(),
        )
        _enqueue_batch(gr)
