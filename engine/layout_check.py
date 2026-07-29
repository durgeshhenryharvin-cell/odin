"""Odin v2 — deterministic GEOMETRY gate for rendered decks.

schema.validate() checks a deck's CONTENT — that the fields exist and are the
right shape. Nothing has ever checked its LAYOUT, and that gap is exactly how
overflowing slides reached a customer: the only visual check was a LibreOffice
PDF, and LibreOffice silently rescues the defect it is being asked to reveal.

The problem this catches
------------------------
A PPTX text frame may declare `<a:normAutofit/>` — "shrink the text if it does
not fit". Renderers disagree about what that means:

    LibreOffice          recomputes the shrink live, so text always appears to fit
    MS Office Online     honours the fontScale STORED in the file; absent, it
                         applies NO shrink and draws at the written size

So a deck can look perfect in Odin's own PDF and run straight out of its box in
the CRM's viewer. This module measures what the WRITTEN size actually needs —
what the strictest renderer will draw — with no LibreOffice, no network and no
Microsoft in the loop.

How it measures
---------------
With REAL font metrics, not an average glyph width. An earlier version of this
file estimated an "average advance" of 0.55 em and was wrong by up to 2x in both
directions: citations packed with spaces and punctuation average ~0.28 em, body
prose closer to 0.45. That produced false alarms on slides that were fine, which
is as corrosive to a gate as missing a real defect.

Instead it loads Liberation Sans — metric-compatible with Arial, which is what
the engine writes — and measures each word, then simulates the wrap the renderer
will perform. Line pitch follows the same rule the engine's fit_lines uses: a
percentage line spacing applies to the full LINE BOX (≈1.2 x the point size), not
to the point size.

Usage
-----
    from layout_check import check_pptx
    report = check_pptx("deck.pptx")
    if not report["ok"]:
        for f in report["findings"][:5]:
            print(f["slide"], f["shape"], f["over_in"])

    python layout_check.py generated/decks            # sweep a folder
"""
import math
import os
import subprocess
import sys

from pptx import Presentation
from pptx.util import Emu

# A percentage line spacing applies to the whole LINE BOX — ascent + descent +
# leading ~= 1.2 x the point size. Treating it as 1.0 under-counts every line by
# ~20%, the single biggest source of "but it fit in the PDF" errors.
LINE_BOX = 1.2

# python-pptx's default internal text-frame padding, used when a frame sets none.
# These inches are NOT available to text.
DEF_MARGIN_X = 0.1
DEF_MARGIN_Y = 0.05

# Ignore differences below this (inches) — the wrap simulation is faithful but the
# renderer's own rounding is not reproducible to the thousandth. One line of 10pt
# text at 1.5 spacing is ~0.25in, so this stays well under "a visible extra line".
TOLERANCE = 0.12

# Below this point size text is not readable on a projected slide. Reported even
# when it technically fits: "fits" and "usable" are different claims.
READABLE_PT = 8.0

# Fallback average advance (em) if no real font can be loaded. Only used when PIL
# or the font files are missing, and flagged in the report so the caller knows the
# numbers are estimates.
FALLBACK_ADVANCE = 0.5


def _font_file(bold=False, italic=False):
    style = "Bold Italic" if (bold and italic) else "Bold" if bold else "Italic" if italic else "Regular"
    try:
        out = subprocess.run(["fc-match", "-f", "%{file}", f"Liberation Sans:style={style}"],
                             capture_output=True, text=True, timeout=10).stdout.strip()
        return out or None
    except Exception:
        return None


class _Metrics:
    """Real advance widths, cached per (bold, italic). Falls back to a flat average
    if PIL or the fonts are unavailable, and says so via `.exact`."""

    def __init__(self):
        self._cache = {}
        self.exact = True
        try:
            from PIL import ImageFont           # noqa: F401
        except Exception:
            self.exact = False

    def _font(self, bold, italic):
        key = (bold, italic)
        if key not in self._cache:
            f = None
            if self.exact:
                try:
                    from PIL import ImageFont
                    path = _font_file(bold, italic)
                    # Measured at 1000pt so getlength() returns a high-precision
                    # value; divide by 1000 to get the width in em.
                    f = ImageFont.truetype(path, 1000) if path else None
                except Exception:
                    f = None
            if f is None:
                self.exact = False
            self._cache[key] = f
        return self._cache[key]

    def width(self, text, pt, bold=False, italic=False):
        """Advance width of `text` at `pt`, in INCHES."""
        if not text:
            return 0.0
        f = self._font(bold, italic)
        if f is None:
            return len(text) * FALLBACK_ADVANCE * pt / 72.0
        return (f.getlength(text) / 1000.0) * pt / 72.0


_M = _Metrics()


def _inner(sh):
    """(inner_width, inner_height) in inches, after the frame's own margins."""
    tf = sh.text_frame
    ml = tf.margin_left.inches if tf.margin_left is not None else DEF_MARGIN_X
    mr = tf.margin_right.inches if tf.margin_right is not None else DEF_MARGIN_X
    mt = tf.margin_top.inches if tf.margin_top is not None else DEF_MARGIN_Y
    mb = tf.margin_bottom.inches if tf.margin_bottom is not None else DEF_MARGIN_Y
    return Emu(sh.width).inches - ml - mr, Emu(sh.height).inches - mt - mb


def _runs(p):
    """[(text, pt, bold, italic)] for a paragraph's runs that carry a size."""
    out = []
    for r in p.runs:
        if r.font.size is None:
            continue
        out.append((r.text, r.font.size.pt, bool(r.font.bold), bool(r.font.italic)))
    return out


