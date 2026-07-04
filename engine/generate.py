"""Odin v2 — content generator (parallel, module-3 reference).

Claude (local CLI = your subscription) writes the deck as STRUCTURED CONTENT JSON
that the fixed template renders. The model never authors Python or touches
layout, so the gold FORMAT is guaranteed by sif_engine regardless of model tier —
which is why Sonnet is the default.

SPEED: a whole ~60-slide deck in one call is too big and times out. So we fan
out — one small "shell" call for the deck frame + section headers, then the 5
sections are generated CONCURRENTLY (one focused call each). Wall-clock ≈ the
slowest single section, not the sum.

QUALITY: a bounded validate→repair pass (no open-ended agent loop) on the
assembled deck. Everything is modelled on the gold **Module 3** decks.
"""
import json
import os
import re
import signal
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from schema import validate
import metrics


class Cancelled(Exception):
    """Raised when a job is stopped by the user."""


class Paused(Exception):
    """Raised when a run is interrupted by something transient and RESUMABLE —
    a usage/rate limit or a network drop — rather than a real failure. The caller
    keeps the saved partial and offers Resume / auto-retry."""
    def __init__(self, reason="interrupted"):
        super().__init__(reason)
        self.reason = reason


# Signatures of a transient, resumable interruption in CLI output.
_LIMIT_RE = re.compile(
    r"usage limit|rate.?limit|too many requests|\b429\b|overloaded|"
    r"quota|exceeded.{0,20}(limit|quota)|resets? at|try again later", re.I)
_NET_RE = re.compile(
    r"network|connection (error|refused|reset|timed out)|temporarily unavailable|"
    r"getaddrinfo|enotfound|econnrefused|eai_again|dns|offline|unable to reach", re.I)


def _classify_interruption(text: str):
    """Return 'limit' / 'network' if the CLI error looks transient+resumable, else None."""
    if _LIMIT_RE.search(text or ""):
        return "usage/rate limit"
    if _NET_RE.search(text or ""):
        return "network connection"
    return None


class Job:
    """Per-sub-module run controller: a cancel flag plus a registry of the live
    CLI child processes, so Stop both halts the pipeline between steps AND kills
    the in-flight `claude` call for an immediate response (not a 7-min wait)."""

    def __init__(self):
        self._cancel = threading.Event()
        self._procs: set = set()
        self._lock = threading.Lock()

    def cancel(self):
        self._cancel.set()
        with self._lock:
            for p in list(self._procs):
                try:
                    if p.poll() is None:
                        # kill the whole process group so the CLI wrapper's node
                        # child dies too (no orphaned API call burning quota)
                        try:
                            os.killpg(os.getpgid(p.pid), signal.SIGTERM)
                        except Exception:
                            p.terminate()
                except Exception:
                    pass

    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def check(self):
        if self._cancel.is_set():
            raise Cancelled()

    def _add(self, p):
        with self._lock:
            self._procs.add(p)

    def _remove(self, p):
        with self._lock:
            self._procs.discard(p)

MODEL = os.environ.get("ODIN_MODEL", "sonnet")  # format is engine-locked → fast model is fine
# The subscription throttles concurrent CLI calls — even 2-at-once makes sections
# stall and fall back to sequential retries (slower + flakier). Pure sequential
# (1) is the reliable sweet spot: ~6-7 min/deck, no stalls. Raise only if your
# plan tolerates real concurrency.
CONCURRENCY = int(os.environ.get("ODIN_CONCURRENCY", "1"))
# Dense fellowship sections routinely need >240s on the subscription CLI; at 240
# they timed out and paid for a full sequential retry (the real wall-clock killer).
# 420 lets a normal section finish on the FIRST attempt, so the retry path is the
# exception, not the rule. Override with ODIN_SECTION_TIMEOUT.
SECTION_TIMEOUT = int(os.environ.get("ODIN_SECTION_TIMEOUT", "600"))
_CLI = Path(os.environ.get(
    "ODIN_CLI",
    str(Path(__file__).resolve().parent.parent.parent / "odin version 0.1" / "node_modules" / ".bin" / "claude"),
))

# Always follow the gold Module 3 (OB/GYN fellowship) pedagogy and density.
_REF = (
    "Model the depth and style on the gold Module 3 fellowship decks: 6 content "
    "slides per section, each with 3-5 tight bullets where AT LEAST ONE bullet "
    "states a concrete number/threshold with units; a real `src` citation "
    "(author/guideline/journal + year) on every slide; one clinical pearl per "
    "slide. Be medically accurate — established ranges, not invented precision."
)

