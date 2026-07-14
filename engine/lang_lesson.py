"""Odin v2 — language-lesson format (the "language theme folder" pipeline).

A language sub-module is NOT a medical fellowship deck wearing new colours. It is a
fixed ~22-slide COMMUNICATIVE lesson — hook → curiosity → objectives → grammar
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


# ── CEFR pitch by ISCED level (language courses think in CEFR, not fellowship) ──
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
}


def cefr_pitch(level: str) -> str:
    return _CEFR.get((level or "").strip().lower(), _CEFR["isced2"])


# ── Generation contract ─────────────────────────────────────────────────────
# Every list of "pairs" is [target-language, English gloss]. Tables are {cols, rows}.
def _shape(language: str) -> dict:
    return {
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
        "grammar": {"note": "one line explaining the conjugation (English)",
                    "table": {"cols": ["Pronoun", f"verb in {language}", "verb 2", "verb 3"],
                              "rows": [["pronoun", "form", "form", "form"]]}},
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


def lesson_prompt(subnum: str, title: str, language: str,
                  level_desc: str, curriculum: str = "") -> str:
    shape = _shape(language)
    ground = ""
    if curriculum:
        ground = ("\nGround the lesson in this curriculum excerpt where relevant:\n"
                  + curriculum[:3500])
    return (
        f"You are an expert {language} teacher and curriculum designer at a "
        f"professional language school. Write ONE complete communicative lesson for "
        f"sub-module {subnum}: \"{title}\".\n"
        f"LEVEL: {level_desc}.\n"
        f"ALL target-language content MUST be real, correct {language} WITH an English "
        f"gloss beside it. Never invent words. Fill EVERY field. Provide 4-6 items in "
        f"each of verbs, greetings, introductions, politeness, farewells; 5 grammar "
        f"table rows (a header row + 4 pronouns); 5 Q&A rows (a 'Formal/Informal' "
        f"header + 4 pairs); 4-5 answers, 4 objectives, 4 agenda items, 4 activity "
        f"prompts, 5 summary items.\n"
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
    for listk in ("greetings", "introductions", "farewells", "verbs"):
        v = lesson.get(listk)
        if v is not None and not isinstance(v, list):
            errors.append(f"{listk} is not a list")
    return {"ok": not errors, "errors": errors}


# ── Rendering ───────────────────────────────────────────────────────────────
EMU_W, EMU_H = Inches(13.333), Inches(7.5)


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
            self.outline(s, x - Inches(0.2), y - Inches(0.15), w + Inches(0.4), h, boxcolor, 2.5)
        runs = []
        for it in items:
            head, tail = it if isinstance(it, tuple) else (it, "")
            row = [(mark + "  ", size, True, boxcolor), (head, size, True, T["black"])]
            if tail:
                row.append((tail, size, False, T["black"]))
            runs.append(row)
        self.txt(s, x, y, w, h, runs, space=space, anchor=MSO_ANCHOR.MIDDLE)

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
        self.txt(s, Inches(2.2), Inches(2.4), Inches(8.9), Inches(2.7),
                 [[(text, size, True, self.T["black"])]],
                 align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE)


def _norm_table(t, minrows=2):
    """Coerce a {cols, rows} table into a list-of-rows with the header first."""
    t = t or {}
    cols = [str(c) for c in (t.get("cols") or [])]
    rows = [[str(c) for c in r] for r in (t.get("rows") or []) if isinstance(r, (list, tuple))]
    data = ([cols] if cols else []) + rows
    return data if len(data) >= minrows else None


def render_lesson(lesson: dict, E, outdir: str, basename: str):
    """Build the 22-slide lesson PPTX + PDF. Returns (pptx_path, pdf_path, pages)."""
    T = _theme(E)
    D = _Deck(T)
    subnum = lesson.get("subnum", "")
    title_en = lesson.get("title_en", "Language Lesson")
    title_native = lesson.get("title_native", title_en)

    # 1. HOOK
    hook = lesson.get("hook") or {}
    s = D.slide(); D.corners(s); D.logo(s)
    D.txt(s, Inches(1.5), Inches(2.2), Inches(10.3), Inches(1.2),
          [[(hook.get("exclaim", ""), 52, True, T["primary"])]],
          align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE)
    D.txt(s, Inches(1.5), Inches(3.7), Inches(10.3), Inches(1.8),
          [[(hook.get("line1", ""), 22, False, T["black"])],
           [(hook.get("line2_native", ""), 24, True, T["secondary"]),
            ("   " + hook.get("line2_en", ""), 20, False, T["dgrey"], True)]],
          align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE, space=1.3)

    # 2. TITLE
    s = D.slide(); D.corners(s); D.logo(s)
    D.rect(s, 0, EMU_H - Inches(2.0), EMU_W, Inches(2.0), T["primary"])
    D.rect(s, 0, EMU_H - Inches(2.0), EMU_W, Inches(0.28), T["accent"])
    D.outline(s, Inches(2.4), Inches(2.35), Inches(8.5), Inches(2.4), T["primary"], 3)
    D.txt(s, Inches(2.5), Inches(2.4), Inches(8.3), Inches(2.35),
          [[(title_en, 30, True, T["black"])], [("", 8, False, T["black"])],
           [(title_native, 30, True, T["primary"])]],
          align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE, space=1.1)
    D.txt(s, 0, EMU_H - Inches(1.5), EMU_W, Inches(1.0),
          [[(f"Sub-Module {subnum}", 16, True, T["white"])]],
          align=PP_ALIGN.CENTER, anchor=MSO_ANCHOR.MIDDLE)

    # 3. DID YOU KNOW
    s = D.slide(); D.corners(s); D.header(s, "Did You Know?")
    D.outline(s, Inches(1.6), Inches(2.4), Inches(10.1), Inches(2.6), T["accent"], 3)
    D.txt(s, Inches(2.0), Inches(2.4), Inches(9.3), Inches(2.6),
          [[(lesson.get("did_you_know", ""), 22, False, T["black"])]],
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
    D.txt(s, Inches(1.6), Inches(2.2), Inches(4.6), Inches(2.8),
          [[("✅  " + str(d), 18, True, T["black"])] for d in (exp.get("do") or [])[:3]],
          anchor=MSO_ANCHOR.MIDDLE, space=1.3)
    D.txt(s, Inches(7.1), Inches(2.2), Inches(4.6), Inches(2.8),
          [[("❌  " + str(d), 18, True, T["black"])] for d in (exp.get("dont") or [])[:3]],
          anchor=MSO_ANCHOR.MIDDLE, space=1.3)

    # 9. VERBS (divider + content)
    D.divider("Verbs")
    s = D.slide(); D.corners(s); D.header(s, "Key Verbs")
    D.txt(s, Inches(1.6), Inches(1.7), Inches(10.1), Inches(0.8),
          [[("The key verbs of this lesson:", 17, False, T["black"])]])
    D.bullets(s, Inches(2.2), Inches(2.6), Inches(9.0), Inches(3.4),
              [(h, "  – " + g if g else "") for h, g in _pairs(lesson.get("verbs"))[:6]], size=19)

    # 10. GRAMMAR (conjugation table)
    gt = _norm_table((lesson.get("grammar") or {}).get("table"))
    if gt:
        s = D.slide(); D.corners(s); D.header(s, "Grammar")
        note = (lesson.get("grammar") or {}).get("note", "")
        if note:
            D.txt(s, Inches(1.4), Inches(1.55), Inches(10.4), Inches(0.7),
                  [[(note, 16, False, T["black"])]])
        D.table(s, gt, Inches(1.9), Inches(2.4), Inches(9.5), Inches(3.6))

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
        s = D.slide(); D.corners(s); D.header(s, header)
        D.txt(s, Inches(1.7), Inches(1.55), Inches(10), Inches(0.6),
              [[(lead, 19, True, col)]], align=PP_ALIGN.CENTER)
        D.bullets(s, Inches(2.2), Inches(2.4), Inches(9.0), Inches(3.6),
                  [(h, "  – " + g if g else "") for h, g in items[:6]],
                  size=18, boxcolor=col, space=1.1)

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
        s = D.slide(); D.corners(s); D.header(s, "Sample Answers", T["primary"])
        D.bullets(s, Inches(2.2), Inches(1.9), Inches(9.0), Inches(4.3),
                  [str(a) for a in lesson["answers"][:6]], size=19, space=1.25)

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
              [[(lesson["facts"], 20, False, T["black"])]],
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
              [[(lesson["challenge"], 22, False, T["black"])]],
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
                  [(h, g) for h, g in _pairs(lesson.get("summary"))[:5]], size=18, space=1.2)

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