def _wrapped_lines(runs, inner_w):
    """Number of lines this paragraph wraps to, simulating a greedy word wrap with
    real glyph widths. A single word wider than the box still occupies one line
    (renderers overflow it rather than break it), which is why the width check
    exists alongside this one."""
    words = []
    for text, pt, b, i in runs:
        for w in text.split(" "):
            words.append((w, pt, b, i))
    if not words:
        return 1
    lines, cur = 1, 0.0
    space = None
    for w, pt, b, i in words:
        ww = _M.width(w, pt, b, i)
        sw = _M.width(" ", pt, b, i)
        add = ww if cur == 0 else sw + ww
        if cur + add <= inner_w or cur == 0:
            cur += add
        else:
            lines += 1
            cur = ww
    return lines


def needed_height(tf, inner_w):
    """Height (inches) the text needs at its WRITTEN size."""
    total = 0.0
    for p in tf.paragraphs:
        runs = _runs(p)
        if not runs:
            continue
        pt = max(r[1] for r in runs)
        ls = p.line_spacing if isinstance(p.line_spacing, (int, float)) else 1.0
        total += _wrapped_lines(runs, inner_w) * (ls * LINE_BOX * pt / 72.0)
        sb = p.space_before.pt if p.space_before is not None else 0.0
        sa = p.space_after.pt if p.space_after is not None else 0.0
        total += (sb + sa) / 72.0
    return total


def needed_width(tf):
    """Width (inches) of the widest paragraph drawn as ONE unwrapped line — the
    meaningful check for a frame with word_wrap off, which cannot grow taller and
    runs off the side instead."""
    widest = 0.0
    for p in tf.paragraphs:
        runs = _runs(p)
        if not runs:
            continue
        widest = max(widest, sum(_M.width(t, pt, b, i) for t, pt, b, i in runs))
    return widest


def check_pptx(path, tolerance=TOLERANCE, readable_pt=READABLE_PT):
    """Measure every text frame in a rendered deck.

    Returns {ok, path, slides, exact_metrics, findings[], counts{}}. A finding has
    slide / shape / kind / needed_in / available_in / over_in / size_pt / text.
    `ok` is True when nothing overflows; unreadable-but-fitting text is reported
    separately (kind="small") and does not clear `ok` by itself."""
    prs = Presentation(path)
    findings = []
    for idx, slide in enumerate(prs.slides, 1):
        for sh in slide.shapes:
            if not sh.has_text_frame:
                continue
            tf = sh.text_frame
            if not tf.text.strip():
                continue
            iw, ih = _inner(sh)
            if iw <= 0 or ih <= 0:
                continue
            sizes = [r[1] for p in tf.paragraphs for r in _runs(p)]
            smallest = min(sizes) if sizes else None

            if tf.word_wrap is False:
                need, avail, kind = needed_width(tf), iw, "width"
            else:
                need, avail, kind = needed_height(tf, iw), ih, "height"
            over = need - avail

            if over > tolerance:
                findings.append({"slide": idx, "shape": sh.name, "kind": kind,
                                 "needed_in": round(need, 2), "available_in": round(avail, 2),
                                 "over_in": round(over, 2), "size_pt": smallest,
                                 "text": tf.text.strip()[:70]})
            elif smallest is not None and smallest < readable_pt:
                findings.append({"slide": idx, "shape": sh.name, "kind": "small",
                                 "needed_in": round(need, 2), "available_in": round(avail, 2),
                                 "over_in": 0.0, "size_pt": smallest,
                                 "text": tf.text.strip()[:70]})

    overflow = [f for f in findings if f["kind"] in ("height", "width")]
    return {"ok": not overflow, "path": path, "slides": len(prs.slides),
            "exact_metrics": _M.exact,
            "findings": sorted(findings, key=lambda f: -f["over_in"]),
            "counts": {"overflow": len(overflow),
                       "severe": len([f for f in overflow if f["over_in"] > 1.0]),
                       "small": len([f for f in findings if f["kind"] == "small"]),
                       "slides_affected": len({f["slide"] for f in overflow})}}


def _main(argv):
    paths = []
    for a in argv:
        if os.path.isdir(a):
            paths += [os.path.join(a, f) for f in sorted(os.listdir(a)) if f.endswith(".pptx")]
        else:
            paths.append(a)
    if not paths:
        print("usage: layout_check.py <deck.pptx | folder> ...")
        return 2

    tot = {"overflow": 0, "severe": 0, "small": 0}
    bad = 0
    for p in paths:
        try:
            r = check_pptx(p)
        except Exception as e:                    # a corrupt file must not stop the sweep
            print(f"ERROR {os.path.basename(p)}: {e}")
            continue
        for k in tot:
            tot[k] += r["counts"][k]
        if not r["ok"]:
            bad += 1
            c = r["counts"]
            w = [f for f in r["findings"] if f["kind"] != "small"][:1]
            hint = f"  worst slide {w[0]['slide']} +{w[0]['over_in']}in" if w else ""
            print(f"FAIL {os.path.basename(p)[:50]:<50} {c['overflow']:>4} over "
                  f"({c['severe']} severe) on {c['slides_affected']}/{r['slides']} slides{hint}")
    print(f"\ndecks {len(paths)} | failing {bad} | overflowing frames {tot['overflow']} "
          f"(severe {tot['severe']}) | unreadable {tot['small']} | exact metrics: {_M.exact}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