# Stable persona+reference head. Kept BYTE-IDENTICAL and placed first in every
# prompt so it forms a cacheable prefix (cheap on repeat) and never varies the
# pedagogy between calls — the format/quality contract lives here, not per-call.
_PERSONA = "You are a fellowship-level ultrasound educator."
STATIC_PREFIX = _PERSONA + " " + _REF + "\n"

# ── Deterministic curriculum retrieval (0 LLM tokens) ──────────────────────
# Grounding without bloat: instead of shipping the whole curriculum to every
# section (the same slab 6×), each call pulls ONLY the passages relevant to its
# topic. Pure lexical scoring — instant, no deps, no tokens. This is what makes
# the deck follow the uploaded curriculum while keeping the prompt small.
_WORD = re.compile(r"[a-zA-Z][a-zA-Z\-]{2,}")
_STOP = frozenset((
    "the and for with that this from are was were has have had will into over "
    "per its their they them then than also such can may use used using which "
    "who whom whose what when where how why all any one two each other more most "
    "between within during about above below under against based given").split())


def _terms(s: str) -> set:
    return {w.lower() for w in _WORD.findall(s or "")} - _STOP


def _relevant(curriculum: str, query: str, max_chars: int) -> str:
    """Return the passages of `curriculum` most relevant to `query`, capped at
    `max_chars`, in original reading order. Empty curriculum → empty string."""
    if not curriculum:
        return ""
    qt = _terms(query)
    if not qt:
        return curriculum[:max_chars]
    paras = [p.strip() for p in re.split(r"\n\s*\n", curriculum) if p.strip()]
    if len(paras) <= 1:  # no paragraph breaks → fall back to fixed windows
        paras = [curriculum[i:i + 700] for i in range(0, len(curriculum), 700)]
    scored = []
    for i, p in enumerate(paras):
        pt = _terms(p)
        overlap = len(qt & pt)
        if overlap:
            scored.append((overlap / (1 + len(pt) ** 0.5), i, p))  # density-weighted
    if not scored:
        return curriculum[:max_chars]
    scored.sort(key=lambda x: -x[0])
    picked, used = [], 0
    for _, i, p in scored:
        if used + len(p) + 2 > max_chars:
            continue
        picked.append((i, p)); used += len(p) + 2
        if used >= max_chars:
            break
    if not picked:  # first hit alone exceeds the cap → take a trimmed slice of it
        _, i, p = scored[0]; picked = [(i, p[:max_chars])]
    picked.sort(key=lambda x: x[0])  # restore reading order
    return "\n\n".join(p for _, p in picked)


def _ground(curriculum: str, query: str, max_chars: int) -> str:
    snip = _relevant(curriculum, query, max_chars)
    return f"\nGround STRICTLY in this curriculum excerpt:\n{snip}" if snip else ""


def _run(prompt: str, timeout: int, model: str | None = None, job: "Job | None" = None,
         stage: str = "llm") -> str:
    if not _CLI.exists():
        raise RuntimeError(f"Claude Code CLI not found at {_CLI}")
    if job:
        job.check()
    # Popen (not subprocess.run) so a Stop can terminate the in-flight CLI call.
    # start_new_session puts it in its own process group → killpg takes the whole
    # tree (wrapper + node child) down on cancel.
    proc = subprocess.Popen(
        [str(_CLI), "-p", prompt, "--output-format", "json", "--model", model or MODEL],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        start_new_session=True)
    if job:
        job._add(proc)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill(); proc.communicate()
        raise
    finally:
        if job:
            job._remove(proc)
    if job and job.cancelled():        # terminated by Stop
        raise Cancelled()
    if proc.returncode != 0:
        msg = err[:600] or out[:600]
        kind = _classify_interruption(msg)
        if kind:                       # transient → resumable pause, not a failure
            raise Paused(kind)
        raise RuntimeError(f"claude CLI failed: {msg}")
    # returncode 0 — but the CLI can still report a usage limit as is_error JSON
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        return out
    if isinstance(data, dict) and data.get("is_error"):
        res = str(data.get("result", "") or "")
        kind = _classify_interruption(res)
        if kind:
            raise Paused(kind)
        raise RuntimeError(f"claude CLI error: {res[:400] or 'is_error'}")
    if isinstance(data, dict):
        try:
            metrics.record_cli(stage, data)   # real tokens + cost for the dashboard
        except Exception:
            pass
        return data.get("result", out)
    return out


