"""Odin v2 — language-lesson format (the "language theme folder" pipeline).

A language sub-module is NOT a medical fellowship deck wearing new colours. It is a
level-scaled COMMUNICATIVE lesson — hook → curiosity → objectives → grammar
(with a real conjugation TABLE) → greetings / introductions / phrases → a Q&A
TABLE → activity → facts → challenge → summary → thank-you — exactly the shape the
hand-built `language theme/` scripts (Portuguese, Finnish) produce.

This module owns that whole path, isolated from the medical generator/renderer:

    lesson_prompt(subnum, title, language, level_desc, curriculum) -> str
        The JSON contract handed to the model. All target-language content is in
        the taught language WITH English glosses.

    validate_lesson(lesson) -> {ok, errors}
        Deterministic structure gates (the lesson has its own shape, so the medical
        schema.validate() does not apply).

    render_lesson(lesson, E, outdir, basename) -> (pptx, pdf, pages)
        Builds the 22-slide PPTX themed from engine E's palette + school branding,
        then exports a PDF via LibreOffice. Geometry ported from the folder scripts
        (16:9, 13.333in × 7.5in).

The taught LANGUAGE comes from the chosen engine (french/portuguese/finnish); the
COLOURS + school wordmark come from that engine's palette constants.
"""
import json
import os
import subprocess

from pptx import Presentation
from pptx.util import Inches, Pt
from pptx.dml.color import RGBColor
from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
from pptx.enum.shapes import MSO_SHAPE

# engine id → the language actually taught
LANGUAGES = {"french": "French", "portuguese": "Portuguese", "finnish": "Finnish"}


def language_of(engine_id: str | None) -> str:
    return LANGUAGES.get((engine_id or "").strip().lower(), "the target language")


# ── The two level ladders a language course can be graded on ────────────────
# A course level is ONE value, named on EITHER ladder:
#   isced0-9  — the academic stage of the syllabus (who the learners are)
#   cefr_a1..cefr_c2 — the learners' proficiency in the language, whatever their stage
# They are separate because they genuinely differ: a doctoral student starting
# French is A1, and a retired beginner is at no academic stage at all. Grading a
# language course on ISCED forces a claim about schooling; grading it on CEFR
# forces none. The user picks whichever ladder matches what they actually know.
#
# Ordered ids + short labels — the picker's CEFR ladder, and the set the backend
# accepts as a valid level (see backend/routers/curriculum.py).
CEFR_LEVELS = [
    ("cefr_a1", "A1 — Beginner"),
    ("cefr_a2", "A2 — Elementary"),
    ("cefr_b1", "B1 — Intermediate"),
    ("cefr_b2", "B2 — Upper-intermediate"),
    ("cefr_c1", "C1 — Advanced"),
    ("cefr_c2", "C2 — Proficiency / near-native"),
]
# CEFR band → the depth number the tier tables are keyed on, so a CEFR pick scales
# the lesson exactly like the ISCED level it sits alongside (A1 as lean as ISCED 2,
# C2 as full as ISCED 8). Only the AUDIENCE framing differs, never the density.
CEFR_DEPTH = {"cefr_a1": 2, "cefr_a2": 3, "cefr_b1": 5,
              "cefr_b2": 6, "cefr_c1": 7, "cefr_c2": 8}

# How the lesson is pitched, per level id, on either ladder. The ISCED entries name
# the school stage they imply; the CEFR entries deliberately name none.
_CEFR = {
    "isced0": "pre-A1 (very young beginners): only a handful of words, everything glossed",
    "isced1": "pre-A1 (children): the most frequent words and set phrases, all glossed",
    "isced2": "A1 (lower-secondary beginners): core everyday phrases, simple grammar",
    "isced3": "A2 (upper-secondary): everyday phrases plus simple connected sentences",
    "isced4": "A2-B1 (adult vocational): practical everyday and workplace language",
    "isced5": "B1 (diploma): fuller sentences, common idioms, clear register",
    "isced6": "B1-B2 (undergraduate): richer vocabulary, idiom, formal/informal contrast",
    "isced7": "B2-C1 (postgraduate / advanced): nuanced register, idiomatic and professional usage",
    "isced8": "C1-C2 (near-native): subtle register, regional variation, stylistic precision",
    "isced9": "mixed-level learners: keep it clear and well glossed",
    "cefr_a1": "A1 (beginner, any age): core everyday phrases and set expressions, "
               "simple grammar, everything glossed",
    "cefr_a2": "A2 (elementary, any age): everyday phrases plus simple connected sentences",
    "cefr_b1": "B1 (intermediate, any age): fuller sentences, common idioms, clear register",
    "cefr_b2": "B2 (upper-intermediate, any age): richer vocabulary, idiom, "
               "formal/informal contrast",
    "cefr_c1": "C1 (advanced, any age): nuanced register, idiomatic and professional usage",
    "cefr_c2": "C2 (proficiency / near-native, any age): subtle register, regional "
               "variation, stylistic precision",
}


def cefr_pitch(level: str) -> str:
    return _CEFR.get((level or "").strip().lower(), _CEFR["isced2"])


def _level_num(level: str) -> int:
    """Depth number for `level`, named on either ladder (isced3 and cefr_a2 both → 3)."""
    s = (level or "").strip().lower()
    if s in CEFR_DEPTH:
        return CEFR_DEPTH[s]
    return int(s[5:]) if s.startswith("isced") and s[5:].isdigit() else 2


# ── Level → lesson SIZE + DEPTH ─────────────────────────────────────────────
# Selecting a level scales the language lesson like the medical decks scale: more
# items per list, bigger tables, and extra deeper slides at higher CEFR bands —
# genuinely more advanced material (idioms, register nuance, regional variation,
# common mistakes), not padding. So an A1 lesson is a lean ~16-18 slides and a
# C1-C2 lesson is a fuller ~28-30. Language-agnostic: works for every language
# engine, since the taught language comes from the engine, not from here.
#   (applies up-to ISCED n, items per phrase list, conjugation/Q&A data rows, extra slides)
_LANG_TIERS = [
    (2, 4, 3, []),
    (4, 5, 4, ["dialogue"]),
    (6, 6, 4, ["dialogue", "register"]),
    (7, 6, 5, ["dialogue", "register", "idioms"]),
    (9, 7, 5, ["dialogue", "register", "idioms", "regional", "mistakes"]),
]

