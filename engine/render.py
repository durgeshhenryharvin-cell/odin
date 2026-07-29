"""Odin v2 — pluggable-template renderer.

Turns a validated content-JSON *deck* into a formatted PPTX + PDF by driving a
selectable format ENGINE from the template library (engine/templates/). Each
engine is a self-contained slide format; the SAME deck content renders in any of
them, and the user picks one per course from the frontend dropdown. The default
is "test_theme" — the Swiss IMR house style (the gold Module 2.1 look).

The deck's slide COUNT flexes with its content (more sections / more content
slides per section → a longer deck) while the slide FORMAT is whatever engine was
chosen. Any content slide with a missing or invalid image degrades gracefully to
the clinical-pearl layout, so a render never crashes on an absent asset.

Usage:
    from render import render_deck
    pptx, pdf, pages = render_deck(deck, outdir, images_dir=..., engine="test_theme")
"""
import json
import os

# The pluggable engine library. render_deck loads the chosen engine per deck; the
# heavy import happens lazily inside the registry, cached after first use.
from templates import load_engine, default_engine_id


def _slug(text: str) -> str:
    keep = "".join(c if c.isalnum() else "_" for c in str(text))
    return "_".join(p for p in keep.split("_") if p) or "deck"


def _join_runs(lead: str, bold: str, tail: str) -> tuple:
    """Insert a space at a run seam that has none, so adjacent runs don't collide
    ("Berlin" + "over a century" → "Berlin over a century").

    Only acts when the left run ends with a word character AND the right run starts
    with one — so a seam that is already spaced, or where the next run opens with
    punctuation (", using…") is left exactly as authored."""
    # The space (if needed) is prepended to the RIGHT run so the bold run keeps its
    # own colour/weight and only gains a leading space.
    if lead and bold and lead[-1].isalnum() and bold[0].isalnum():
        bold = " " + bold
    if bold and tail and bold[-1].isalnum() and tail[0].isalnum():
        tail = " " + tail
    elif not bold and lead and tail and lead[-1].isalnum() and tail[0].isalnum():
        tail = " " + tail           # bold empty → guard the lead|tail seam directly
    return lead, bold, tail


# python-pptx (via Pillow) only embeds these formats. Anything else — most often
# an MPO (a JPEG variant some cameras emit; it passes the image/jpeg MIME filter
# during harvesting) — makes add_picture raise and, before this guard, crashed the
# WHOLE deck render. We normalise any other format to PNG so the image is kept.
_PPTX_OK_FORMATS = {"BMP", "GIF", "JPEG", "PNG", "TIFF", "WMF"}


def _embeddable(buf):
    """Return a BytesIO in a python-pptx-embeddable format, converting odd formats
    (e.g. MPO, WEBP) to PNG. Returns None if the bytes aren't a usable image."""
    import io
    try:
        from PIL import Image
    except Exception:
        return buf  # Pillow missing — hand bytes through unchanged (legacy behaviour)
    try:
        buf.seek(0)
        im = Image.open(buf)
        fmt = (im.format or "").upper()
        if fmt in _PPTX_OK_FORMATS:
            buf.seek(0)
            return buf
        # unsupported (MPO/WEBP/…): re-encode the first frame as PNG
        im = im.convert("RGB")
        out = io.BytesIO()
        im.save(out, format="PNG")
        out.seek(0)
        return out
    except Exception:
        return None  # corrupt/undecodable → skip → pearl layout


def _valid_image(image, images_dir, E):
    """Return a BytesIO buffer for a real, embeddable image, else None.

    `image` may be a bare filename (looked up in the engine's image bank) or an
    absolute path. Mirrors the gold scripts: only embed images >=3 KB, otherwise
    fall back to the diagram/pearl layout. The buffer is normalised to a
    python-pptx-embeddable format so an odd format (e.g. MPO) never crashes render.
    """
    if not image:
        return None
    # absolute path → load directly; bare name → engine image bank (E.IMG_DIR)
    if os.path.isabs(image):
        if os.path.exists(image) and os.path.getsize(image) >= 3000:
            import io
            buf = io.BytesIO(open(image, "rb").read())
            buf.seek(0)
            return _embeddable(buf)
        return None
    buf = E.real_img(image)  # resolves against E.IMG_DIR, size-checked
    return _embeddable(buf) if buf is not None else None