def _extract_json(text: str) -> dict:
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL)
    raw = fence.group(1) if fence else text[text.find("{"): text.rfind("}") + 1]
    return json.loads(raw)


# ── Stage 1: deck shell (frame + 5 section headers) ────────────────────────
def _shell(subnum, title, topics, curriculum, job=None):
    grounding = _ground(curriculum, f"{title} {' '.join(topics)}", 6000)
    shape = {
        "subnum": "str", "title": "str", "subtitle": "str",
        "toc": "[[section_name, short_desc] x5]",
        "objectives": "[5 measurable training objectives]",
        "agenda": "[5 strings]",
        "expectations": {"dont": ["..."], "do": ["..."]},
        "benefits": {"personal": ["4 personal/skill benefits to the learner"],
                     "professional": ["4 professional/clinical-practice benefits"]},
        "open_hook": {"bignum": "str", "headline": "str", "body_lead": "str",
                      "body_bold": "str", "body_tail": "str", "src": "str", "kicker": "THE REALITY"},
        "close": {"body": "vision paragraph", "punch": ["bold", "climax", "phrases"], "src": "str"},
        "thankyou_subtitle": "str",
        "sections": [{"num": 1, "name": "Section 1: ...", "topics": "a · b · c · d"}],
    }
    prompt = (
        STATIC_PREFIX +
        "Produce the FRAME of one Swiss IMR teaching deck as JSON (no section "
        "bodies yet). Exactly 5 sections, each as {num,name,topics}. "
        "Do NOT include a DEFEATS block (the gold has none). Return ONLY JSON of "
        "this shape:\n" + json.dumps(shape) + "\n\n"
        f"subnum=\"{subnum}\"  title=\"{title}\"  "
        f"topics={', '.join(topics) if topics else '(infer from title)'}" + grounding
    )
    return _extract_json(_run(prompt, timeout=SECTION_TIMEOUT, job=job, stage="shell"))


# ── Stage 2: one section body (run a few of these concurrently) ────────────
def _section(subnum, title, stub, curriculum, timeout=SECTION_TIMEOUT, job=None):
    grounding = _ground(curriculum,
                        f"{stub.get('name', '')} {stub.get('topics', '')} {title}", 3500)
    shape = {
        "num": stub.get("num"), "name": stub.get("name"), "topics": stub.get("topics"),
        "objectives": ["3 learning objectives for THIS section"],
        "expectations": ["3 learner expectations"],
        "slides": [{"title": "str", "bullets": ["3-5 bullets, >=1 with a number+unit"],
                    "src": "citation+year",
                    "pearl": {"head": "Clinical Pearl", "body": "str", "src": "str"}}],
        "clinical_example": {"history": "str", "findings": "str", "diagnosis": "str",
                             "outcome": "str", "source": "str"},
        "key_fact": {"fact": "str", "explanation": "str", "source": "str"},
        "analogy": {"topic": "str", "analogy_text": "everyday", "medical_text": "mapping"},
    }
    prompt = (
        STATIC_PREFIX +
        f"You are writing ONE SECTION of a Swiss IMR deck titled \"{title}\" "
        f"(sub-module {subnum}).\n"
        f"Section: {stub.get('name')}  |  topics: {stub.get('topics')}\n"
        "Produce EXACTLY 6 content slides for this section. Return ONLY a JSON "
        "object for this one section of this shape:\n" + json.dumps(shape) + grounding
    )
    sec = _extract_json(_run(prompt, timeout=timeout, job=job, stage="section"))
    sec.setdefault("num", stub.get("num"))
    sec.setdefault("name", stub.get("name"))
    sec.setdefault("topics", stub.get("topics", ""))
    return sec


