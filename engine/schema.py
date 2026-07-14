"""Odin v2 — deck content schema + deterministic quality gates.

Two jobs:
  1. SCHEMA — the JSON contract handed to the content generator, so the model
     emits structured content (never Python) that the fixed template can render.
  2. validate() — fast, deterministic gates that REPLACE the old "QC agents loop
     until clean" stage. They check density/citations/structure, returning a
     precise pass/fail with specific issues — no LLM, milliseconds.

Length is checked RELATIVELY (4–6 content slides per section, each citation-and-
number bearing), never as a fixed page count, so a deck flexes with its material
while staying at gold density.
"""

# ── JSON Schema (generator contract) ───────────────────────────────────────
_PEARL = {
    "type": "object",
    "required": ["head", "body"],
    "properties": {
        "head": {"type": "string"},
        "body": {"type": "string"},
        "src": {"type": "string"},
    },
}
_CONTENT_SLIDE = {
    "type": "object",
    "required": ["title", "bullets", "src", "pearl"],
    "properties": {
        "title": {"type": "string"},
        "bullets": {"type": "array", "items": {"type": "string"}, "minItems": 3, "maxItems": 5},
        "src": {"type": "string", "minLength": 4},
        "pearl": _PEARL,
        "image": {"type": "string", "description": "optional image-bank filename or absolute path"},
    },
}
_SECTION = {
    "type": "object",
    "required": ["num", "name", "topics", "objectives", "expectations", "slides",
                 "clinical_example", "key_fact", "analogy"],
    "properties": {
        "num": {"type": "integer"},
        "name": {"type": "string"},
        "topics": {"type": "string"},
        "objectives": {"type": "array", "items": {"type": "string"}, "minItems": 2},
        "expectations": {"type": "array", "items": {"type": "string"}, "minItems": 2},
        "slides": {"type": "array", "items": _CONTENT_SLIDE, "minItems": 4, "maxItems": 6},
        "clinical_example": {
            "type": "object",
            "required": ["history", "findings", "diagnosis", "outcome", "source"],
            "properties": {k: {"type": "string"} for k in
                           ["history", "findings", "diagnosis", "outcome", "source"]},
        },
        "key_fact": {
            "type": "object",
            "required": ["fact", "explanation", "source"],
            "properties": {k: {"type": "string"} for k in ["fact", "explanation", "source"]},
        },
        "analogy": {
            "type": "object",
            "required": ["topic", "analogy_text", "medical_text"],
            "properties": {k: {"type": "string"} for k in ["topic", "analogy_text", "medical_text"]},
        },
    },
}
SCHEMA = {
    "type": "object",
    "required": ["subnum", "title", "subtitle", "toc", "objectives", "agenda",
                 "expectations", "open_hook", "sections", "close", "thankyou_subtitle"],
    "properties": {
        "subnum": {"type": "string"},
        "title": {"type": "string"},
        "subtitle": {"type": "string"},
        "toc": {"type": "array"},
        "objectives": {"type": "array", "items": {"type": "string"}, "minItems": 4, "maxItems": 6},
        "agenda": {"type": "array", "items": {"type": "string"}},
        "expectations": {
            "type": "object",
            "required": ["dont", "do"],
            "properties": {"dont": {"type": "array"}, "do": {"type": "array"}},
        },
        "open_hook": {
            "type": "object",
            "required": ["headline", "src"],
            "properties": {k: {"type": "string"} for k in
                           ["bignum", "headline", "body_lead", "body_bold", "body_tail", "src", "kicker"]},
        },
        "benefits": {"type": "object"},
        "sections": {"type": "array", "items": _SECTION, "minItems": 4, "maxItems": 6},
        "defeats": {"type": "object"},   # OPTIONAL — omit to match the gold (2.1 / 3.x)
        "close": {   # gold close = "WHY THIS MATTERS" vision statement (s_close_exaggerate)
            "type": "object",
            "required": ["body", "punch"],
            "properties": {
                "body": {"type": "string"},
                "punch": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                "src": {"type": "string"},
            },
        },
        "thankyou_subtitle": {"type": "string"},
    },
}

_HAS_NUM = __import__("re").compile(r"\d")


def _slide_has_number(slide):
    """Gold density: at least one bullet carries a concrete number/threshold."""
    return any(_HAS_NUM.search(b) for b in slide.get("bullets", []))


def validate(deck: dict) -> dict:
    """Deterministic gates. Returns {ok, errors, warnings}.

    errors  → must fix before render (structure/citation/density violations).
    warnings → off the gold target but renderable (e.g. objectives != 5).
    """
    errors, warnings = [], []
    # Language decks (a greetings/vocabulary lesson) must NOT be forced to carry a
    # numeric threshold on every slide — that gate is medical-only. All other gates
    # (structure, citations, the fixed section blocks) still apply.
    domain = (deck.get("domain") or "medical").strip().lower()

    for f in ("subnum", "title", "sections"):
        if not deck.get(f):
            errors.append(f"missing required top-level field: {f}")
    secs = deck.get("sections") or []
    if not (4 <= len(secs) <= 6):
        warnings.append(f"{len(secs)} sections (gold standard is 5)")

    objs = deck.get("objectives") or []
    if len(objs) != 5:
        warnings.append(f"{len(objs)} training objectives (gold standard is 5)")

    for si, sec in enumerate(secs, 1):
        nm = sec.get("name", f"section {si}")
        slides = sec.get("slides") or []
        if not (4 <= len(slides) <= 6):
            errors.append(f"[{nm}] {len(slides)} content slides (gold density is 4–6)")
        for sl in slides:
            t = sl.get("title", "?")
            if not sl.get("src"):
                errors.append(f"[{nm}] slide '{t}' has no citation (src)")
            if domain != "language" and not _slide_has_number(sl):
                errors.append(f"[{nm}] slide '{t}' has no numeric threshold in any bullet")
            nb = len(sl.get("bullets") or [])
            if not (3 <= nb <= 5):
                warnings.append(f"[{nm}] slide '{t}' has {nb} bullets (gold is 3–5)")
        for need in ("clinical_example", "key_fact", "analogy"):
            if not sec.get(need):
                errors.append(f"[{nm}] missing {need}")
        ce = sec.get("clinical_example") or {}
        if ce and not ce.get("source"):
            warnings.append(f"[{nm}] clinical example has no source")
        kf = sec.get("key_fact") or {}
        if kf and not kf.get("source"):
            errors.append(f"[{nm}] key fact has no source")

    df = deck.get("defeats")
    if df and len(df.get("items", [])) != 7:
        errors.append("defeats present but does not have exactly 7 anchors")

    # relative length estimate (informational, never a hard gate)
    est = 7 + sum(2 + len(s.get("slides", [])) + 3 for s in secs) + 2
    if not (48 <= est <= 80):
        warnings.append(f"estimated ~{est} slides (typical gold band 52–72)")

    return {"ok": not errors, "errors": errors, "warnings": warnings, "est_slides": est}


if __name__ == "__main__":
    import json
    import sys
    deck = json.loads(open(sys.argv[1]).read())
    res = validate(deck)
    print(json.dumps(res, indent=2))