# Human labels for the optional deeper slides (header shown on the slide).
_EXTRA_LABELS = {
    "dialogue": "A Short Conversation",
    "register": "Register & Formality",
    "idioms": "Idioms & Expressions",
    "regional": "Regional Variation",
    "mistakes": "Common Mistakes to Avoid",
}


def lesson_profile(level: str) -> dict:
    """Size/depth knobs for `level`: items per list, table data-rows, extra slides."""
    n = _level_num(level)
    items, rows, extras = next(
        (it, r, ex) for up, it, r, ex in _LANG_TIERS if n <= up)
    return {"cefr": cefr_pitch(level), "items": items, "rows": rows, "extras": extras}


# Fixed communicative-lesson spine, before the level-scaled deeper slides are
# added: real A1 lessons (no extras) render at ~23 pages, so the base is ~23 and
# each higher-level extra section adds roughly one slide.
_LESSON_BASE_SLIDES = 23


def estimate_language_slides(level: str) -> tuple[int, int]:
    """(low, high) rendered PAGE count for one language lesson at `level`. The lesson
    has a fixed ~23-slide spine; higher levels add deeper slides (dialogue, register,
    idioms, regional, mistakes), so C2 runs a few slides longer than A1."""
    extras = len(lesson_profile(level)["extras"])
    mid = _LESSON_BASE_SLIDES + extras
    return (mid - 3, mid + 3)


# ── Generation contract ─────────────────────────────────────────────────────
# Every list of "pairs" is [target-language, English gloss]. Tables are {cols, rows}
# where `rows` is DATA ONLY (the header lives in `cols`, never repeated in rows).
_EXTRA_FIELDS = {
    "dialogue": ("dialogue", {"title": "a short conversation title (English)",
                              "lines": [["Speaker", "a line in {L}", "English gloss"]]}),
    "register": ("register", [["a register / formality rule or phrase in {L}",
                               "when and why to use it (English)"]]),
    "idioms": ("idioms", [["an idiom or set expression in {L}", "meaning (English)"]]),
    "regional": ("regional", [["a regional variant in {L}", "where it is used (English)"]]),
    "mistakes": ("mistakes", [["a common mistake as ✗ wrong → ✓ correct in {L}",
                               "why (English)"]]),
}


def _shape(language: str, extras: list) -> dict:
    shape = {
        "subnum": "str", "title_en": "English lesson title",
        "title_native": f"the lesson title in {language}",
        "hook": {"exclaim": f"a short natural exclamation in {language}",
                 "line1": "one-line English scene-setter",
                 "line2_native": f"a question a local might ask, in {language}",
                 "line2_en": "its English meaning"},
        "did_you_know": f"one vivid true fact about {language} or its speakers (English)",
        "wondered": "a one-sentence motivational 'have you ever wondered…' line (English)",
        "objectives": ["4 can-do learning objectives (English)"],
        "agenda": ["4 agenda items (English)"],
        "expectations": {"do": ["2 do's"], "dont": ["2 don'ts"]},
        "verbs": [[f"a key verb in {language}", "English meaning"]],
        "grammar": {"note": "ONE short line explaining the conjugation (English, <=90 chars)",
                    "table": {"cols": ["Pronoun", f"verb in {language}", "verb 2", "verb 3"],
                              "rows": [["pronoun ONLY — do NOT repeat the header", "form", "form", "form"]]}},
        "greetings": [[f"a greeting in {language}", "English meaning"]],
        "introductions": [[f"a self-introduction phrase in {language}", "English meaning"]],
        "asking_name": [[f"how to ask someone's name in {language}", "register note"]],
        "politeness": [[f"a polite word in {language}", "English meaning"]],
        "farewells": [[f"a farewell in {language}", "English meaning"]],
        "qa_table": {"cols": ["Formal", "Informal"],
                     "rows": [[f"formal question in {language}", f"informal question in {language}"]]},
        "answers": [f"a natural full-sentence answer in {language}"],
        "activity": {"name": "activity name (English)",
                     "instructions": "one-line instructions (English)",
                     "prompts": [[f"a prompt in {language}", "English meaning"]],
                     "footer": "a closing instruction (English)"},
        "facts": "one authoritative fact/quote about the language (English)",
        "challenge": "a concrete speaking challenge for learners (English)",
        "summary": [["bold recap head", " — tail detail"]],
        "thankyou": f"'thank you' in {language} + ' – Thank You!'",
    }
    for ex in extras:
        key, tmpl = _EXTRA_FIELDS[ex]
        shape[key] = json.loads(json.dumps(tmpl).replace("{L}", language))
    return shape


def lesson_prompt(subnum: str, title: str, language: str,
                  level: str, curriculum: str = "") -> str:
    prof = lesson_profile(level)
    n, rows, extras = prof["items"], prof["rows"], prof["extras"]
    shape = _shape(language, extras)
    ground = ""
    if curriculum:
        ground = ("\nGround the lesson in this curriculum excerpt where relevant:\n"
                  + curriculum[:3500])
    extra_note = ""
    if extras:
        extra_note = ("\nAlso fill these deeper sections (level-appropriate): "
                      + ", ".join(_EXTRA_LABELS[e] for e in extras) + ".")
    return (
        f"You are an expert {language} teacher and curriculum designer at a "
        f"professional language school. Write ONE complete communicative lesson for "
        f"sub-module {subnum}: \"{title}\".\n"
        f"LEVEL: {prof['cefr']}.\n"
        f"ALL target-language content MUST be real, correct {language} WITH an English "
        f"gloss beside it. Never invent words. Fill EVERY field. Provide {n} items in "
        f"each of verbs, greetings, introductions, politeness, farewells; a grammar "
        f"table of {rows} DATA rows (pronoun conjugations — the column headers are in "
        f"`cols`, so DO NOT repeat a header inside `rows`); {rows} Q&A DATA rows "
        f"(again NO header row inside `rows`); {n-1} answers, 4 objectives, 4 agenda "
        f"items, 4 activity prompts, 5 summary items. Keep the grammar `note` to ONE "
        f"short line." + extra_note + "\n"
        f"Return ONLY JSON of exactly this shape (every 'pair' is "
        f"[{language}, English]):\n" + json.dumps(shape, ensure_ascii=False) + ground)


