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
import render as rnd            # deck JSON → gold PPTX/PDF
import images as imgbank        # verified-asset cache (image_spec → file)
import metrics                  # usage + quality event log (dashboard)
from schema import validate     # deterministic gates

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
@app.post("/api/parse")
async def parse(file: UploadFile = File(...), force: bool = False):
    if not _cli_ok():
        raise HTTPException(503, "Claude CLI not found — log in once with the v0.1 CLI.")
    raw = await file.read()
    try:
        reader = PdfReader(io.BytesIO(raw))
        text = "\n".join(p.extract_text() or "" for p in reader.pages)
    except Exception as e:
        raise HTTPException(400, f"Could not read PDF: {e}")
    if len(text.strip()) < 40:
        raise HTTPException(422, "No extractable text (scanned image?).")

    # course_id is a hash of the PDF text → the SAME curriculum maps to the same
    # record. If we've parsed it before, return the cached outline — no LLM call,
    # zero tokens (unless ?force=true asks for a fresh re-parse).
    course_id = hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]
    if not force and _history_path(course_id).exists():
        try:
            rec = json.loads(_history_path(course_id).read_text())
            rec["cached"] = True
            metrics.set_context(course_id=course_id, course=rec.get("course_title"))
            metrics.record("parse_cached")   # 0-token reuse (cache-savings stat)
            return rec
        except Exception:
            pass

    prompt = (
        "Extract the curriculum structure. Return ONLY JSON: {\"course_title\":str,"
        "\"modules\":[{\"no\":int,\"title\":str,\"subs\":[{\"title\":str,"
        "\"topics\":[str]}]}]}. Number modules from 1; 3-6 topics per sub-module; "
        "do not invent modules.\n\n=== CURRICULUM ===\n" + text[:200000]
    )
    try:
        metrics.set_context(course_id=course_id)
        result = gen._extract_json(gen._run(prompt, timeout=300, stage="parse"))
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(502, f"Parse failed: {e}")
    for m in result.get("modules", []):
        for s in m.get("subs", []):
            s["status"] = "ready"
    result["course_id"] = course_id
    result["cached"] = False
    # Persist: (a) full curriculum text for grounding, (b) the parsed OUTLINE in
    # history so this curriculum is never parsed again — reopen and continue.
    try:
        (CURRIC_DIR / f"{course_id}.txt").write_text(text, encoding="utf-8")
        (CURRIC_DIR / f"{course_id}.title").write_text(
            result.get("course_title", ""), encoding="utf-8")
        record = {**result, "filename": file.filename,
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


def _deck_path(subnum: str) -> Path:
    return GEN_DIR / f"deck_{subnum.replace('.', '_')}.json"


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


def _partial_path(subnum: str) -> Path:
    return GEN_DIR / f"deck_{subnum.replace('.', '_')}_partial.json"


# ── Resumable-job index ────────────────────────────────────────────────────
# A small sidecar per sub-module holding the context needed to RESUME it after
# any interruption (token limit, network drop, power-off, app/server close). It
# survives on disk, so on reopen the UI can list resumable decks and continue
# them with no re-parse — this is what makes a crashed run pick up where it left.
JOBS_DIR = GEN_DIR / "jobs"
JOBS_DIR.mkdir(exist_ok=True)


def _job_path(subnum: str) -> Path:
    return JOBS_DIR / f"{subnum.replace('.', '_')}.json"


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
               "quality": q.get("quality"), "slides": q.get("slides"),
               "completed_at": datetime.now().strftime("%Y-%m-%d %H:%M")}
        _deckidx_path(req.course_id, req.subnum).write_text(json.dumps(rec, ensure_ascii=False))
    except Exception:
        pass


def _write_job(req: "GenReq", status: str):
    try:
        _job_path(req.subnum).write_text(json.dumps({
            "subnum": req.subnum, "title": req.title, "topics": req.topics,
            "course_id": req.course_id, "fellowship": req.fellowship,
            "model": req.model, "render": req.render, "status": status,
        }, ensure_ascii=False))
    except Exception:
        pass


def _clear_job(subnum: str):
    for p in (_job_path(subnum), _partial_path(subnum)):
        try:
            p.unlink()
        except Exception:
            pass


class StopReq(BaseModel):
    subnum: str


@app.post("/api/stop")
def stop(req: StopReq):
    """Cancel an in-flight generation; the partial progress is kept for Resume."""
    job = JOBS.get(req.subnum)
    if job:
        job.cancel()
        return {"ok": True, "stopping": True}
    return {"ok": True, "stopping": False, "note": "no active job"}


@app.get("/api/status/{subnum}")
def status(subnum: str):
    """Report whether a sub-module is running and/or resumable (has saved work)."""
    return {"running": subnum in JOBS,
            "resumable": _partial_path(subnum).exists() or _deck_path(subnum).exists()}


@app.get("/api/jobs")
def jobs():
    """List sub-modules with saved progress to resume (after a crash/close/limit)."""
    out = []
    for f in sorted(JOBS_DIR.glob("*.json")):
        try:
            d = json.loads(f.read_text())
        except Exception:
            continue
        done = total = 0
        p = _partial_path(d.get("subnum", ""))
        if p.exists():
            try:
                snap = json.loads(p.read_text())
                total = len(snap.get("_stubs") or [])
                done = sum(1 for s in (snap.get("sections") or []) if s)
            except Exception:
                pass
        d["sections_done"], d["sections_total"] = done, total
        d["running"] = d.get("subnum") in JOBS
        out.append(d)
    return {"jobs": out}