def _content_slide(prs, slide, images_dir, E):
    """One section content slide: image layout when a real asset exists, else the
    clinical-pearl layout. Both are engine-locked; the choice is purely data-driven.
    """
    title = slide["title"]
    bullets = slide.get("bullets", [])
    src = slide.get("src", "")
    img = _valid_image(slide.get("image"), images_dir, E)
    if img is not None:
        # Gold standard: the footer carries the slide citation AND the image
        # credit/license (e.g. "… · Image: … Wikimedia Commons · educational use").
        credit = slide.get("image_credit", "")
        footer = f"{src}  ·  {credit}" if credit else src
        try:
            E.s_ci(prs, title, bullets, footer, img)
            return
        except Exception:
            # A single unembeddable image must never crash the whole deck — fall
            # through to the pearl layout for THIS slide only.
            pass
    pearl = slide.get("pearl") or {}
    E.s_cp(prs, title, bullets, src,
           pearl.get("head", "Clinical Pearl"),
           pearl.get("body", ""),
           pearl.get("src", ""))


def _as_toc_pairs(toc):
    """Coerce a deck's `toc` into a clean list of (name, desc) pairs, tolerating a
    stringified-JSON toc (e.g. '["A","B"]' — which would otherwise be iterated
    character-by-character), a list of plain strings, or a list of dicts/lists. A
    toc that can't be understood becomes empty — the deck still renders, it just
    has no table-of-contents slide instead of crashing."""
    if isinstance(toc, str):
        try:
            toc = json.loads(toc)
        except Exception:
            return []
    if not isinstance(toc, (list, tuple)):
        return []
    pairs = []
    for x in toc:
        if isinstance(x, (list, tuple)):
            name = str(x[0]) if len(x) else ""
            desc = str(x[1]) if len(x) > 1 else ""
        elif isinstance(x, dict):
            name = str(x.get("name") or x.get("title") or "")
            desc = str(x.get("desc") or x.get("description") or "")
        elif isinstance(x, str):
            name, desc = x, ""
        else:
            continue
        if name:
            pairs.append((name, desc))
    return pairs


def _normalize_deck(deck: dict) -> dict:
    """Make a deck safe to render no matter which generator produced it.

    Different pipelines emit slightly different shapes — e.g. sections keyed by
    `title`/`subtitle` instead of `name`, or a `toc` serialized as a string. The
    renderer needs a handful of fields to exist (`subnum`, `title`, each section's
    `name`, each slide's `title`, a list-shaped `toc`); here we fill them in from
    the closest available value, turning a hard KeyError/type crash into a rendered
    slide. Mutates and returns `deck`. Idempotent and safe on already-valid decks."""
    deck["subnum"] = str(deck.get("subnum") or deck.get("submodule_num") or "")
    deck["title"] = str(deck.get("title") or deck.get("submodule_title") or "Untitled")
    deck["toc"] = _as_toc_pairs(deck.get("toc"))
    clean_secs = []
    for i, sec in enumerate(deck.get("sections") or [], start=1):
        if not isinstance(sec, dict):
            continue                                   # drop a stray non-dict section
        if not sec.get("name"):                        # new pipeline uses title/subtitle
            sec["name"] = sec.get("title") or f"Section {i}"
        if not isinstance(sec.get("topics"), str):
            sec["topics"] = ""
        slides = [sl for sl in (sec.get("slides") or []) if isinstance(sl, dict)]
        for sl in slides:
            sl.setdefault("title", "")                 # _content_slide needs slide["title"]
        sec["slides"] = slides
        clean_secs.append(sec)
    deck["sections"] = clean_secs
    return deck