# ── Targeted repair ────────────────────────────────────────────────────────
# Validation errors are tagged "[section name] …". We fix ONLY the offending
# sections — re-sending one section's JSON, not the whole 60-slide deck — which
# is both far cheaper and more focused (the model isn't distracted by the rest).
def _repair(deck, errors, subnum, title, timeout, model, job=None):
    by_section, deck_level = {}, []
    for e in errors:
        m = re.match(r"\[(.*?)\]", e)
        (by_section.setdefault(m.group(1), []).append(e) if m else deck_level.append(e))

    sections = deck.get("sections", [])
    for nm, errs in by_section.items():
        idx = next((i for i, s in enumerate(sections) if s.get("name") == nm), None)
        if idx is None:
            continue
        try:
            fixed = _extract_json(_run(
                STATIC_PREFIX +
                "Fix ONLY these issues in this ONE section's JSON and return ONLY "
                "the corrected section JSON (same shape, same keys):\n- "
                + "\n- ".join(errs) + "\n\n" + json.dumps(sections[idx]),
                timeout=timeout, model=model, job=job, stage="repair"))
            for k in ("num", "name", "topics"):  # never let the model drop identity
                fixed.setdefault(k, sections[idx].get(k))
            sections[idx] = fixed
        except (Cancelled, Paused):
            raise
        except Exception:
            pass  # leave the section as-is; validate() will still report it

    # Rare deck-level errors (e.g. a missing top-level field) → small whole-deck pass.
    if deck_level:
        try:
            fix = _extract_json(_run(
                STATIC_PREFIX + "Fix these deck-level issues and return ONLY the "
                "corrected full deck JSON:\n- " + "\n- ".join(deck_level) + "\n\n"
                + json.dumps(deck), timeout=timeout, model=model, job=job, stage="repair"))
            fix.setdefault("subnum", subnum); fix.setdefault("title", title)
            return fix
        except (Cancelled, Paused):
            raise
        except Exception:
            pass
    return deck


def _save_partial(path, shell, stubs, sections):
    if not path:
        return
    try:
        snap = dict(shell)
        snap["_stubs"] = stubs
        snap["sections"] = sections                 # may contain nulls (pending)
        snap["_partial"] = True
        Path(path).write_text(json.dumps(snap, ensure_ascii=False))
    except Exception:
        pass


def generate_deck(subnum: str, title: str, topics: list[str] | None = None,
                  curriculum_text: str = "", model: str | None = None,
                  max_repair: int = 1, timeout: int = 600,
                  progress=None, job: "Job | None" = None,
                  partial_path: str | None = None, resume: bool = False) -> dict:
    """Generate a schema-valid deck dict via shell + sections.

    Resumable + stoppable: completed stages are written to `partial_path` after
    each section, so a Stop loses no finished work and a Resume continues from the
    first unfinished section. `job` (a Job) lets the caller cancel mid-run — a
    Cancelled exception propagates (with progress already persisted).
    """
    say = progress or (lambda *_: None)
    job = job or Job()
    topics = topics or []

    # ── Stage 1: shell (reuse from a partial on resume) ────────────────────
    shell, stubs, sections = None, None, None
    if resume and partial_path and Path(partial_path).exists():
        try:
            snap = json.loads(Path(partial_path).read_text())
            stubs = snap.get("_stubs")
            sections = snap.get("sections")
            shell = {k: v for k, v in snap.items()
                     if k not in ("_stubs", "sections", "_partial")}
            if stubs and sections is not None:
                say(f"Resuming — {sum(1 for s in sections if s)}/{len(stubs)} sections already done")
        except Exception:
            shell = stubs = sections = None

    job.check()
    if shell is None:
        say("Designing deck frame…")
        shell = _shell(subnum, title, topics, curriculum_text, job=job)
        shell.setdefault("subnum", subnum)
        shell.setdefault("title", title)
        stubs = shell.get("sections", [])[:5]
        sections = [None] * len(stubs)
        _save_partial(partial_path, shell, stubs, sections)

    # ── Stage 2: sections (sequential, persisted after each) ───────────────
    pending = [i for i, s in enumerate(sections) if not s]
    say(f"Writing {len(pending)} of {len(stubs)} sections…")
    failed = []
    for i in pending:
        job.check()
        try:
            sections[i] = _section(subnum, title, stubs[i], curriculum_text, job=job)
            _save_partial(partial_path, shell, stubs, sections)
            say(f"Section {i+1}/{len(stubs)} done")
        except (Cancelled, Paused):
            raise          # keep the partial; Resume picks up at this section
        except Exception as e:
            failed.append(i)
            say(f"Section {i+1} stalled ({type(e).__name__}) — will retry")
    for i in failed:
        job.check()
        say(f"Retrying section {i+1}…")
        try:
            sections[i] = _section(subnum, title, stubs[i], curriculum_text,
                                   timeout=SECTION_TIMEOUT * 2, job=job)
            _save_partial(partial_path, shell, stubs, sections)
        except (Cancelled, Paused):
            raise
        except Exception as e:
            say(f"Section {i+1} failed twice: {e}")

    deck = dict(shell)
    deck["sections"] = [s for s in sections if s]

    # ── Stage 3: validate / repair / image planning ───────────────────────
    job.check()
    say("Validating…")
    report = validate(deck)
    attempt = 0
    while not report["ok"] and attempt < max_repair:
        attempt += 1
        job.check()
        say(f"Repairing {len(report['errors'])} issue(s)…")
        deck = _repair(deck, report["errors"], subnum, title, timeout, model, job=job)
        report = validate(deck)

    deck["_validation"] = {**report, "repair_attempts": attempt, "model": model or MODEL}

    job.check()
    say("Planning slide images…")
    try:
        image_specs(deck, model=model, job=job)
    except (Cancelled, Paused):
        raise
    except Exception as e:
        say(f"Image planning skipped ({type(e).__name__})")

    # finished — drop the partial
    if partial_path:
        try:
            Path(partial_path).unlink()
        except Exception:
            pass
    say("Done.")
    return deck