class DiscardReq(BaseModel):
    subnum: str


@app.post("/api/discard")
def discard(req: DiscardReq):
    """Drop a resumable job's saved progress (the user chose not to continue it)."""
    _clear_job(req.subnum)
    return {"ok": True}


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
    job = JOBS.get(req.subnum)    # cancel if it's mid-run
    if job:
        job.cancel()
    for p in (idx, _deck_path(req.subnum), _partial_path(req.subnum), _job_path(req.subnum)):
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
    # contention timeouts). A second start is refused with a clear message.
    if req.subnum in JOBS:
        async def busy():
            yield ("data: " + json.dumps({"event": "error",
                   "message": "This sub-module is already generating — Stop it first, "
                              "or wait for it to finish."}) + "\n\n")
        return StreamingResponse(busy(), media_type="text/event-stream")

    job = gen.Job()
    JOBS[req.subnum] = job
    partial = _partial_path(req.subnum)
    deckfile = _deck_path(req.subnum)
    _write_job(req, "running")   # durable resume context (survives crash/close)

    def work():
        slot = False
        t0 = time.time()
        # attribute every CLI call in this run to the right course + sub-module
        metrics.set_context(course_id=req.course_id,
                            course=_load_course_title(req.course_id), subnum=req.subnum)
        try:
            # Serialize across the whole server: wait (cancellably) for a slot so
            # CLI calls never overlap and throttle each other.
            if not GEN_SLOTS.acquire(blocking=False):
                emit("progress", message="Queued — another deck is generating; will start automatically…")
                while not GEN_SLOTS.acquire(timeout=2):
                    if job.cancelled():
                        raise gen.Cancelled()
            slot = True
            curriculum = req.curriculum_text or _load_curriculum(req.course_id)
            # Resume after content was already finished → skip straight to images/render.
            if req.resume and not partial.exists() and deckfile.exists():
                emit("progress", message="Resuming — content complete, finishing images & render…")
                deck = json.loads(deckfile.read_text())
            else:
                deck = gen.generate_deck(
                    req.subnum, req.title, req.topics, curriculum,
                    model=req.model, progress=lambda m: emit("progress", message=m),
                    job=job, partial_path=str(partial), resume=req.resume)
            # Stamp the course banner so the title/thank-you slides match the course.
            label = _fellowship_label(req.fellowship or _load_course_title(req.course_id))
            if label:
                deck["fellowship"] = label
            deckfile.write_text(json.dumps(deck, indent=2, ensure_ascii=False))
            report = deck.get("_validation", validate(deck))
            emit("validated", ok=report["ok"], errors=report["errors"],
                 warnings=report["warnings"], est_slides=report.get("est_slides"))
            if req.render:
                # Image options (per sub-module): agent = token-free, ai = vision.
                img_mode = ("both" if req.img_agent and req.img_ai
                            else "ai" if req.img_ai
                            else "agent" if req.img_agent else None)
                if img_mode:
                    label = {"agent": "free agent", "ai": "AI vision",
                             "both": "agent + AI"}[img_mode]
                    emit("progress", message=f"Sourcing slide images ({label})…")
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
                # persist images/credits into the saved deck JSON
                deckfile.write_text(json.dumps(deck, indent=2, ensure_ascii=False))
                emit("progress", message=f"Rendering gold-format PDF… ({hits} real images)")
                pptx, pdf, pages = rnd.render_deck(deck, str(DECKS_DIR))
                _record_deck(req, deck, os.path.basename(pdf), os.path.basename(pptx),
                             pages, hits)   # persist completion (course+subnum)
                emit("done", pdf=os.path.basename(pdf), pptx=os.path.basename(pptx),
                     pages=pages, subnum=req.subnum, validation=report, images=hits)
            else:
                emit("done", subnum=req.subnum, validation=report, pdf=None)
            # deck-completion summary for the dashboard (quality + images + time)
            try:
                metrics.record("deck", ms=int((time.time() - t0) * 1000),
                               ok=report.get("ok"), warnings=len(report.get("warnings", [])),
                               repairs=(report.get("repair_attempts") or 0),
                               **_deck_quality(deck))
            except Exception:
                pass
            _clear_job(req.subnum)   # finished → no longer resumable
        except gen.Paused as p:
            # transient + resumable (usage limit / network) — keep the partial
            _write_job(req, "paused")
            emit("paused", subnum=req.subnum, reason=str(p.reason),
                 resumable=partial.exists() or deckfile.exists())
        except gen.Cancelled:
            _write_job(req, "stopped")
            emit("stopped", subnum=req.subnum,
                 resumable=partial.exists() or deckfile.exists())
        except Exception as e:
            traceback.print_exc()
            _write_job(req, "error")
            emit("error", message=str(e),
                 resumable=partial.exists() or deckfile.exists())
        finally:
            if slot:
                GEN_SLOTS.release()
            JOBS.pop(req.subnum, None)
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


# ── Validate / render existing deck JSON ───────────────────────────────────
class DeckReq(BaseModel):
    deck: dict


@app.post("/api/validate")
def validate_deck(req: DeckReq):
    return validate(req.deck)


@app.post("/api/render")
def render_only(req: DeckReq):
    try:
        pptx, pdf, pages = rnd.render_deck(req.deck, str(DECKS_DIR))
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