def render_deck(deck: dict, outdir: str, images_dir: str | None = None,
                engine: str | None = None):
    """Render a content-JSON deck to PPTX + PDF using the chosen template engine.

    `engine` names the format (falls back to deck["engine"], then the default
    "test_theme"). Returns (pptx_path, pdf_path, page_count). Raises on a hard
    render failure.
    """
    os.makedirs(outdir, exist_ok=True)
    engine_id = engine or deck.get("engine") or default_engine_id()
    E = load_engine(engine_id)

    # Language decks are a DIFFERENT format — a fixed ~22-slide communicative lesson
    # with grammar / Q&A tables, not the medical section flow. Delegate to the
    # dedicated lesson renderer (themed from this engine's palette + school branding)
    # BEFORE the medical normalizer, which assumes the section-based shape.
    if deck.get("format") == "lang_lesson" or deck.get("domain") == "language":
        import lang_lesson
        sub_no = deck.get("submodule_num") or deck.get("subnum", "")
        # Prefer the short English title; a curriculum sub-module title can be a
        # long run-on. Clamp the slug so the filename never becomes unwieldy.
        sub_name = deck.get("title_en") or deck.get("submodule_title") or "lesson"
        base = f"Sub-Module_{sub_no}_{_slug(sub_name)[:60].rstrip('_')}"
        return lang_lesson.render_lesson(deck, E, outdir, base)

    # Normalize FIRST so a deck from any generator (missing section `name`, a
    # string-encoded `toc`, etc.) renders instead of crashing at a bracket access.
    deck = _normalize_deck(deck)
    default_fellowship = getattr(E, "FELLOWSHIP", "")  # per-engine banner default
    if images_dir:
        E.IMG_DIR = images_dir  # point the engine's image bank at this run's assets
    # Per-deck course banner on the title + thank-you slides (falls back to the
    # engine default so ultrasound gold decks are unaffected).
    E.FELLOWSHIP = deck.get("fellowship") or default_fellowship

    prs = E.new_prs()

    # ── Front matter (order matches the gold decks: the "THE REALITY" open hook
    #    opens the deck as a cold open BEFORE the title, then title → objectives →
    #    agenda → expectations → benefits → TOC → sections). ──────────────────
    oh = deck.get("open_hook")
    if oh:
        # The hook body is three runs rendered back-to-back (lead + bold + tail).
        # The model sometimes omits the space where a run meets the next, giving
        # "…in Berlinover a century…". Re-join them with a single space wherever the
        # seam has none and the next run doesn't open with punctuation — done here so
        # every template (all call s_open_hook the same way) gets the fix at once.
        lead, bold, tail = _join_runs(oh.get("body_lead", ""), oh.get("body_bold", ""),
                                      oh.get("body_tail", ""))
        E.s_open_hook(prs, oh.get("bignum", ""), oh.get("headline", ""),
                      lead, bold, tail, oh.get("src", ""),
                      kicker=oh.get("kicker", "THE REALITY"))

    E.s_title(prs, deck["subnum"], deck["title"], deck.get("subtitle", ""))

    if deck.get("objectives"):
        E.s_objectives(prs, deck["objectives"])
    if deck.get("agenda"):
        E.s_agenda(prs, deck["agenda"])
    if deck.get("expectations"):
        ex = deck["expectations"]
        E.s_expectations(prs, ex.get("dont", []), ex.get("do", []))

    ben = deck.get("benefits")
    if ben:
        E.s_benefits_split(prs, ben.get("personal", []), ben.get("professional", []))

    toc = deck.get("toc", [])   # already normalized to (name, desc) pairs by _normalize_deck
    if toc:
        E.s_toc(prs, toc)

    # ── Sections (variable count; each in the locked gold sequence) ─────────
    sections = deck.get("sections", [])
    total = len(sections)
    for i, sec in enumerate(sections, start=1):
        num = sec.get("num", i)
        E.s_sec_intro(prs, sec["name"], sec.get("topics", ""), num, total)
        E.s_sec_obj_exp(prs, num, sec["name"],
                        sec.get("objectives", []), sec.get("expectations", []))
        for slide in sec.get("slides", []):
            _content_slide(prs, slide, images_dir, E)
        ce = sec.get("clinical_example")
        if ce:
            E.s_clinical_example(prs, num, ce.get("history", ""), ce.get("findings", ""),
                                 ce.get("diagnosis", ""), ce.get("outcome", ""),
                                 ce.get("source", ""))
        kf = sec.get("key_fact")
        if kf:
            E.s_key_fact(prs, num, kf.get("fact", ""), kf.get("explanation", ""),
                         kf.get("source", ""))
        an = sec.get("analogy")
        if an:
            E.s_analogy(prs, num, an.get("topic", ""), an.get("analogy_text", ""),
                        an.get("medical_text", ""))

    # ── Closing — match the gold (Module 2.1 / 3.x): s_close_exaggerate, NO
    #    DEFEATS slide. defeats stays OPTIONAL and is omitted by default. ──────
    df = deck.get("defeats")
    if df and df.get("items"):
        E.s_defeats(prs, df["items"], df.get("src", ""))
    cl = deck.get("close")
    if cl:
        if cl.get("body") is not None or cl.get("punch") is not None:
            # Gold close: "WHY THIS MATTERS" vision statement + a bold climax line.
            palette = [E.C_DKBL, E.C_RED, E.C_BLUE, E.C_TEAL, E.C_ORAN]
            punch = cl.get("punch") or [cl.get("e", "")]
            # separate the coloured climax phrases so they don't run together
            # ("…diagnosis. Systems…" not "…diagnosis.Systems…")
            punch_runs = [((t if i == len(punch) - 1 else t.rstrip() + "  "),
                           palette[i % len(palette)]) for i, t in enumerate(punch)]
            E.s_close_exaggerate(prs, cl.get("body", ""), punch_runs, cl.get("src", ""))
        else:  # back-compat: explicit C-L-O-S-E five-point close
            E.s_close(prs, cl.get("c", ""), cl.get("l", ""), cl.get("o", ""),
                      cl.get("s", ""), cl.get("e", ""), cl.get("src", ""))
    E.s_thankyou(prs, deck.get("thankyou_subtitle", deck.get("subtitle", "")))

    # ── Save + convert ─────────────────────────────────────────────────────
    # Name the file after the CURRICULUM outline (sub-module number + name) when
    # those are supplied, so the filename matches the sub-module rather than the
    # model's reworded deck title. Falls back to the deck's own subnum/title.
    sub_no = deck.get("submodule_num") or deck["subnum"]
    sub_name = deck.get("submodule_title") or deck["title"]
    base = f"Sub-Module_{sub_no}_{_slug(sub_name)[:60].rstrip('_')}"  # clamp long titles
    pptx_path = os.path.join(outdir, base + ".pptx")
    pdf_path = os.path.join(outdir, base + ".pdf")
    E.export_pdf(prs, pptx_path, pdf_path)
    _bake_autofit(pptx_path)   # make the .pptx render like the PDF in PowerPoint/CRM
    _check_layout(pptx_path)   # geometry gate — report anything that overruns its box

    pages = _pdf_pages(pdf_path)
    return pptx_path, pdf_path, pages