# ── Validation ──────────────────────────────────────────────────────────────
_REQUIRED = ("title_en", "title_native", "hook", "objectives", "agenda", "verbs",
             "grammar", "greetings", "introductions", "farewells", "qa_table",
             "activity", "challenge", "summary", "thankyou")


def validate_lesson(lesson: dict) -> dict:
    errors = []
    for k in _REQUIRED:
        if not lesson.get(k):
            errors.append(f"missing lesson field: {k}")
    g = lesson.get("grammar") or {}
    if g and not (g.get("table") or {}).get("rows"):
        errors.append("grammar.table has no rows")
    qa = lesson.get("qa_table") or {}
    if qa and not qa.get("rows"):
        errors.append("qa_table has no rows")
    warnings = []
    for listk in ("greetings", "introductions", "farewells", "verbs"):
        v = lesson.get(listk)
        if v is not None and not isinstance(v, list):
            errors.append(f"{listk} is not a list")
    # Keys mirror the medical schema.validate() report so the service (which reads
    # report["warnings"] / est_slides directly) handles both formats uniformly.
    # 22 base steps + one per deeper slide the level asked for. A floor, not a count:
    # render paginates overflowing sections, so the real total can only go up.
    est = 22 + sum(1 for k in _EXTRA_LABELS if lesson.get(k))
    return {"ok": not errors, "errors": errors, "warnings": warnings, "est_slides": est}


# ── Rendering ───────────────────────────────────────────────────────────────
EMU_W, EMU_H = Inches(13.333), Inches(7.5)


# ── Level → RENDER density (font baseline + shrink floor) ────────────────────
# lesson_profile() (above) scales how much CONTENT is written per level; this
# scales how it is DRAWN. Low levels render large and airy with a HIGH shrink
# floor — beginner text stays big and paginates onto a new slide before it ever
# gets small. High levels render compact with a LOW floor so dense advanced
# material fits. Together the deck's size AND its density track the level, rather
# than whichever font size the content happened to need.
_RENDER_TIERS = [
    # up-to ISCED, font scale, bullet floor pt, prose-block floor pt
    (2, 1.15, 16, 18),   # pre-A1 / A1  — big, spacious
    (4, 1.07, 14, 16),   # A2
    (6, 1.00, 12, 14),   # B1-B2        — the established baseline
    (7, 0.95, 11, 13),   # B2-C1
    (9, 0.90, 11, 12),   # C1-C2+       — dense
]


def render_profile(level: str) -> dict:
    """Font baseline + shrink floors for `level` (the render-side companion of
    lesson_profile). Higher levels draw smaller and denser; lower levels bigger."""
    n = _level_num(level)
    _, scale, fb, fbl = next(t for t in _RENDER_TIERS if n <= t[0])
    return {"scale": scale, "floor_bullet": fb, "floor_block": fbl}


def _theme(E) -> dict:
    """Pull a lesson palette from a language engine module's constants."""
    g = lambda n, d: getattr(E, n, d)
    return {
        "primary":  g("C_RED",  RGBColor(0x00, 0x9C, 0x3B)),   # flag accent / bars
        "secondary": g("C_DKBL", RGBColor(0x00, 0x27, 0x76)),  # headings
        "accent":   g("C_ORAN", g("C_TEAL", RGBColor(0xC0, 0x8A, 0x00))),
        "white":    g("C_WHT",  RGBColor(0xFF, 0xFF, 0xFF)),
        "black":    g("C_BLK",  RGBColor(0x11, 0x11, 0x11)),
        "grey":     g("C_GRY",  RGBColor(0x55, 0x55, 0x55)),
        "dgrey":    g("C_DGRY", RGBColor(0x33, 0x33, 0x33)),
        "lgrey":    RGBColor(0xEC, 0xEC, 0xEC),
        "font":     g("FONT", "Arial"),
        "school":   g("SCHOOL", "Language School"),
        "initials": g("LOGO_INITIALS", "LS"),
    }