# ── Image spec layer (one cheap call per deck) ─────────────────────────────
# The renderer/harvester need to know WHICH image each slide should show. The
# model is far better than a keyword heuristic at choosing a concrete, on-topic
# image for a clinical slide, so we spend ONE small call mapping slide titles →
# {query, must_show, modality}. It picks the slides that genuinely warrant a real
# clinical/anatomical image (≥12, so ≥8 survive sourcing+verification); the rest
# stay image-less → pearl layout. Content is untouched — this only adds specs.
def image_specs(deck: dict, model: str | None = None, timeout: int = 180, job=None) -> dict:
    """Attach an `image_spec` to the slides best suited to a real image. Returns
    the deck. Best-effort: any failure leaves the deck unchanged."""
    flat = []  # (section_idx, slide_idx, title)
    for si, sec in enumerate(deck.get("sections", [])):
        for li, sl in enumerate(sec.get("slides", [])):
            flat.append((si, li, sl.get("title", "")))
    if not flat:
        return deck
    listing = "\n".join(f"{n}. {t}" for n, (_, _, t) in enumerate(flat))
    want = max(12, min(len(flat), 16))
    prompt = (
        STATIC_PREFIX +
        f"Deck topic: \"{deck.get('title','')}\". Below are its content-slide titles.\n"
        "For the slides that should carry a REAL clinical/anatomical IMAGE, give an "
        "image search. Each slide needs:\n"
        "  • query: 2-4 concrete medical nouns naming a DEPICTABLE subject that exists as "
        "a real photo/scan/diagram (e.g. \"capnography waveform\", \"endotracheal "
        "intubation\", \"crash cart\", \"bedside patient monitor\", \"larynx anatomy "
        "diagram\"). Pick a concrete VISUAL PROXY even for an abstract slide — e.g. a "
        "teamwork slide → \"ICU bedside rounds\"; an equipment slide → \"resuscitation "
        "trolley\". NOT the slide's wording.\n"
        "  • must_show: ONE short phrase (≤4 words) naming the single core thing the image "
        "should show — a loose hint, not a checklist.\n"
        "  • modality: one of photo | scan | diagram.\n"
        f"Choose at least {want} slides. Return ONLY JSON: "
        '{"specs":[{"i":int,"query":str,"must_show":[str],"modality":str}]}\n\n'
        "Slides:\n" + listing
    )
    data = _extract_json(_run(prompt, timeout=timeout, model=model, job=job, stage="image_specs"))
    n = 0
    for s in data.get("specs", []):
        i = s.get("i")
        if not isinstance(i, int) or not (0 <= i < len(flat)):
            continue
        si, li, _ = flat[i]
        spec = {"query": s.get("query", ""),
                "must_show": s.get("must_show", []),
                "modality": s.get("modality", "")}
        if spec["query"]:
            deck["sections"][si]["slides"][li]["image_spec"] = spec
            n += 1
    return deck


if __name__ == "__main__":
    import sys
    import time
    sn = sys.argv[1] if len(sys.argv) > 1 else "9.9"
    tt = sys.argv[2] if len(sys.argv) > 2 else "Carotid Doppler Ultrasound"
    t0 = time.time()
    deck = generate_deck(sn, tt, progress=lambda m: print(f"  · {m}", flush=True))
    out = Path(__file__).resolve().parent.parent / "generated" / f"deck_{sn.replace('.', '_')}.json"
    out.write_text(json.dumps(deck, indent=2, ensure_ascii=False))
    print(json.dumps({"saved": str(out), "secs": round(time.time() - t0, 1),
                      "validation": deck.get("_validation")}, indent=2))