def _check_layout(pptx_path: str) -> None:
    """Measure the finished deck against its own boxes and report overruns.

    The gap this closes: schema.validate() checks a deck's CONTENT, and the only
    visual check was a LibreOffice PDF — which silently shrinks overflowing text, so
    it could never reveal the one defect that mattered. Decks therefore looked
    perfect in Odin and ran outside their boxes in the CRM's viewer, and nothing in
    the pipeline could tell.

    Advisory, not fatal: a rendered deck with a tight box is still a usable deck, and
    failing the render would strand work that is otherwise fine. It logs instead, so
    the problem is visible at the moment it is created rather than discovered by a
    customer. Run engine/layout_check.py over a folder for the full report, and see
    `unreadable` there for text that fits only by being too small to read — that is a
    content-length problem, fixable in the generation prompt, not in layout."""
    if os.environ.get("ODIN_LAYOUT_CHECK", "1") == "0":
        return
    try:
        from layout_check import check_pptx
        r = check_pptx(pptx_path)
        c = r["counts"]
        if not r["ok"]:
            w = [f for f in r["findings"] if f["kind"] != "small"][:1]
            where = f" worst slide {w[0]['slide']} +{w[0]['over_in']}in" if w else ""
            print(f"[layout] {os.path.basename(pptx_path)}: {c['overflow']} frame(s) "
                  f"overflow on {c['slides_affected']} slide(s){where}", flush=True)
        elif c["small"]:
            print(f"[layout] {os.path.basename(pptx_path)}: fits, but {c['small']} "
                  f"frame(s) below readable size — content is too long for the box",
                  flush=True)
    except Exception:
        pass   # a checker fault must never fail a render that already succeeded