def _fit_size(item_lens, w_in, h_in, design, floor=11, ls=1.2, cw=0.62, sa_in=0.09):
    """Largest font pt (<= design, >= floor) at which the bullet items — each of
    `item_lens[i]` characters — wrap to whole lines that FIT a box `w_in` x `h_in`
    inches. Counts wrapped lines PER item and RESERVES the inter-bullet spacing, so
    it stays conservative where an area estimate over-fills. `cw` (glyph advance) is
    set wide to cover bold text. Prevents overflow when LibreOffice ignores
    python-pptx autofit — for any language / any content length."""
    if not item_lens or w_in <= 0 or h_in <= 0:
        return design
    budget = h_in * 0.9 - len(item_lens) * sa_in       # reserve space_after per bullet
    if budget <= 0:
        budget = h_in * 0.6
    s = design
    while s > floor:
        cpl = max(1, int((w_in * 72.0) / (cw * s)))          # chars per line
        lines = sum(max(1, -(-n // cpl)) for n in item_lens)  # ceil per item, summed
        if lines * (ls * s / 72.0) <= budget:
            return round(s, 1)
        s -= 0.5
    return floor


def _paginate(item_lens, w_in, h_in, floor=11, ls=1.2, cw=0.62, sa_in=0.09):
    """Split items (each `item_lens[i]` characters) into PAGES that each fit a
    `w_in` × `h_in` box at the `floor` font size. Returns a list of (start, end)
    index ranges; an item is never split across pages.

    This is the companion of `_fit_size`: that shrinks one slide's font to fit its
    content; this ADDS slides once even the floor size cannot hold everything. Used
    together they guarantee content is never clipped nor silently truncated — a
    dense (e.g. C1-C2) lesson grows the deck instead of overflowing a slide."""
    if not item_lens:
        return [(0, 0)]
    if w_in <= 0 or h_in <= 0:
        return [(0, len(item_lens))]
    cpl = max(1, int((w_in * 72.0) / (cw * floor)))       # chars per line at floor
    line_h = ls * floor / 72.0                            # inches per wrapped line
    pages, start, cur_lines, cur_n = [], 0, 0, 0
    for i, n in enumerate(item_lens):
        li = max(1, -(-int(n) // cpl))                    # wrapped lines for this item
        budget = h_in * 0.9 - (cur_n + 1) * sa_in         # reserve space_after per item
        if cur_n and (budget <= 0 or (cur_lines + li) * line_h > budget):
            pages.append((start, i))                      # close the page, open a new one
            start, cur_lines, cur_n = i, li, 1
        else:
            cur_lines += li
            cur_n += 1
    pages.append((start, len(item_lens)))
    return pages


def _fit_scale(paras, w_in, h_in, floor=0.55, ls=1.2, cw=0.62, sa_in=0.06):
    """Uniform shrink factor (<=1, >=`floor`) at which multi-size paragraphs fit a
    `w_in`×`h_in` box. `paras` is a list of (chars, max_size_pt) — one per paragraph.
    For prose slides that mix font sizes (hook, title, expectations) where a single
    per-item fit does not apply; scales every run together so the block stays fitted
    at any content length / language without changing the design proportions."""
    if not paras or w_in <= 0 or h_in <= 0:
        return 1.0
    k = 1.0
    while k > floor:
        total = 0.0
        for chars, size in paras:
            sz = max(1.0, size * k)
            cpl = max(1, int((w_in * 72.0) / (cw * sz)))
            lines = max(1, -(-int(chars) // cpl))
            total += lines * (ls * sz / 72.0) + sa_in
        if total <= h_in * 0.95:
            return round(k, 3)
        k -= 0.05
    return floor


def _pairs(v):
    """Coerce a field into a list of (head, tail) tuples, tolerating dicts/strings."""
    out = []
    for it in v or []:
        if isinstance(it, (list, tuple)):
            out.append((str(it[0]) if it else "", str(it[1]) if len(it) > 1 else ""))
        elif isinstance(it, dict):
            out.append((str(it.get("term") or it.get("native") or ""),
                        str(it.get("gloss") or it.get("en") or it.get("meaning") or "")))
        else:
            out.append((str(it), ""))
    return out


class _Deck:
    """Small themed PPTX builder — the folder script's helpers, parameterised."""

    def __init__(self, T):
        self.T = T
        self.prs = Presentation()
        self.prs.slide_width = EMU_W
        self.prs.slide_height = EMU_H
        self.blank = self.prs.slide_layouts[6]
        # level-driven render density (set per deck from render_profile); the
        # defaults reproduce the B1-B2 baseline for any caller that doesn't set them.
        self.scale = 1.0          # multiplier on body font sizes
        self.floor_bullet = 11    # smallest pt bullets/dialogue shrink to before paginating
        self.floor_block = 12     # smallest pt for single prose blocks

    # primitives ------------------------------------------------------------
    def slide(self, bgcolor=None):
        s = self.prs.slides.add_slide(self.blank)
        s.background.fill.solid()
        s.background.fill.fore_color.rgb = bgcolor or self.T["white"]
        return s

    def rect(self, s, x, y, w, h, color, shape=MSO_SHAPE.RECTANGLE, line=False):
        sp = s.shapes.add_shape(shape, x, y, w, h)
        sp.fill.solid(); sp.fill.fore_color.rgb = color
        if not line:
            sp.line.fill.background()
        return sp

    def outline(self, s, x, y, w, h, color, weight=2.5, shape=MSO_SHAPE.RECTANGLE):
        sp = s.shapes.add_shape(shape, x, y, w, h)
        sp.fill.background(); sp.line.color.rgb = color; sp.line.width = Pt(weight)
        return sp

    def txt(self, s, x, y, w, h, runs, align=PP_ALIGN.LEFT, anchor=MSO_ANCHOR.TOP,
            space=1.0, wrap=True):
        tb = s.shapes.add_textbox(x, y, w, h)
        tf = tb.text_frame; tf.word_wrap = wrap; tf.vertical_anchor = anchor
        for i, para in enumerate(runs):
            p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
            p.alignment = align; p.line_spacing = space; p.space_after = Pt(6)
            for (t, sz, b, c, *rest) in para:
                it = rest[0] if rest else False
                r = p.add_run(); r.text = t
                r.font.size = Pt(sz); r.font.bold = b; r.font.italic = it
                r.font.name = self.T["font"]; r.font.color.rgb = c
        return tb

    def corners(self, s):
        T = self.T; d = Inches(0.55)
        self.rect(s, Inches(0.35), Inches(0.30), d, d, T["primary"], MSO_SHAPE.DIAMOND)
        self.rect(s, EMU_W - Inches(1.05), Inches(0.30), d, d, T["accent"], MSO_SHAPE.DIAMOND)
        self.rect(s, Inches(0.35), EMU_H - Inches(1.0), d, d, T["accent"], MSO_SHAPE.OVAL)
        self.rect(s, EMU_W - Inches(1.05), EMU_H - Inches(1.0), d, d, T["primary"], MSO_SHAPE.DIAMOND)

    def logo(self, s):
        T = self.T
        self.rect(s, Inches(0.45), Inches(0.36), Inches(0.58), Inches(0.58),
                  T["primary"], MSO_SHAPE.OVAL)
        self.txt(s, Inches(0.45), Inches(0.35), Inches(0.58), Inches(0.58),
                 [[(T["initials"], 16, True, T["white"])]],
                 align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE)
        self.txt(s, Inches(1.12), Inches(0.30), Inches(2.7), Inches(0.9),
                 [[(T["school"], 10.5, True, T["primary"])],
                  [("BY HENRY HARVIN® EDUCATION", 6, False, T["dgrey"])]],
                 anchor=MSO_ANCHOR.MIDDLE, space=0.98)

    def header(self, s, title, color=None):
        self.logo(s)
        self.txt(s, Inches(1.7), Inches(0.42), Inches(9.93), Inches(0.95),
                 [[(title, 30, True, color or self.T["black"])]],
                 align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE)

    def bullets(self, s, x, y, w, h, items, size=18, boxcolor=None, box=True,
                space=1.2, mark="●"):
        T = self.T; boxcolor = boxcolor or T["primary"]
        if box:
            # concentric with the (middle-anchored) text box + 0.1" padding all round,
            # so shrunk-to-fit text never hugs or crosses the border
            self.outline(s, x - Inches(0.2), y - Inches(0.1), w + Inches(0.4), h + Inches(0.2),
                         boxcolor, 2.5)
        norm = [it if isinstance(it, tuple) else (it, "") for it in items]
        # Shrink to fit: LibreOffice ignores python-pptx autofit, so long or many
        # items would overflow the box (e.g. the Summary slide). Size from the
        # per-item wrapped-line count so text ALWAYS fits — any language.
        item_lens = [len(str(a)) + len(str(b)) + 3 for a, b in norm]   # +marker/indent
        # Design size scales with level; the floor is the ABSOLUTE safety minimum
        # (11pt) so a non-paginated list can always shrink to fit. Paginated callers
        # (bullet_slides) pre-split at the higher level floor, so their pages still
        # render big — this floor only bites when there is nowhere to spill.
        size = _fit_size(item_lens, w / 914400.0, h / 914400.0,
                         design=size * self.scale, floor=11, ls=space)
        runs = []
        for head, tail in norm:
            row = [(mark + "  ", size, True, boxcolor), (str(head), size, True, T["black"])]
            if tail:
                row.append((str(tail), size, False, T["black"]))
            runs.append(row)
        self.txt(s, x, y, w, h, runs, space=space, anchor=MSO_ANCHOR.MIDDLE)

    def fit(self, text, w, h, design, ls=1.2, floor=None):
        """Font pt at which a single text block fits a `w`×`h` (EMU) box. Auto-fit
        for the fixed-size prose slides (Did You Know, Facts, Challenge, banner) so
        a long line at a high level shrinks instead of spilling off the slide. The
        design size scales and the floor defaults per level, unless a hard `floor`
        is passed (used for hero text like the hook exclaim)."""
        floor = self.floor_block if floor is None else floor
        return _fit_size([len(str(text))], w / 914400.0, h / 914400.0,
                         design=design * self.scale, floor=floor, ls=ls)

    def fit_scale(self, paras, w, h, ls=1.2, floor=0.55):
        """Uniform shrink factor for a mixed-size text block in a `w`×`h` (EMU) box.
        `paras` is a list of (chars, max_size_pt). Multiply every run's pt by the
        result so hook/title/expectations prose never spills at higher levels."""
        return _fit_scale(paras, w / 914400.0, h / 914400.0, ls=ls, floor=floor)

    def bullet_slides(self, title, items, *, x, y, w, h, size=18, boxcolor=None,
                      box=True, space=1.2, mark="●", header_color=None,
                      lead=None, lead_color=None):
        """Render `items` as ONE bullet slide when they fit, or SEVERAL when they do
        not — each carrying the header (continuations get ' (cont.)'). Replaces the
        old hard `[:8]` caps: a long or deep lesson grows the deck rather than
        dropping items or overflowing. Returns the number of slides emitted."""
        T = self.T
        boxcolor = boxcolor or T["primary"]
        norm = [it if isinstance(it, tuple) else (it, "") for it in items]
        if not norm:
            return 0
        item_lens = [len(str(a)) + len(str(b)) + 3 for a, b in norm]
        pages = _paginate(item_lens, w / 914400.0, h / 914400.0, floor=self.floor_bullet, ls=space)
        for pi, (a, b) in enumerate(pages):
            s = self.slide(); self.corners(s)
            self.header(s, title if pi == 0 else title + " (cont.)", header_color)
            if lead:
                self.txt(s, Inches(1.7), Inches(1.55), Inches(10), Inches(0.6),
                         [[(lead, 19, True, lead_color or boxcolor)]], align=PP_ALIGN.CENTER)
            self.bullets(s, x, y, w, h, norm[a:b], size=size, boxcolor=boxcolor,
                         box=box, space=space, mark=mark)
        return len(pages)

    def dialogue_slides(self, title, lines, *, box_color, x=None, y=None, w=None,
                        h=None, tx=None, ty=None, tw=None, th=None, space=1.25):
        """Render a conversation as one or more slides. Each turn's native line +
        gloss is auto-fit (native pt, gloss two smaller) and the turns are paginated,
        so a long dialogue spills onto ' (cont.)' slides instead of overflowing the
        box or being cut at 8 lines. Returns the number of slides emitted."""
        T = self.T
        x = x or Inches(1.8); y = y or Inches(1.85); w = w or Inches(9.7); h = h or Inches(4.3)
        tx = tx or Inches(2.1); ty = ty or Inches(2.05); tw = tw or Inches(9.2); th = th or Inches(3.9)
        turns = []
        for ln in lines:
            parts = [str(p) for p in ln if str(p).strip()] if isinstance(ln, (list, tuple)) else [str(ln)]
            if parts:
                turns.append(parts)
        if not turns:
            return 0
        lens = []
        for p in turns:
            if len(p) >= 3:   lens.append(len(p[0]) + len(p[1]) + len(p[2]) + 6)
            elif len(p) == 2: lens.append(len(p[0]) + len(p[1]) + 6)
            else:             lens.append(len(p[0]))
        pages = _paginate(lens, tw / 914400.0, th / 914400.0, floor=self.floor_bullet, ls=space)
        for pi, (a, b) in enumerate(pages):
            s = self.slide(); self.corners(s)
            self.header(s, title if pi == 0 else title + " (cont.)")
            sz = _fit_size(lens[a:b], tw / 914400.0, th / 914400.0,
                           design=16 * self.scale, floor=self.floor_bullet, ls=space)
            gsz = max(10, sz - 2)                          # gloss two points smaller (was 16/14)
            runs = []
            for p in turns[a:b]:
                if len(p) >= 3:
                    runs.append([(p[0] + ":  ", sz, True, T["primary"]),
                                 (p[1], sz, True, T["black"]),
                                 ("   (" + p[2] + ")", gsz, False, T["dgrey"], True)])
                elif len(p) == 2:
                    runs.append([(p[0], sz, True, T["black"]),
                                 ("   (" + p[1] + ")", gsz, False, T["dgrey"], True)])
                else:
                    runs.append([(p[0], sz, False, T["black"])])
            self.outline(s, x, y, w, h, box_color, 2)
            self.txt(s, tx, ty, tw, th, runs, space=space, anchor=MSO_ANCHOR.MIDDLE)
        return len(pages)

    def table(self, s, data, x, y, w, h, header_fill=None):
        T = self.T; header_fill = header_fill or T["primary"]
        rows, cols = len(data), len(data[0])
        tbl = s.shapes.add_table(rows, cols, x, y, w, h).table
        for i, row in enumerate(data):
            for j, v in enumerate(row):
                c = tbl.cell(i, j); c.text = str(v)
                c.fill.solid()
                c.fill.fore_color.rgb = header_fill if i == 0 else T["white"]
                r = c.text_frame.paragraphs[0].runs[0]
                r.font.size = Pt(15); r.font.name = T["font"]
                r.font.bold = (i == 0 or j == 0)
                r.font.color.rgb = T["white"] if i == 0 else T["black"]
        return tbl

    def divider(self, title):
        s = self.slide(); self.corners(s); self.logo(s)
        self.rect(s, Inches(2.2), Inches(2.55), Inches(8.9), Inches(2.4),
                  self.T["lgrey"], MSO_SHAPE.ROUNDED_RECTANGLE)
        self.txt(s, Inches(2.2), Inches(2.55), Inches(8.9), Inches(2.4),
                 [[(title, 46, True, self.T["black"])]],
                 align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE)

    def banner(self, text, size=30):
        s = self.slide(); self.corners(s); self.logo(s)
        self.outline(s, Inches(1.9), Inches(2.4), Inches(9.5), Inches(2.7), self.T["primary"], 2.5)
        size = self.fit(text, Inches(8.9), Inches(2.7), size, ls=1.15)
        self.txt(s, Inches(2.2), Inches(2.4), Inches(8.9), Inches(2.7),
                 [[(text, size, True, self.T["black"])]],
                 align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE)


def _norm_table(t, minrows=2):
    """Coerce a {cols, rows} table into a list-of-rows with the header first.

    Guards against the model repeating the column header inside `rows` (which would
    render a duplicate header row): if the first data row equals `cols`, drop it."""
    t = t or {}
    cols = [str(c) for c in (t.get("cols") or [])]
    rows = [[str(c) for c in r] for r in (t.get("rows") or []) if isinstance(r, (list, tuple))]
    if cols and rows and [c.strip().lower() for c in rows[0]] == [c.strip().lower() for c in cols]:
        rows = rows[1:]                      # header duplicated in rows → drop it
    data = ([cols] if cols else []) + rows
    return data if len(data) >= minrows else None


def render_lesson(lesson: dict, E, outdir: str, basename: str):
    """Build the lesson PPTX + PDF. Returns (pptx_path, pdf_path, pages).

    The slide count is not fixed: overflow-prone sections (dialogue, phrase lists,
    verbs, answers, the deeper slides) auto-fit their font and then PAGINATE onto
    ' (cont.)' slides when a single slide cannot hold them, so a dense high-level
    lesson grows the deck instead of overflowing or truncating content."""
    T = _theme(E)
    D = _Deck(T)
    rp = render_profile(lesson.get("level"))     # font baseline + shrink floors for this level
    D.scale, D.floor_bullet, D.floor_block = rp["scale"], rp["floor_bullet"], rp["floor_block"]
    subnum = lesson.get("subnum", "")
    title_en = lesson.get("title_en", "Language Lesson")
    title_native = lesson.get("title_native", title_en)

    # 1. HOOK
    hook = lesson.get("hook") or {}
    s = D.slide(); D.corners(s); D.logo(s)
    exclaim = hook.get("exclaim", "")
    D.txt(s, Inches(1.5), Inches(2.2), Inches(10.3), Inches(1.2),
          [[(exclaim, D.fit(exclaim, Inches(10.3), Inches(1.2), 52, ls=1.0, floor=28), True, T["primary"])]],
          align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE)
    line1 = hook.get("line1", ""); l2n = hook.get("line2_native", ""); l2e = hook.get("line2_en", "")
    hk = D.fit_scale([(len(line1), 22), (len(l2n) + len(l2e) + 3, 24)],
                     Inches(10.3), Inches(1.8), ls=1.3)
    D.txt(s, Inches(1.5), Inches(3.7), Inches(10.3), Inches(1.8),
          [[(line1, 22 * hk, False, T["black"])],
           [(l2n, 24 * hk, True, T["secondary"]),
            ("   " + l2e, 20 * hk, False, T["dgrey"], True)]],
          align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE, space=1.3)

    # 2. TITLE
    s = D.slide(); D.corners(s); D.logo(s)
    D.rect(s, 0, EMU_H - Inches(2.0), EMU_W, Inches(2.0), T["primary"])
    D.rect(s, 0, EMU_H - Inches(2.0), EMU_W, Inches(0.28), T["accent"])
    D.outline(s, Inches(2.4), Inches(2.35), Inches(8.5), Inches(2.4), T["primary"], 3)
    tk = D.fit_scale([(len(title_en), 30), (len(title_native), 30)],
                     Inches(8.3), Inches(2.35), ls=1.1, floor=0.5)
    D.txt(s, Inches(2.5), Inches(2.4), Inches(8.3), Inches(2.35),
          [[(title_en, 30 * tk, True, T["black"])], [("", 8, False, T["black"])],
           [(title_native, 30 * tk, True, T["primary"])]],
          align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE, space=1.1)
    D.txt(s, 0, EMU_H - Inches(1.5), EMU_W, Inches(1.0),
          [[(f"Sub-Module {subnum}", 16, True, T["white"])]],
          align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE)

    # 3. DID YOU KNOW
    dyk = lesson.get("did_you_know", "")
    s = D.slide(); D.corners(s); D.header(s, "Did You Know?")
    D.outline(s, Inches(1.6), Inches(2.4), Inches(10.1), Inches(2.6), T["accent"], 3)
    D.txt(s, Inches(2.0), Inches(2.4), Inches(9.3), Inches(2.6),
          [[(dyk, D.fit(dyk, Inches(9.3), Inches(2.6), 22, ls=1.25), False, T["black"])]],
          align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE, space=1.25)

    # 4. HAVE YOU WONDERED
    if lesson.get("wondered"):
        D.banner(lesson["wondered"], 28)

    # 5. TABLE OF CONTENTS
    s = D.slide(); D.header(s, "Table of Contents")
    toc = [["Topics", "Section"],
           ["Learning Objectives & Agenda", "Start"],
           ["Verbs & Grammar", "Grammar"],
           ["Greetings & Introductions", "Speaking"],
           ["Polite Words & Farewells", "Speaking"],
           ["Questions & Answers", "Practice"],
           ["Activity, Challenge & Summary", "Practice"]]
    D.table(s, toc, Inches(2.2), Inches(1.7), Inches(8.9), Inches(4.6))

    # 6. LEARNING OBJECTIVES
    s = D.slide(); D.corners(s); D.header(s, "Learning Objectives")
    D.txt(s, Inches(1.6), Inches(1.7), Inches(10), Inches(0.6),
          [[("By the end of this sub-module, participants will be able to:", 18, False, T["black"])]])
    D.bullets(s, Inches(2.0), Inches(2.6), Inches(9.4), Inches(3.4),
              [str(o) for o in (lesson.get("objectives") or [])[:5]], size=19)

    # 7. AGENDA
    s = D.slide(); D.corners(s); D.header(s, "Training Agenda")
    D.bullets(s, Inches(2.2), Inches(2.1), Inches(9.0), Inches(3.4),
              [str(a) for a in (lesson.get("agenda") or [])[:5]],
              size=20, boxcolor=T["secondary"], mark="❖")

    # 8. EXPECTATIONS
    exp = lesson.get("expectations") or {}
    s = D.slide(); D.corners(s); D.header(s, "Expectations")
    D.outline(s, Inches(1.4), Inches(2.0), Inches(5.0), Inches(3.2), T["primary"], 2)
    D.outline(s, Inches(6.9), Inches(2.0), Inches(5.0), Inches(3.2), T["secondary"], 2)
    dos = [str(d) for d in (exp.get("do") or [])[:3]]
    donts = [str(d) for d in (exp.get("dont") or [])[:3]]
    ek = D.fit_scale([(len(d) + 3, 18) for d in dos + donts], Inches(4.6), Inches(2.8), ls=1.3)
    D.txt(s, Inches(1.6), Inches(2.2), Inches(4.6), Inches(2.8),
          [[("✅  " + d, 18 * ek, True, T["black"])] for d in dos],
          anchor=MSO_ANCHOR.MIDDLE, space=1.3)
    D.txt(s, Inches(7.1), Inches(2.2), Inches(4.6), Inches(2.8),
          [[("❌  " + d, 18 * ek, True, T["black"])] for d in donts],
          anchor=MSO_ANCHOR.MIDDLE, space=1.3)

    # 9. VERBS (divider + content)
    D.divider("Verbs")
    D.bullet_slides("Key Verbs",
                    [(h, "  – " + g if g else "") for h, g in _pairs(lesson.get("verbs"))],
                    x=Inches(2.2), y=Inches(2.6), w=Inches(9.0), h=Inches(3.4), size=18,
                    lead="The key verbs of this lesson:", lead_color=T["black"])

    # 10. GRAMMAR (conjugation table)
    gt = _norm_table((lesson.get("grammar") or {}).get("table"))
    if gt:
        s = D.slide(); D.corners(s); D.header(s, "Grammar")
        note = (lesson.get("grammar") or {}).get("note", "")
        ty = Inches(2.4)
        if note:
            # shrink a long note and push the table down so they never collide
            nsz = 15 if len(note) <= 95 else 13 if len(note) <= 170 else 11
            nh = Inches(0.55) if len(note) <= 95 else Inches(0.95)
            D.txt(s, Inches(1.4), Inches(1.5), Inches(10.4), nh,
                  [[(note, nsz, False, T["black"])]])
            if len(note) > 95:
                ty = Inches(2.8)
        D.table(s, gt, Inches(1.9), ty, Inches(9.5), Inches(3.3))

    # 11-15. PHRASE SLIDES (greetings, introductions, asking name, politeness, farewells)
    phrase_slides = [
        ("Greetings", "greetings", "Start with a greeting!", T["primary"]),
        ("Introductions", "introductions", "Introduce yourself:", T["secondary"]),
        ("Asking a Name", "asking_name", "To ask someone their name:", T["primary"]),
        ("Please & Thank You", "politeness", "Be polite:", T["accent"]),
        ("Farewells", "farewells", "End the conversation politely!", T["secondary"]),
    ]
    for header, key, lead, col in phrase_slides:
        items = _pairs(lesson.get(key))
        if not items:
            continue
        D.bullet_slides(header,
                        [(h, "  – " + g if g else "") for h, g in items],
                        x=Inches(2.2), y=Inches(2.4), w=Inches(9.0), h=Inches(3.6),
                        size=18, boxcolor=col, space=1.05, lead=lead, lead_color=col)

    # 16. Q&A TABLE
    qt = _norm_table(lesson.get("qa_table"))
    if qt:
        s = D.slide(); D.corners(s); D.logo(s)
        D.outline(s, Inches(3.87), Inches(0.5), Inches(5.6), Inches(0.95), T["primary"], 2.5,
                  MSO_SHAPE.ROUNDED_RECTANGLE)
        D.txt(s, Inches(3.87), Inches(0.5), Inches(5.6), Inches(0.95),
              [[("Questions & Answers", 24, True, T["primary"])]],
              align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE)
        D.table(s, qt, Inches(1.9), Inches(1.9), Inches(9.5), Inches(4.4))

    # 17. ANSWERS
    if lesson.get("answers"):
        D.bullet_slides("Sample Answers", [str(a) for a in lesson["answers"]],
                        x=Inches(2.2), y=Inches(1.9), w=Inches(9.0), h=Inches(4.3),
                        size=18, space=1.2, header_color=T["primary"])

    # 17b. LEVEL-SCALED DEEPER SLIDES (only present at higher levels)
    dlg = lesson.get("dialogue")
    lines = dlg.get("lines") or dlg.get("turns") if isinstance(dlg, dict) else (dlg if isinstance(dlg, list) else None)
    if lines:
        title = (dlg.get("title") if isinstance(dlg, dict) else None) or _EXTRA_LABELS["dialogue"]
        D.dialogue_slides(title, lines, box_color=T["secondary"])

    for key, col in [("register", T["secondary"]), ("idioms", T["primary"]),
                     ("regional", T["accent"]), ("mistakes", T["secondary"])]:
        items = _pairs(lesson.get(key))
        if not items:
            continue
        D.bullet_slides(_EXTRA_LABELS[key],
                        [(h, "  – " + g if g else "") for h, g in items],
                        x=Inches(2.0), y=Inches(2.2), w=Inches(9.4), h=Inches(3.9),
                        size=16, boxcolor=col, space=1.1)

    # 18. ACTIVITY
    act = lesson.get("activity") or {}
    if act:
        s = D.slide(); D.corners(s); D.header(s, "Activity", T["primary"])
        D.txt(s, Inches(1.7), Inches(1.28), Inches(9.93), Inches(0.5),
              [[(act.get("name", ""), 20, True, T["dgrey"], True)]], align=PP_ALIGN.CENTER)
        D.txt(s, Inches(1.5), Inches(1.95), Inches(10.3), Inches(0.7),
              [[(act.get("instructions", ""), 17, False, T["black"])]], align=PP_ALIGN.CENTER)
        D.bullets(s, Inches(2.6), Inches(2.85), Inches(9.0), Inches(2.5),
                  [(h, "  " + g if g else "") for h, g in _pairs(act.get("prompts"))[:5]],
                  size=18, boxcolor=T["secondary"], box=False, space=1.3)
        if act.get("footer"):
            D.txt(s, Inches(1.6), Inches(5.55), Inches(10.1), Inches(1.0),
                  [[(act["footer"], 16, True, T["dgrey"], True)]], align=PP_ALIGN.CENTER)

    # 19. FACTS
    if lesson.get("facts"):
        s = D.slide(); D.corners(s); D.logo(s)
        D.outline(s, Inches(4.2), Inches(1.0), Inches(4.9), Inches(1.0), T["black"], 2,
                  MSO_SHAPE.ROUNDED_RECTANGLE)
        D.txt(s, Inches(4.2), Inches(1.0), Inches(4.9), Inches(1.0),
              [[("Facts", 30, True, T["black"])]], align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE)
        D.outline(s, Inches(1.6), Inches(2.6), Inches(10.1), Inches(2.2), T["primary"], 2)
        D.txt(s, Inches(2.0), Inches(2.6), Inches(9.3), Inches(2.2),
              [[(lesson["facts"], D.fit(lesson["facts"], Inches(9.3), Inches(2.2), 20, ls=1.2), False, T["black"])]],
              align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE, space=1.2)

    # 20. CHALLENGE
    if lesson.get("challenge"):
        s = D.slide(); D.corners(s); D.logo(s)
        D.outline(s, Inches(4.0), Inches(1.0), Inches(5.3), Inches(1.0), T["primary"], 2.5,
                  MSO_SHAPE.ROUNDED_RECTANGLE)
        D.txt(s, Inches(4.0), Inches(1.0), Inches(5.3), Inches(1.0),
              [[("Challenge", 30, True, T["primary"])]],
              align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE)
        D.outline(s, Inches(1.6), Inches(2.6), Inches(10.1), Inches(2.3), T["black"], 1.5)
        D.txt(s, Inches(2.0), Inches(2.6), Inches(9.3), Inches(2.3),
              [[(lesson["challenge"], D.fit(lesson["challenge"], Inches(9.3), Inches(2.3), 22, ls=1.25), False, T["black"])]],
              align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE, space=1.25)

    # 21. SUMMARY
    if lesson.get("summary"):
        s = D.slide(); D.corners(s); D.logo(s)
        D.outline(s, Inches(4.2), Inches(0.9), Inches(4.9), Inches(1.0), T["primary"], 2.5,
                  MSO_SHAPE.ROUNDED_RECTANGLE)
        D.txt(s, Inches(4.2), Inches(0.9), Inches(4.9), Inches(1.0),
              [[("Summary", 30, True, T["primary"])]],
              align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE)
        D.bullets(s, Inches(2.2), Inches(2.4), Inches(9.0), Inches(3.6),
                  [(h, g) for h, g in _pairs(lesson.get("summary"))], size=18, space=1.2)

    # 22. THANK YOU
    s = D.slide(); D.corners(s); D.logo(s)
    D.rect(s, 0, EMU_H - Inches(1.4), EMU_W, Inches(1.4), T["primary"])
    D.rect(s, 0, EMU_H - Inches(1.4), EMU_W, Inches(0.22), T["accent"])
    D.txt(s, Inches(1.5), Inches(2.6), Inches(10.3), Inches(1.6),
          [[(lesson.get("thankyou", "Thank You!"), 48, True, T["primary"])]],
          align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE)

    os.makedirs(outdir, exist_ok=True)
    pptx = os.path.join(outdir, basename + ".pptx")
    pdf = os.path.join(outdir, basename + ".pdf")
    D.prs.save(pptx)
    subprocess.run(["libreoffice", "--headless", "--convert-to", "pdf",
                    "--outdir", outdir, pptx],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    produced = os.path.join(outdir, os.path.splitext(os.path.basename(pptx))[0] + ".pdf")
    if produced != pdf and os.path.exists(produced):
        os.replace(produced, pdf)
    return pptx, pdf, len(D.prs.slides._sldIdLst)
