"""Odin v2 — content generator (parallel, module-3 reference).

Claude (local CLI = your subscription) writes the deck as STRUCTURED CONTENT JSON
that the fixed template renders. The model never authors Python or touches
layout, so the gold FORMAT is guaranteed by the template engine regardless of
model tier — which is why Sonnet is the default.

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
import lang_lesson   # the language-lesson format (fixed ~22-slide communicative lesson)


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
        self.provider = "claude"   # which backend this run uses (set by generate_deck)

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
from cli_path import resolve_cli   # noqa: E402  (auto-detects the Claude CLI)
_CLI = resolve_cli()

# ── Domain layer ────────────────────────────────────────────────────────────
# Odin serves more than one subject. A deck's chosen ENGINE selects the domain:
# the language-school engines (french/portuguese/finnish) produce LANGUAGE decks;
# every other engine keeps the original MEDICAL fellowship decks. The domain swaps
# the persona, the reference pedagogy, the audience ladder, the section schema and
# the validation gates so a language deck reads like a language lesson — target
# words, register and example sentences — not a clinical one.
_LANGUAGE_ENGINES = frozenset({"french", "portuguese", "finnish"})


def domain_of(engine_id: str | None) -> str:
    return "language" if (engine_id or "").strip().lower() in _LANGUAGE_ENGINES else "medical"


# Persona + reference pedagogy per domain. Kept BYTE-IDENTICAL *within* a domain
# and placed first in every prompt so it forms a cacheable prefix (cheap on
# repeat) and never varies the pedagogy between calls.
_PERSONA = {
    "medical": "You are a fellowship-level ultrasound educator.",
    "language": "You are an expert language teacher and curriculum designer at a professional language school.",
}
_REF = {
    "medical": (
        "Model the depth and style on the gold Module 3 fellowship decks: 6 content "
        "slides per section, each with 3-5 tight bullets where AT LEAST ONE bullet "
        "states a concrete number/threshold with units; a real `src` citation "
        "(author/guideline/journal + year) on every slide; one clinical pearl per "
        "slide. Be medically accurate — established ranges, not invented precision."),
    "language": (
        "Model each section on strong communicative language teaching: 4-6 content "
        "slides per section, each with 3-5 tight bullets that teach USABLE language — "
        "give the target word or phrase in the language WITH its English meaning, say "
        "when and how it is used (register / formality), and add a short natural example "
        "sentence. Put the reference level in `src` (e.g. 'CEFR A1', 'everyday usage'). "
        "Add one practical teaching tip per slide. Be linguistically accurate — real "
        "usage and register, never invented rules."),
}


def _static_prefix(domain: str = "medical") -> str:
    """Cacheable persona+reference head for `domain` (medical is the default)."""
    d = domain if domain in _PERSONA else "medical"
    return _PERSONA[d] + " " + _REF[d] + "\n"


# Back-compat alias (medical default) for any external caller still importing it.
STATIC_PREFIX = _static_prefix("medical")

# ── Course level → concrete DEPTH PROFILE (ISCED 2011, levels 0–9) ───────────
# Selecting a level changes the TANGIBLE depth of the generated deck — how many
# content slides per section, how many bullets per slide, how many quantitative
# facts, and the audience/terminology — not merely its tone. Every knob stays
# WITHIN the gold schema bounds (4–6 slides/section, 3–5 bullets/slide, ≥1 numeric
# bullet, a real citation per slide), so higher/lower levels still validate and
# render. The block is appended AFTER the byte-identical STATIC_PREFIX so the
# cacheable head never changes.
_LEVEL_AUDIENCE = {
    "medical": {
        "isced0": "pre-school / early-childhood learners",
        "isced1": "primary-school pupils",
        "isced2": "lower-secondary (middle-school) students",
        "isced3": "upper-secondary (high-school) students",
        "isced4": "post-secondary non-tertiary / vocational trainees",
        "isced5": "short-cycle tertiary (diploma / associate) students",
        "isced6": "undergraduate (Bachelor's / MBBS) medical students",
        "isced7": "postgraduate (Master's / MD / residency) trainees",
        "isced8": "doctoral / fellowship-level subspecialists",
        "isced9": "mixed / unspecified-level learners",
    },
    "language": {
        "isced0": "very young beginners (pre-school)",
        "isced1": "children beginning the language (primary)",
        "isced2": "lower-secondary beginner learners (≈CEFR A1)",
        "isced3": "upper-secondary learners (≈CEFR A2)",
        "isced4": "adult vocational learners (≈CEFR A2-B1)",
        "isced5": "diploma-level learners (≈CEFR B1)",
        "isced6": "undergraduate language learners (≈CEFR B1-B2)",
        "isced7": "postgraduate / advanced learners (≈CEFR B2-C1)",
        "isced8": "near-native / teacher-training learners (≈CEFR C1-C2)",
        "isced9": "mixed-level learners",
        # Graded on CEFR instead: proficiency only — these say nothing about the
        # learners' schooling, so an A1 lesson can be aimed at a doctoral student.
        # The band itself is named by the label/pitch; don't repeat it here.
        "cefr_a1": "beginner learners of any age",
        "cefr_a2": "elementary learners of any age",
        "cefr_b1": "intermediate learners of any age",
        "cefr_b2": "upper-intermediate learners of any age",
        "cefr_c1": "advanced learners of any age",
        "cefr_c2": "near-native learners of any age",
    },
}
DEFAULT_LEVEL = "isced8"

# Tiers by ISCED number → (applies up-to-n, slides/section, bullets/slide,
# numeric-bullets/slide, pitch). Shallow at the bottom, densest at the top.
# Language tiers carry NO numeric-bullet requirement (numbers=0): a greetings
# lesson shouldn't be forced to invent a statistic on every slide.
_LEVEL_TIERS = {
    "medical": [
        (1, 4, 3, 1, "beginners: plain everyday language, define every term on first use, "
                     "one idea per bullet, foundational concepts only"),
        (3, 4, 3, 1, "school-age learners: simple clear language, define specialist terms, "
                     "keep every reasoning step explicit, foundational depth only"),
        (5, 5, 4, 1, "early-tertiary learners: introductory clinical depth, standard ranges "
                     "over subspecialty nuance, reasoning made explicit"),
        (6, 5, 4, 1, "undergraduate medical students: solid foundational depth — core "
                     "mechanisms, standard values and first-line management, minimal edge cases"),
        (7, 6, 5, 2, "postgraduate trainees: applied clinical depth, guideline-level detail, "
                     "differential and management reasoning, common pitfalls"),
        (9, 6, 5, 2, "fellowship/doctoral subspecialists: maximum rigor — subspecialty nuance, "
                     "edge cases, precise thresholds and current best evidence"),
    ],
    "language": [
        (1, 4, 3, 0, "absolute beginners: only the most frequent words and set phrases, "
                     "everything glossed in English, one idea per bullet"),
        (3, 4, 3, 0, "beginner learners: high-frequency everyday language and simple set "
                     "phrases, clear register cues, every phrase glossed"),
        (5, 5, 4, 0, "elementary learners: broaden vocabulary and simple grammar patterns, "
                     "short natural example sentences, common register"),
        (6, 5, 4, 0, "intermediate learners: fuller sentences, common idioms and connectors, "
                     "clear formal/informal contrasts"),
        (7, 6, 5, 0, "advanced learners: nuanced register, idiomatic usage, professional and "
                     "academic contexts, common pitfalls"),
        (9, 6, 5, 0, "near-native learners: subtle register, regional variation, stylistic "
                     "precision, fine distinctions"),
    ],
}


def _level_num(level: str) -> int:
    """Depth number for `level`. A language course may be graded on the CEFR ladder
    instead of ISCED (see lang_lesson.CEFR_DEPTH); both map to the same tier scale,
    so isced3 and cefr_a2 pitch identically and only the audience wording differs."""
    s = (level or "").strip().lower()
    if s in lang_lesson.CEFR_DEPTH:
        return lang_lesson.CEFR_DEPTH[s]
    return int(s[5:]) if s.startswith("isced") and s[5:].isdigit() else 8


def _level_profile(level: str, domain: str = "medical") -> dict:
    """Concrete depth knobs for `level` in `domain` — within the schema bounds."""
    dom = domain if domain in _LEVEL_TIERS else "medical"
    n = _level_num(level)
    slides, bullets, numbers, pitch = next(
        (s, b, num, p) for up_to, s, b, num, p in _LEVEL_TIERS[dom] if n <= up_to)
    aud = _LEVEL_AUDIENCE[dom].get((level or "").strip().lower(),
                                   _LEVEL_AUDIENCE[dom][DEFAULT_LEVEL])
    return {"audience": aud, "slides": slides, "bullets": bullets,
            "numbers": numbers, "pitch": pitch}


def estimate_medical_slides(level: str) -> tuple[int, int]:
    """(low, high) rendered PAGE count for one medical deck at `level`. Derived from
    the actual render math, checked against real decks: a deck renders as
    sections × (slides/section + 3 per-section extras) + ~19 fixed pages (title,
    toc, objectives, hook, close …). The schema allows 4–6 sections (gold 5), which
    is the spread — e.g. ISCED 8 → 55–73 (a real fellowship deck landed at 64),
    ISCED 2 → 43–57 (a real one landed at 54). Level enters via slides/section."""
    spb = _level_profile(level, "medical")["slides"]
    per = spb + 3
    return (4 * per + 19, 6 * per + 19)


def _level_directive(level: str, domain: str = "medical") -> str:
    """Audience + density block appended to content prompts for `level`."""
    p = _level_profile(level, domain)
    out = (f"\nTARGET AUDIENCE: {p['audience']}. Pitch to {p['pitch']}.\n"
           f"DENSITY: {p['bullets']} bullets per slide")
    if p["numbers"]:
        out += (f", at least {p['numbers']} bullet(s) per slide carrying a concrete "
                f"number/threshold with units")
    return out + ".\n"


def _level_label(level: str, domain: str = "medical") -> str:
    """Human-readable level tag for the deck / metrics / UI, e.g.
    'ISCED 8 · doctoral / fellowship-level subspecialists · 6 slides×5 bullets'.
    Names the ladder the level was actually picked on — a CEFR course reads
    'CEFR A1 · …', never 'ISCED 2', which would assert a school stage nobody chose."""
    p = _level_profile(level, domain)
    s = (level or "").strip().lower()
    ladder = f"CEFR {s[5:].upper()}" if s in lang_lesson.CEFR_DEPTH else f"ISCED {_level_num(level)}"
    return (f"{ladder} · {p['audience']} · "
            f"{p['slides']} slides×{p['bullets']} bullets")

# ── Local-model quality boosters (applied ONLY when provider != claude) ──────
# Claude infers fellowship depth from the terse prompt above; a local 14B model
# needs the bar drawn explicitly plus a concrete exemplar to imitate. These are
# appended to the LOCAL prompts only, so Claude's prompts/tokens never change.
def _is_local(job) -> bool:
    return (getattr(job, "provider", "claude") or "claude").strip().lower() != "claude"


_LOCAL_DEPTH = (
    "\n\nDEPTH REQUIREMENTS — write at fellowship-textbook depth, NOT a summary:\n"
    "• Each bullet is a COMPLETE clinical statement of 12-25 words, never a bare phrase.\n"
    "• At least TWO bullets per slide carry a concrete number WITH units or a named "
    "threshold (e.g. '12-15 mmHg', '2.5 cm', 'sensitivity 92%', '55.5 kHz').\n"
    "• Every `src` is a REAL specific citation: author/society + year + guideline/journal "
    "(e.g. 'AAGL Guideline 2021, JMIG'). Never 'various studies' or 'research shows'.\n"
    "• The clinical pearl gives a specific, actionable expert insight with a number or named "
    "technique — not a platitude.\n"
    "• Use precise terminology (anatomy, instruments, settings, complication rates) and "
    "established ranges over vague adjectives ('significant', 'many', 'often').\n"
)

# One gold-depth section, used as a FORMAT+DEPTH template for local models. The
# model is told to match its specificity, not copy its content.
_LOCAL_SECTION_EXAMPLE = json.dumps({
    "num": 1, "name": "Section 1: Energy Systems in Laparoscopy",
    "topics": "monopolar · bipolar · ultrasonic · thermal spread",
    "objectives": [
        "Compare the lateral thermal spread of monopolar, bipolar and ultrasonic energy",
        "Select the appropriate energy modality for a given tissue plane",
        "Recognise the mechanisms of inadvertent thermal injury near the ureter and bowel"],
    "expectations": [
        "State safe power settings for each modality",
        "Describe lateral thermal spread margins in millimetres",
        "Name the minimum distance to keep energy from bowel and ureter"],
    "slides": [{
        "title": "Lateral Thermal Spread by Modality",
        "bullets": [
            "Monopolar coagulation produces lateral thermal spread up to 5 mm, the widest of the common modalities.",
            "Bipolar energy confines spread to roughly 2-3 mm by passing current between the two jaws only.",
            "Ultrasonic devices cut at 55.5 kHz with 1-2 mm spread and ~100°C peak versus >200°C for electrosurgical arcs.",
            "Keep at least 2 cm between any active electrode and the ureter or bowel to avoid delayed necrosis."],
        "src": "AAGL Practice Guideline, 2021, JMIG",
        "pearl": {"head": "Clinical Pearl",
                  "body": "Within 1 cm of the ureter switch monopolar to bipolar — the 2-3 mm spread margin keeps you inside the safe zone.",
                  "src": "Wallwiener et al., 2019"}}],
    "clinical_example": {
        "history": "38-year-old undergoing laparoscopic excision of a 4 cm left endometrioma.",
        "findings": "Dense adhesions fixing the ovary to the pelvic sidewall over the ureter.",
        "diagnosis": "Stage III endometriosis with ureteric proximity.",
        "outcome": "Bipolar dissection kept thermal spread <3 mm; ureter preserved; no stricture at 6 weeks.",
        "source": "Illustrative case, ESGE technique standards 2019"},
    "key_fact": {"fact": "Ultrasonic devices vibrate at 55,500 cycles per second.",
                 "explanation": "Mechanical vibration denatures protein and seals vessels up to 5 mm at ~100°C, far below the >200°C of electrosurgical arcs, so smoke and char are minimal.",
                 "source": "Ethicon Harmonic technical data, 2020"},
    "analogy": {"topic": "Thermal spread",
                "analogy_text": "Like the ripple around a stone dropped in a pond — monopolar makes a wide ripple, bipolar a tight one.",
                "medical_text": "The ripple is the zone of collateral heating; bipolar shrinks it near vital structures."},
}, ensure_ascii=False)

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
    """Dispatch one completion to the active provider. The provider is carried on
    the Job (set by generate_deck), so the concurrent section threads all agree;
    with no Job it honours $ODIN_PROVIDER, defaulting to Claude. The Claude path
    stays in _run_claude, unchanged."""
    provider = getattr(job, "provider", None) or os.environ.get("ODIN_PROVIDER", "claude")
    if provider and provider != "claude":
        import providers
        return providers.complete(provider, prompt, model=model, timeout=timeout,
                                  job=job, stage=stage)
    return _run_claude(prompt, timeout, model=model, job=job, stage=stage)


def _run_claude(prompt: str, timeout: int, model: str | None = None, job: "Job | None" = None,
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
    dom = getattr(job, "domain", "medical")
    grounding = _ground(curriculum, f"{title} {' '.join(topics)}", 6000)
    benefits = ({"personal": ["4 personal benefits to the learner"],
                 "professional": ["4 real-world / career benefits of using the language"]}
                if dom == "language" else
                {"personal": ["4 personal/skill benefits to the learner"],
                 "professional": ["4 professional/clinical-practice benefits"]})
    deck_word = "language-lesson" if dom == "language" else "Swiss IMR teaching"
    shape = {
        "subnum": "str", "title": "str", "subtitle": "str",
        "toc": "[[section_name, short_desc] x5]",
        "objectives": "[5 measurable learning objectives]",
        "agenda": "[5 strings]",
        "expectations": {"dont": ["..."], "do": ["..."]},
        "benefits": benefits,
        "open_hook": {"bignum": "str", "headline": "str", "body_lead": "str",
                      "body_bold": "str", "body_tail": "str", "src": "str", "kicker": "THE REALITY"},
        "close": {"body": "vision paragraph", "punch": ["bold", "climax", "phrases"], "src": "str"},
        "thankyou_subtitle": "str",
        "sections": [{"num": 1, "name": "Section 1: ...", "topics": "a · b · c · d"}],
    }
    prompt = (
        _static_prefix(dom) +
        f"Produce the FRAME of one {deck_word} deck as JSON (no section "
        "bodies yet). Exactly 5 sections, each as {num,name,topics}. "
        "Do NOT include a DEFEATS block. Return ONLY JSON of "
        "this shape:\n" + json.dumps(shape) + "\n\n"
        f"subnum=\"{subnum}\"  title=\"{title}\"  "
        f"topics={', '.join(topics) if topics else '(infer from title)'}" +
        _level_directive(getattr(job, "level", DEFAULT_LEVEL), dom) + grounding
    )
    if _is_local(job):   # local models need the depth bar drawn explicitly
        prompt += _LOCAL_DEPTH
    return _extract_json(_run(prompt, timeout=SECTION_TIMEOUT, job=job, stage="shell"))


# ── Stage 2: one section body (run a few of these concurrently) ────────────
def _section(subnum, title, stub, curriculum, timeout=SECTION_TIMEOUT, job=None):
    grounding = _ground(curriculum,
                        f"{stub.get('name', '')} {stub.get('topics', '')} {title}", 3500)
    dom = getattr(job, "domain", "medical")
    prof = _level_profile(getattr(job, "level", DEFAULT_LEVEL), dom)
    if dom == "language":
        bullet_hint = (f"{prof['bullets']} bullets teaching usable language "
                       "(target phrase + English gloss + when/how used)")
        pearl_head = "Language Tip"
        # The three fixed blocks are reframed as language material (same JSON keys
        # so the renderer/validator are unchanged). `medical_text` = the language use.
        example = {"history": "the situation / context (e.g. 'meeting a colleague')",
                   "findings": "a short natural example exchange in the language + English gloss",
                   "diagnosis": "the correct / idiomatic phrasing to use here",
                   "outcome": "why it works — register and effect",
                   "source": "reference (e.g. 'CEFR A1', 'everyday usage')"}
        keyfact = {"fact": "one key phrase or rule worth memorising (in the language)",
                   "explanation": "how and when to use it, with an example",
                   "source": "reference (e.g. 'CEFR A1')"}
        analogy = {"topic": "str", "analogy_text": "an everyday memory hook for the learner",
                   "medical_text": "how it actually works in the language"}
        domain_note = (
            "\nThis is a LANGUAGE lesson. Every slide must teach usable language: give the "
            "target word/phrase IN THE LANGUAGE with its English meaning, when/how to use it "
            "(register), and a short example sentence. Do NOT invent statistics or clinical "
            "facts. `clinical_example` is a real-life dialogue/situation, `key_fact` is a key "
            "phrase or rule, `analogy` is a learner memory hook.\n")
    else:
        bullet_hint = f"{prof['bullets']} bullets, >={prof['numbers']} with a number+unit"
        pearl_head = "Clinical Pearl"
        example = {"history": "str", "findings": "str", "diagnosis": "str",
                   "outcome": "str", "source": "str"}
        keyfact = {"fact": "str", "explanation": "str", "source": "str"}
        analogy = {"topic": "str", "analogy_text": "everyday", "medical_text": "mapping"}
        domain_note = ""
    shape = {
        "num": stub.get("num"), "name": stub.get("name"), "topics": stub.get("topics"),
        "objectives": ["3 learning objectives for THIS section"],
        "expectations": ["3 learner expectations"],
        "slides": [{"title": "str", "bullets": [bullet_hint],
                    "src": "citation+year" if dom != "language" else "reference (e.g. CEFR A1)",
                    "pearl": {"head": pearl_head, "body": "str", "src": "str"}}],
        "clinical_example": example,
        "key_fact": keyfact,
        "analogy": analogy,
    }
    deck_word = "language-lesson" if dom == "language" else "Swiss IMR"
    prompt = (
        _static_prefix(dom) +
        f"You are writing ONE SECTION of a {deck_word} deck titled \"{title}\" "
        f"(sub-module {subnum}).\n"
        f"Section: {stub.get('name')}  |  topics: {stub.get('topics')}\n"
        f"Produce EXACTLY {prof['slides']} content slides for this section. Return "
        "ONLY a JSON object for this one section of this shape:\n" + json.dumps(shape) +
        domain_note +
        _level_directive(getattr(job, "level", DEFAULT_LEVEL), dom) + grounding
    )
    if _is_local(job):   # local models: add the depth rubric + a gold exemplar to imitate
        prompt += (_LOCAL_DEPTH +
                   "\nMatch the DEPTH and specificity of this EXAMPLE section — it is a "
                   "template for quality only; write about YOUR topic, do not reuse its "
                   "content:\n" + _LOCAL_SECTION_EXAMPLE)
    sec = _extract_json(_run(prompt, timeout=timeout, job=job, stage="section"))
    sec.setdefault("num", stub.get("num"))
    sec.setdefault("name", stub.get("name"))
    sec.setdefault("topics", stub.get("topics", ""))
    return sec


# ── Local refine pass: draft → deepen (local models only) ───────────────────
def _enrich_section(section, subnum, title, timeout, job=None):
    """Second pass that deepens ONE already-drafted section to fellowship depth.
    Local 14B models draft shallow; this draft→revise step is where most of the
    quality gap closes. Same shape/keys/slide-count; identity preserved."""
    dom = getattr(job, "domain", "medical")
    deck_word = "language-lesson" if dom == "language" else "fellowship"
    depth = "" if dom == "language" else _LOCAL_DEPTH
    prompt = (
        _static_prefix(dom) +
        f"Below is a DRAFT section of a {deck_word} deck titled \"{title}\" "
        f"(sub-module {subnum}). Rewrite it to be deeper and more precise while "
        "keeping the SAME JSON shape, the SAME keys, the SAME number of slides, and "
        "the section's num/name/topics unchanged." + depth +
        "\nReturn ONLY the improved section JSON.\n\nDRAFT:\n"
        + json.dumps(section, ensure_ascii=False))
    out = _extract_json(_run(prompt, timeout=timeout, job=job, stage="enrich"))
    for k in ("num", "name", "topics"):
        out.setdefault(k, section.get(k))
    # never let a refine pass drop slides — keep the draft if it returned fewer
    if len(out.get("slides") or []) < len(section.get("slides") or []):
        return section
    return out


# ── Targeted repair ────────────────────────────────────────────────────────
# Validation errors are tagged "[section name] …". We fix ONLY the offending
# sections — re-sending one section's JSON, not the whole 60-slide deck — which
# is both far cheaper and more focused (the model isn't distracted by the rest).
def _repair(deck, errors, subnum, title, timeout, model, job=None):
    by_section, deck_level = {}, []
    for e in errors:
        m = re.match(r"\[(.*?)\]", e)
        (by_section.setdefault(m.group(1), []).append(e) if m else deck_level.append(e))

    dom = getattr(job, "domain", "medical")
    sections = deck.get("sections", [])
    for nm, errs in by_section.items():
        idx = next((i for i, s in enumerate(sections) if s.get("name") == nm), None)
        if idx is None:
            continue
        try:
            fixed = _extract_json(_run(
                _static_prefix(dom) +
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
                _static_prefix(dom) + "Fix these deck-level issues and return ONLY the "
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


def _generate_language_lesson(subnum, title, engine, level, curriculum, job, say, model):
    """Generate a fixed ~22-slide communicative language LESSON (the folder format),
    not the medical section-based deck. One structured call + one repair pass."""
    language = lang_lesson.language_of(engine)
    say(f"Writing {language} lesson…")
    prompt = lang_lesson.lesson_prompt(subnum, title, language, level, curriculum)
    lesson = None
    for _ in range(2):
        job.check()
        try:
            lesson = _extract_json(_run(prompt, timeout=SECTION_TIMEOUT, job=job, stage="lesson"))
            break
        except (Cancelled, Paused):
            raise
        except Exception as e:
            say(f"Lesson draft stalled ({type(e).__name__}) — retrying")
    if lesson is None:
        raise RuntimeError("language lesson generation failed")

    rep = lang_lesson.validate_lesson(lesson)
    if not rep["ok"]:
        say(f"Fixing {len(rep['errors'])} lesson issue(s)…")
        try:
            lesson = _extract_json(_run(
                _static_prefix("language") +
                "Fix these issues and return ONLY the corrected lesson JSON (same "
                "shape, same keys):\n- " + "\n- ".join(rep["errors"]) + "\n\n"
                + json.dumps(lesson, ensure_ascii=False),
                timeout=SECTION_TIMEOUT, job=job, stage="lesson"))
            rep = lang_lesson.validate_lesson(lesson)
        except (Cancelled, Paused):
            raise
        except Exception:
            pass

    lesson["subnum"] = subnum
    lesson["submodule_num"] = subnum
    lesson.setdefault("submodule_title", title)
    lesson["domain"] = "language"
    lesson["format"] = "lang_lesson"     # render.py routes this to lang_lesson.render_lesson
    lesson["engine"] = engine
    lesson["level"] = level or DEFAULT_LEVEL
    lesson["level_label"] = _level_label(level, "language")
    lesson["_validation"] = {**rep, "repair_attempts": 0, "model": model or MODEL}
    say("Done.")
    return lesson


def generate_deck(subnum: str, title: str, topics: list[str] | None = None,
                  curriculum_text: str = "", model: str | None = None,
                  max_repair: int = 1, timeout: int = 600,
                  progress=None, job: "Job | None" = None,
                  partial_path: str | None = None, resume: bool = False,
                  provider: str = "claude", level: str = DEFAULT_LEVEL,
                  engine: str | None = None) -> dict:
    """Generate a schema-valid deck dict via shell + sections.

    Resumable + stoppable: completed stages are written to `partial_path` after
    each section, so a Stop loses no finished work and a Resume continues from the
    first unfinished section. `job` (a Job) lets the caller cancel mid-run — a
    Cancelled exception propagates (with progress already persisted).

    `engine` selects the subject DOMAIN (the language-school engines produce
    language decks; everything else the medical fellowship decks).
    """
    say = progress or (lambda *_: None)
    job = job or Job()
    job.provider = provider or "claude"   # route every _run in this deck to the chosen backend
    job.level = level or DEFAULT_LEVEL    # steer audience/depth of every content prompt
    job.domain = domain_of(engine)        # medical vs language — swaps persona/schema/gates
    topics = topics or []

    # Language courses use a wholly different FORMAT — a fixed ~22-slide lesson with
    # grammar / Q&A tables (the "language theme folder" style), not the medical
    # shell+sections flow. Route them to the dedicated lesson generator.
    if job.domain == "language":
        return _generate_language_lesson(subnum, title, engine, level, curriculum_text,
                                         job, say, model)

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
    deck["domain"] = job.domain   # so validate() applies the right gates (e.g. no
                                  # forced numeric bullet on a language slide)

    # ── Stage 2b: local refine pass (draft → deepen) ───────────────────────
    # Claude drafts at depth already; a local model gains most of its quality
    # here. Free + offline, so we can afford a full second pass per section.
    if _is_local(job):
        secs = deck["sections"]
        for i, s in enumerate(secs):
            job.check()
            say(f"Deepening section {i+1}/{len(secs)} (local refine)…")
            try:
                secs[i] = _enrich_section(s, subnum, title, timeout, job=job)
                _save_partial(partial_path, shell, stubs, secs)
            except (Cancelled, Paused):
                raise
            except Exception:
                pass   # keep the draft section if the refine call fails
        max_repair = max(max_repair, 2)   # give local more chances to hit the gates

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

    # Stamp the course level onto the deck so downstream (record, metrics, UI,
    # and any level-aware template) can surface the depth it was written at.
    deck["level"] = (level or DEFAULT_LEVEL)
    deck["level_label"] = _level_label(level, job.domain)
    deck["level_profile"] = _level_profile(level, job.domain)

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
    course_hint = deck.get("fellowship") or deck.get("submodule_title") or deck.get("title", "")
    prompt = (
        STATIC_PREFIX +
        f"Deck topic: \"{deck.get('title','')}\" (course: \"{course_hint}\").\n"
        "FIRST decide the medical SPECIALTY / domain of this deck as 1-3 words "
        "(e.g. \"regional anesthesia\", \"cardiology\", \"obstetric ultrasound\").\n"
        "Below are its content-slide titles. For the slides that should carry a REAL "
        "clinical/anatomical IMAGE, give an image search. Each slide needs:\n"
        "  • query: 2-4 concrete medical nouns naming a DEPICTABLE subject that exists as "
        "a real photo/scan/diagram AND clearly belongs to THIS specialty (e.g. for "
        "regional anesthesia: \"ultrasound-guided interscalene block\", \"erector spinae "
        "plane sonoanatomy\", \"epidural needle insertion\"). Pick a concrete VISUAL PROXY "
        "for an abstract slide, but keep it inside the specialty. NEVER a generic term that "
        "could match an unrelated body region or organ (avoid bare \"deep fascia\", "
        "\"blood vessel\", \"catheter\", \"tablets\" — always qualify them with the "
        "specialty or the specific block/region). NOT the slide's wording.\n"
        "  • must_show: ONE short phrase (≤4 words) naming the single core thing the image "
        "should show.\n"
        "  • modality: one of photo | scan | diagram.\n"
        f"Choose at least {want} slides. Return ONLY JSON: "
        '{"domain":str,"specs":[{"i":int,"query":str,"must_show":[str],"modality":str}]}\n\n'
        "Slides:\n" + listing
    )
    data = _extract_json(_run(prompt, timeout=timeout, model=model, job=job, stage="image_specs"))
    # Domain anchors every query + the vision gate so an off-specialty but "medical"
    # image (e.g. a penile ultrasound on a fascia slide) is rejected.
    domain = str(data.get("domain") or "").strip() or _infer_domain(course_hint)
    n = 0
    for s in data.get("specs", []):
        i = s.get("i")
        if not isinstance(i, int) or not (0 <= i < len(flat)):
            continue
        si, li, _ = flat[i]
        # The model is asked for a string `query` but sometimes returns a list of
        # variants — join them so the stored spec is always a plain string.
        q = s.get("query", "")
        if isinstance(q, (list, tuple)):
            q = " ".join(str(x) for x in q if x)
        spec = {"query": str(q),
                "must_show": s.get("must_show", []),
                "modality": s.get("modality", ""),
                "domain": domain}
        if spec["query"]:
            deck["sections"][si]["slides"][li]["image_spec"] = spec
            n += 1
    return deck


# Fallback domain guess when the model omits one — pull a specialty phrase from the
# course/deck title.
_DOMAIN_HINTS = (
    "regional anesthesia", "anesthesia", "cardiology", "radiology", "obstetric",
    "gynecology", "orthopedic", "neurology", "pediatric", "surgery", "ultrasound")


def _infer_domain(text: str) -> str:
    t = (text or "").lower()
    for h in _DOMAIN_HINTS:
        if h in t:
            return h
    return ""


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