def _bake_autofit(pptx_path: str) -> None:
    """Round-trip the PPTX through LibreOffice so its computed shrink-to-fit is
    written explicitly into the file, making PowerPoint / the CRM render it the
    same as the LibreOffice-produced PDF.

    Why: python-pptx emits a bare ``<a:normAutofit/>`` (no scale) for auto-fit
    text boxes. That tells every program only "shrink to fit" — not by how much —
    so LibreOffice (the PDF), PowerPoint, and the CRM each compute their OWN shrink
    and disagree, which is what makes decks look misaligned once they leave the PDF.
    When LibreOffice re-saves the deck it bakes the exact scale it used into each
    shape (``fontScale``/``lnSpcReduction``); PowerPoint honours an explicit scale
    instead of recomputing, so a baked deck matches the PDF everywhere.

    Best-effort: LibreOffice missing, a conversion error, or an empty output all
    leave the original (valid, un-baked) .pptx untouched — this never fails a
    render. Disable with ODIN_BAKE_AUTOFIT=0."""
    if os.environ.get("ODIN_BAKE_AUTOFIT", "1") == "0":
        return
    import shutil
    import subprocess
    import tempfile
    soffice = shutil.which("libreoffice") or shutil.which("soffice")
    if not soffice:
        return
    try:
        with tempfile.TemporaryDirectory() as td:
            subprocess.run([soffice, "--headless", "--convert-to", "pptx",
                            "--outdir", td, pptx_path],
                           check=True, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=180)
            produced = os.path.join(
                td, os.path.splitext(os.path.basename(pptx_path))[0] + ".pptx")
            if os.path.exists(produced) and os.path.getsize(produced) > 0:
                shutil.copyfile(produced, pptx_path)   # overwrite in place
    except Exception:
        pass   # keep the original .pptx; alignment baking is cosmetic, never fatal


def _pdf_pages(path):
    try:
        import subprocess
        out = subprocess.run(["pdfinfo", path], capture_output=True, text=True, timeout=30).stdout
        for line in out.splitlines():
            if line.startswith("Pages:"):
                return int(line.split(":")[1].strip())
    except Exception:
        pass
    return None


if __name__ == "__main__":
    # Smoke test: render a deck JSON passed as argv[1] into ./generated.
    import json
    import sys
    src = sys.argv[1] if len(sys.argv) > 1 else "../samples/sample_deck.json"
    deck = json.loads(open(src).read())
    outdir = sys.argv[2] if len(sys.argv) > 2 else "../generated"
    pptx, pdf, pages = render_deck(deck, outdir)
    print(json.dumps({"pptx": pptx, "pdf": pdf, "pages": pages}, indent=2))
