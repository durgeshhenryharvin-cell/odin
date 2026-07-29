#!/usr/bin/env python3
"""
Odin template engine — "Test Theme".

A self-contained slide-format engine (same builder API as every Odin engine).
This is the Swiss IMR house style — the ORIGINAL palette kept intact, so a deck rendered with it looks exactly like the gold
SwissIMR house style (red/navy, Arial, SwissIMR logo, red footer bar).

Use it as a starting point: edit the palette constants below (and any s_* builder)
to make this theme look different. Right now it is a faithful clone, so the output
is byte-for-byte the SwissIMR look.
"""
import os, io, math, subprocess
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
import numpy as np
from pptx import Presentation
from pptx.util import Inches, Pt
from pptx.dml.color import RGBColor
from pptx.enum.text import PP_ALIGN, MSO_AUTO_SIZE, MSO_ANCHOR

# Shown in the frontend Template dropdown.
ENGINE_LABEL = "Swiss IMR"
ENGINE_DESCRIPTION = "SwissIMR house style clone — red/navy, Arial, SwissIMR logo (edit to customise)."

IMG_DIR = os.environ.get(
    "ODIN_ENGINE_IMG",
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "images"))
# Course/fellowship name shown on the title + thank-you slides. Defaults to the
# ultrasound fellowship (so existing gold decks render byte-identically); render
# callers override it per deck (e.g. E.FELLOWSHIP = "Fellowship in ...").
FELLOWSHIP = "Fellowship in Ultrasound Sonography"
# Official SwissIMR brand logo (cross + ECG-pulse + wordmark). Placed top-left on
# every slide by base_slide so ALL decks share one logo (previously each deck had
# to monkey-patch this in; Module 2.x and a few others were left with a plain text
# wordmark, which is why the logo looked different between decks).
# Repo-tracked logo so the brand mark travels with the code — works on any machine
# after a plain `git pull`. Falls back to the external image bank if that asset is
# ever removed, so this never breaks an existing checkout.
_ASSET_LOGO = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           "assets", "swissimr_logo.png")
LOGO_PATH = _ASSET_LOGO if os.path.exists(_ASSET_LOGO) else os.path.join(IMG_DIR, "swissimr_logo.png")
SW   = Inches(10.0); SH = Inches(5.625)
C_BG = RGBColor(0xEE,0xF2,0xF7); C_RED= RGBColor(0xCC,0x00,0x00)
C_BLK= RGBColor(0x00,0x00,0x00); C_WHT= RGBColor(0xFF,0xFF,0xFF)
C_GRY= RGBColor(0x55,0x55,0x55); C_DGRY=RGBColor(0x33,0x33,0x33)
C_BLUE=RGBColor(0x00,0x44,0x88); C_TEAL=RGBColor(0x00,0x77,0x66)
C_LPNK=RGBColor(0xFF,0xF0,0xF0); C_DKBL=RGBColor(0x00,0x22,0x55)
# Light teal — what C_LPNK is to C_RED, this is to C_TEAL. Used for the teal-headed
# card on the clinical-example slide so both halves are built the same way.
C_LTEA=RGBColor(0xF0,0xFA,0xF8)
C_ORAN=RGBColor(0xCC,0x55,0x00); C_LBUE=RGBColor(0xE8,0xF0,0xFF)
FONT='Arial'; LS=1.5

# Autofit is never declared. A frame that says "shrink me if I overflow" is honoured
# by LibreOffice (which recomputes the shrink live) and IGNORED by MS Office Online
# (which uses the fontScale stored in the file, and applies none when it is absent).
# That divergence is what let decks look perfect in Odin's PDF and run out of their
# boxes in the CRM's viewer. Every size below is computed to genuinely fit, and this
# alias makes the intent explicit at each call site.
NO_AUTOFIT = MSO_AUTO_SIZE.NONE

# Smallest point size body text may shrink to. Below this a slide is not readable
# when projected, so hitting the floor is a CONTENT problem (too much text for the
# box), not a layout one — engine/layout_check.py reports those separately so they
# can be fixed at generation time instead of being hidden by an illegible shrink.
BODY_FLOOR = 8.0


def trim_to_fit(text, w_emu, h_emu, pt, ls=LS, cw=0.55, lbox=1.2, pack=0.92,
                para_pt=0.0, blanks=0):
    """Shorten `text` (on a word boundary, with an ellipsis) until it fits a box
    `w_emu` x `h_emu` at `pt`. Returns the text unchanged when it already fits.

    The backstop of last resort. Sizing handles the ordinary case, but once a
    builder is at BODY_FLOOR the only remaining choices are: overflow the box,
    shrink below readability, or drop the tail. Dropping the tail is the least bad —
    it is visible (the ellipsis says so), deterministic, and confined to the excess.

    Reaching this is a CONTENT defect, not a layout one: the generator wrote more
    than the slide holds. engine/layout_check.py flags the decks it happens to so
    the fix can be made where it belongs — in the prompt's length budget."""
    w = w_emu / 914400.0
    h = h_emu / 914400.0 - para_pt / 72.0
    if h <= 0 or not text:
        return text
    cpl = max(1, int((w * 72.0) / (cw * pt) * pack))
    max_lines = int((h * 0.97) / (ls * lbox * pt / 72.0)) - blanks
    if max_lines < 1:
        return text
    budget = cpl * max_lines
    if len(text) <= budget:
        return text
    cut = text[:max(1, budget - 1)]
    sp = cut.rfind(" ")
    return (cut[:sp] if sp > budget * 0.6 else cut).rstrip(" ,;:-") + "…"
MAR_X=Inches(0.45); CONT_W=SW-2*MAR_X; TITLE_Y=Inches(0.95); TITLE_H=Inches(0.52)
CONT_Y=Inches(1.55); FOOT_Y=SH-Inches(0.27)
L_W=Inches(5.15); R_X=MAR_X+L_W+Inches(0.18); R_W=SW-R_X-MAR_X; R_H=Inches(3.05)
BULL_H=Inches(3.12); SRC_Y=SH-Inches(0.52)

# ─── helpers ──────────────────────────────────────────────────────────────────
def new_prs():
    p=Presentation(); p.slide_width=SW; p.slide_height=SH; return p

def rset(rn,txt,sz,bold=False,italic=False,col=None):
    rn.text=txt; rn.font.name=FONT; rn.font.size=Pt(sz)
    rn.font.bold=bold; rn.font.italic=italic
    if col: rn.font.color.rgb=col

def pfmt(p,align=PP_ALIGN.LEFT,ls=LS,sb=2,sa=2):
    p.alignment=align; p.line_spacing=ls; p.space_before=Pt(sb); p.space_after=Pt(sa)

def fig2buf(fig):
    buf=io.BytesIO()
    fig.savefig(buf,format='png',dpi=150,bbox_inches='tight',facecolor='white',edgecolor='none')
    buf.seek(0); plt.close(fig); return buf

def fit_font(nchars, w_emu, h_emu, ls=LS, design=15, floor=9, k=11000):
    """Return a font size (pt) that lets `nchars` characters fit inside a box of
    width/height `w_emu`x`h_emu` (EMU) at line-spacing `ls`, never larger than
    `design` and never smaller than `floor`.

    LibreOffice's headless PPTX→PDF export ignores python-pptx's
    MSO_AUTO_SIZE.TEXT_TO_FIT_SHAPE, so long text silently overflows / is cropped.
    This computes an explicit shrink instead. `k` is calibrated so typical
    already-fitting content stays at its design size (no visual regression) and
    only genuinely over-long content is reduced."""
    if nchars <= 0:
        return design
    w = w_emu / 914400.0; h = h_emu / 914400.0          # EMU → inches
    # 0.93 safety margin: the area estimate is optimistic at the boundary (whole
    # wrapped lines round up), so shave a hair to guarantee long content fits.
    # Only bites when content is long enough to shrink (short content stays at
    # `design`, so existing/gold decks are unchanged).
    s = math.sqrt(k * w * h / (ls * nchars)) * 0.93
    return round(max(floor, min(design, s)), 1)

def fit_lines(nchars, w_emu, h_emu, design=15, floor=9, ls=LS, cw=0.55,
              lbox=1.2, blanks=0, para_pt=0.0, pack=0.92):
    """Largest font size (pt) at which `nchars` characters wrap to whole lines
    that actually FIT a box `w_emu` wide × `h_emu` tall.

    Unlike fit_font (which estimates by AREA and is too optimistic for short,
    wide boxes — e.g. a one-line headline gap), this counts discrete wrapped
    lines, so text can never spill past the box onto the bar/citation below it.
    `cw` is the average glyph advance as a fraction of the point size (Arial≈0.52).

    Four corrections. `lbox` and `pack` default to the TRUTHFUL values — they were
    briefly optional, which meant the optimistic estimate stayed the default and
    every builder but one kept overflowing. Text that does not fit is not a
    trade-off worth defaulting to:

      `lbox`    A percentage line spacing is applied by renderers to the whole LINE
                BOX — ascent + descent + leading, ≈1.2 × the point size — not to the
                point size itself. So real pitch is ls × lbox × size; assuming 1.0
                under-estimates every line by ~20%.
                (Measured: 12pt at ls=1.5 renders a 21.6pt pitch, not 18pt.)
      `blanks`  Separator paragraphs that consume a full line but contribute no
                characters, so `nchars` alone never accounts for them.
      `para_pt` Total space_before + space_after across all paragraphs, in points —
                vertical space the line count does not see.
      `pack`    Fraction of a line's theoretical character capacity that real text
                achieves. Words wrap whole, so a line breaks BEFORE the last word
                that would not fit and the line ends short. 1.0 assumes perfect
                packing and is optimistic by roughly a line per paragraph; 0.92
                matches measured Arial prose.

    Verify the result with engine/layout_check.py, which measures a rendered deck
    with REAL font metrics and fails anything that overruns its box."""
    if nchars <= 0:
        return design
    w = w_emu / 914400.0; h = h_emu / 914400.0          # EMU → inches
    h -= para_pt / 72.0                                  # paragraph spacing eats height
    if h <= 0:
        return floor
    s = design
    while s > floor:
        cpl = max(1, int((w * 72.0) / (cw * s) * pack))   # chars per line, word-wrapped
        lines = -(-nchars // cpl) + blanks               # ceil, plus empty paragraphs
        if lines * (ls * lbox * s / 72.0) <= h * 0.97:   # whole lines fit height
            return round(s, 1)
        s -= 0.5
    return floor

def base_slide(prs):
    sl=prs.slides.add_slide(prs.slide_layouts[6])
    sl.background.fill.solid(); sl.background.fill.fore_color.rgb=C_BG
    bar=sl.shapes.add_shape(1,Inches(0),FOOT_Y,SW,Inches(0.27))
    bar.fill.solid(); bar.fill.fore_color.rgb=C_RED; bar.line.fill.background()
    if os.path.exists(LOGO_PATH):
        # real branded logo, identical placement to the former per-deck patch
        sl.shapes.add_picture(LOGO_PATH, Inches(0.16), Inches(0.13), width=Inches(2.35))
    else:
        # fallback: text wordmark (only if the logo asset is missing)
        lt=sl.shapes.add_textbox(Inches(0.13),Inches(0.07),Inches(4.0),Inches(0.92))
        tf=lt.text_frame; tf.word_wrap=False
        p0=tf.paragraphs[0]; p0.alignment=PP_ALIGN.LEFT; p0.line_spacing=1.0
        r1=p0.add_run(); rset(r1,"Swiss",24,bold=True,col=C_RED)
        r2=p0.add_run(); rset(r2,"IMR",24,bold=True,col=C_GRY)
        p1=tf.add_paragraph(); p1.alignment=PP_ALIGN.LEFT; p1.line_spacing=1.0
        r3=p1.add_run(); rset(r3,"Swiss Institute of Medical Research",9.5,col=C_GRY)
        p2=tf.add_paragraph(); p2.alignment=PP_ALIGN.LEFT; p2.line_spacing=1.0
        r4=p2.add_run(); rset(r4,"by Henry Harvin® Education",8.5,col=RGBColor(0x99,0x99,0x99))
    return sl

def add_title(sl,text,size=26,col=None,anchor=None):
    tb=sl.shapes.add_textbox(MAR_X,TITLE_Y,CONT_W,TITLE_H)
    tf=tb.text_frame; tf.word_wrap=True; tf.auto_size=NO_AUTOFIT
    # Opt-in vertical anchor. Default (None) keeps the historic look. Pass
    # MSO_ANCHOR.TOP where a subtitle sits right below the title so viewers that
    # centre-anchor text (some web PPTX renderers) can't drop the title onto it.
    if anchor is not None: tf.vertical_anchor=anchor
    # Shrink a long title so it stays on ONE line within the box. MS Office Online
    # (the CRM viewer) renders at the written size and would otherwise wrap a long
    # title onto a 2nd line that drops down over the content. `size` is the max —
    # short titles keep their design size; long ones shrink, floor 14pt.
    w_in = CONT_W / 914400.0
    fit = (w_in * 72.0) / (0.58 * max(1, len(text)))   # 0.58 = bold Arial advance
    size = round(max(14.0, min(float(size), fit)), 1)
    p=tf.paragraphs[0]; pfmt(p,align=PP_ALIGN.CENTER,ls=1.15,sb=0,sa=0)
    rn=p.add_run(); rset(rn,text,size,bold=True,col=col or C_BLK)

def add_source(sl,text):
    # Size the citation to fit CONT_W at its WRITTEN size — MS Office Online renders
    # at that size and does not auto-shrink, so anything sized "for autofit" runs off
    # the right edge there while looking fine in the PDF.
    #
    # It may now use TWO lines. A one-line-only rule meant a long citation shrank to
    # the 5.5pt floor and STILL overran the slide by inches; the gap between this box
    # (5.11") and the red footer bar (5.36") holds two 5.5pt lines comfortably, and a
    # second line is far better than an overflow. Anything that will not fit even in
    # two is trimmed rather than allowed to run off.
    # Collapse ALL whitespace first. Sources arrive with embedded newlines (image
    # credits are appended on their own lines), and a hard break costs a full line
    # regardless of how short the text is — so a 147-character citation was taking
    # three lines and running under the footer bar while every character-count check
    # said it fit. A citation is one logical line; make it one physically.
    text = " ".join(str(text).split())
    n = max(1, len(text))
    w_in = CONT_W / 914400.0
    # Largest size (<=8pt) that fits on ONE line; below 6.5 prefer wrapping to two.
    one_line = (w_in * 72.0) / (0.50 * n)               # 0.50 = italic Arial advance
    sz = round(max(5.5, min(8.0, one_line if one_line >= 6.5 else one_line * 2)), 1)
    text = trim_to_fit(text, CONT_W, Inches(0.25), sz, ls=1.0, cw=0.50, pack=0.95)
    tb=sl.shapes.add_textbox(MAR_X,SRC_Y,CONT_W,Inches(0.25))
    # word_wrap ON so a long citation takes a second line instead of running off the
    # slide. trim_to_fit above has already bounded it to what two lines hold.
    tf=tb.text_frame; tf.word_wrap=True; p=tf.paragraphs[0]; pfmt(p,ls=1.0,sb=0,sa=0)
    # The band between this box (5.11") and the red footer bar (5.36") is only 0.25",
    # and a frame's default 0.05" top+bottom padding would spend 40% of it — enough to
    # push a wrapped second line out. Zero it; the box itself provides the spacing.
    tf.margin_top = tf.margin_bottom = 0
    rn=p.add_run(); rset(rn,text,sz,italic=True,col=C_DGRY)

def add_bullets(sl,items,left,top,width,height,size=15,col=None):
    items=[str(i) for i in items[:5]]
    # Line-accurate sizing (fit_lines), not the optimistic area estimate (fit_font).
    # `blanks` charges each bullet AFTER the first with the part-line it wastes by
    # starting fresh, and `para_pt` the 3pt before/after on every one — both are real
    # height the character count alone never sees. The old `height*0.90` fudge that
    # stood in for them is gone: fit_lines now models them directly.
    nchars=sum(len(i) for i in items)+3*len(items)   # +marker/indent per bullet
    size=fit_lines(nchars,width,height,design=size,floor=BODY_FLOOR,
                   blanks=max(0,len(items)-1), para_pt=6*len(items))
    # At BODY_FLOOR the box is full: shrinking further is unreadable, so trim the
    # excess instead of letting it run past the box. Each bullet gets an equal share
    # of the capacity, so one long item cannot crowd out the rest.
    if size <= BODY_FLOOR and items:
        share = int(height / len(items))
        items = [trim_to_fit(it, width, share, size, para_pt=6, cw=0.57)
                 for it in items]   # 0.57: the "●  " marker widens the effective run
    tb=sl.shapes.add_textbox(left,top,width,height)
    tf=tb.text_frame; tf.word_wrap=True; tf.auto_size=NO_AUTOFIT
    for i,item in enumerate(items):
        p=tf.paragraphs[0] if i==0 else tf.add_paragraph()
        pfmt(p,ls=LS,sb=3,sa=3)
        rn=p.add_run(); rset(rn,f"●  {item}",size,col=col or C_BLK)

def add_label(sl,text,x,y,w,h,size=15,bold=False,col=None,align=PP_ALIGN.LEFT,ls=LS,fit=True):
    """A free text box. `size` is a MAXIMUM, not a mandate.

    Every caller used to pass a hard-coded size and hope it fit — which it did only
    because autofit was declared and LibreOffice quietly shrank the overrun. With
    autofit gone those labels overflowed, so sizing happens here instead: short text
    keeps its design size, long text shrinks to what the box really holds. One change
    covers all dozen call sites. Pass fit=False for a box deliberately allowed to
    exceed its nominal height (nothing does today)."""
    if fit:
        size = fit_lines(len(text), w, h, design=size, floor=BODY_FLOOR, ls=ls)
    tb=sl.shapes.add_textbox(x,y,w,h)
    tf=tb.text_frame; tf.word_wrap=True; tf.auto_size=NO_AUTOFIT
    p=tf.paragraphs[0]; pfmt(p,align=align,ls=ls,sb=0,sa=0)
    rn=p.add_run(); rset(rn,text,size,bold=bold,col=col or C_BLK)

def fbox(sl,x,y,w,h,col,text=None,ts=14,tc=None,tbf=False):
    shp=sl.shapes.add_shape(1,x,y,w,h)
    shp.fill.solid(); shp.fill.fore_color.rgb=col; shp.line.fill.background()
    if text:
        tf=shp.text_frame; tf.word_wrap=True; tf.auto_size=NO_AUTOFIT
        p=tf.paragraphs[0]; pfmt(p,align=PP_ALIGN.CENTER,ls=1.2,sb=0,sa=0)
        rn=p.add_run(); rset(rn,text,ts,bold=tbf,col=tc or C_WHT)
    return shp

def pearl(sl,head,body,src=""):
    x,y,w,h=R_X,CONT_Y,R_W,R_H
    fbox(sl,x,y,w,Inches(0.40),C_RED,text=head,ts=12,tbf=True)
    bg=sl.shapes.add_shape(1,x,y+Inches(0.40),w,h-Inches(0.40))
    bg.fill.solid(); bg.fill.fore_color.rgb=C_LPNK; bg.line.color.rgb=C_RED
    tw=w-Inches(0.18); th=h-Inches(0.60)
    nchars=len(body)+(len(src)+6 if src else 0)
    # Line-accurate (see add_bullets) so the pearl body fits its box at written size
    # in MS Office Online, which does not shrink-to-fit.
    bsize=fit_lines(nchars,tw,th,design=12,floor=BODY_FLOOR,
                    blanks=1 if src else 0, para_pt=8)
    tb=sl.shapes.add_textbox(x+Inches(0.1),y+Inches(0.52),tw,th)
    tf=tb.text_frame; tf.word_wrap=True; tf.auto_size=NO_AUTOFIT
    p=tf.paragraphs[0]; pfmt(p,ls=LS,sb=0,sa=3)
    rn=p.add_run(); rset(rn,body,bsize,italic=True,col=C_DGRY)
    if src:
        p2=tf.add_paragraph(); pfmt(p2,ls=1.0,sb=5,sa=0)
        rn2=p2.add_run(); rset(rn2,src,min(8,bsize-2),italic=True,col=C_GRY)

# ═══════════════════════════════════════════════════════════════════════════════
# GENERIC DATA-DRIVEN DIAGRAMS  (always render — no external assets needed)
# ═══════════════════════════════════════════════════════════════════════════════
def fig_tbl(title,cols,rows,rc=None,fs=(3.8,2.8)):
    import textwrap
    ncol=len(cols)
    flat=[[str(x).replace('\n',' ') for x in r] for r in rows]
    # column weight from longest content → proportional widths (long columns get room)
    weight=[max([len(flat[r][c]) for r in range(len(flat))]+[len(str(cols[c])),4]) for c in range(ncol)]
    tot=sum(weight); widths=[w/tot for w in weight]
    budg=[max(8,int(widths[c]*46)) for c in range(ncol)]        # char budget ~ column width
    wrap=lambda t,w: textwrap.fill(str(t).replace('\n',' '),width=w,break_long_words=False)
    wrows=[[wrap(flat[r][c],budg[c]) for c in range(ncol)] for r in range(len(flat))]
    wcols=[wrap(str(cols[c]),budg[c]) for c in range(ncol)]
    maxlines=max([cell.count('\n')+1 for r in wrows for cell in r]+[1])
    fsize=8 if maxlines<=2 else (7 if maxlines==3 else 6.2)
    rscale=1.5 if maxlines<=2 else (1.32 if maxlines==3 else 1.12)
    fig,ax=plt.subplots(figsize=fs,facecolor='white'); ax.axis('off')
    ax.set_title(title,fontsize=9,fontweight='bold',pad=5)
    if rc is None: rc=[['#f0f0f0' if i%2==0 else '#fff']*ncol for i in range(len(rows))]
    tbl=ax.table(cellText=wrows,colLabels=wcols,cellColours=rc,loc='center',cellLoc='center',colWidths=widths)
    tbl.auto_set_font_size(False); tbl.set_fontsize(fsize); tbl.scale(1,rscale)
    for(r,c),cell in tbl.get_celld().items():
        cell.set_text_props(va='center')
        if r==0: cell.set_facecolor('#CC0000'); cell.set_text_props(color='white',fontweight='bold')
    fig.tight_layout(pad=0.3); return fig2buf(fig)

def fig_hbar(title,labs,vals,cols,xl='',vl=None):
    fig,ax=plt.subplots(figsize=(3.8,2.8),facecolor='white')
    bars=ax.barh(labs,vals,color=cols,edgecolor='white',height=0.52)
    for b,v in zip(bars,vals):
        ax.text(v*1.02,b.get_y()+b.get_height()/2,f'{v}',va='center',fontsize=8,fontweight='bold')
    ax.set_xlabel(xl,fontsize=8); ax.set_title(title,fontsize=9,fontweight='bold')
    if vl:
        for vv,vc in vl: ax.axvline(vv,color=vc,ls='--',lw=1.0,alpha=0.7)
    ax.spines['top'].set_visible(False); ax.spines['right'].set_visible(False)
    fig.tight_layout(pad=0.4); return fig2buf(fig)

def fig_flow(title, steps, colors=None):
    """Vertical flow chart of stacked labelled boxes with connectors.
    Long step text is wrapped to the box width and the font is reduced as the
    longest wrapped step grows, so text never spills past the boxes."""
    import textwrap
    n=len(steps)
    wrapped=[textwrap.fill(str(s), width=44) for s in steps]
    maxlines=max(w.count("\n")+1 for w in wrapped)
    fs=7.4 if maxlines<=2 else (6.6 if maxlines==3 else 6.0)
    fig,ax=plt.subplots(figsize=(3.8,2.9),facecolor='white'); ax.axis('off')
    ax.set_xlim(0,10); ax.set_ylim(0,10); ax.set_title(title,fontsize=9,fontweight='bold')
    if colors is None: colors=['#004488','#007766','#CC5500','#880000','#550088']
    bh=8.6/n
    for i,w in enumerate(wrapped):
        y=9.0-(i+1)*bh+0.12; c=colors[i%len(colors)]
        ax.add_patch(mpatches.FancyBboxPatch((0.4,y),9.2,bh-0.26,
                     boxstyle="round,pad=0.02,rounding_size=0.12",fc=c,ec='white'))
        ax.text(5.0,y+(bh-0.26)/2,w,ha='center',va='center',fontsize=fs,
                color='white',fontweight='bold',linespacing=0.95)
        if i<n-1:
            ax.annotate('',xy=(5.0,y-0.05),xytext=(5.0,y+0.02),
                        arrowprops=dict(arrowstyle='-|>',color='#555555',lw=1.2))
    fig.tight_layout(pad=0.3); return fig2buf(fig)

# ═══════════════════════════════════════════════════════════════════════════════
# SLIDE BUILDERS  (geometry locked; content via parameters)
# ═══════════════════════════════════════════════════════════════════════════════
def s_open1(prs,oh,puzzle,src):
    sl=base_slide(prs)
    fbox(sl,MAR_X,TITLE_Y,CONT_W,Inches(0.38),C_DKBL,text="O-P-E-N   Opening Statement",ts=12,tbf=True)
    lx=MAR_X+Inches(0.62)
    for(y,h,letter,label,text,col) in [
        (Inches(1.40),Inches(1.72),"O","Oh My Lord",oh,C_RED),
        (Inches(3.20),Inches(1.38),"P","Puzzle",puzzle,C_BLUE)]:
        fbox(sl,MAR_X,y,Inches(0.55),h,col,text=letter,ts=20,tbf=True)
        add_label(sl,label,lx,y,CONT_W-Inches(0.62),Inches(0.28),size=11,bold=True,col=col)
        add_label(sl,text,lx,y+Inches(0.30),CONT_W-Inches(0.62),h-Inches(0.35),size=13,col=C_DGRY,ls=LS)
    add_source(sl,src)

def s_open2(prs,example,nn,src):
    sl=base_slide(prs)
    fbox(sl,MAR_X,TITLE_Y,CONT_W,Inches(0.38),C_DKBL,text="O-P-E-N   Opening Statement",ts=12,tbf=True)
    lx=MAR_X+Inches(0.62)
    for(y,h,letter,label,text,col) in [
        (Inches(1.40),Inches(1.72),"E","Example",example,C_TEAL),
        (Inches(3.20),Inches(1.38),"N","No Nonsense",nn,C_ORAN)]:
        fbox(sl,MAR_X,y,Inches(0.55),h,col,text=letter,ts=20,tbf=True)
        add_label(sl,label,lx,y,CONT_W-Inches(0.62),Inches(0.28),size=11,bold=True,col=col)
        add_label(sl,text,lx,y+Inches(0.30),CONT_W-Inches(0.62),h-Inches(0.35),size=13,col=C_DGRY,ls=LS)
    add_source(sl,src)

def s_open_hook(prs,bignum,headline,body_lead,body_bold,body_tail,src,kicker="THE REALITY"):
    """Opening hook: high-impact shock statement — on-theme (no O-P-E-N label)."""
    sl=base_slide(prs)
    add_label(sl,kicker,MAR_X,Inches(0.92),CONT_W,Inches(0.30),
              size=12,bold=True,col=C_RED,align=PP_ALIGN.CENTER,ls=1.0)
    bar1=sl.shapes.add_shape(1,MAR_X,Inches(1.30),CONT_W,Inches(0.06))
    bar1.fill.solid(); bar1.fill.fore_color.rgb=C_RED; bar1.line.fill.background()
    tb=sl.shapes.add_textbox(MAR_X,Inches(1.40),CONT_W,Inches(1.05))
    tf=tb.text_frame; p=tf.paragraphs[0]; pfmt(p,align=PP_ALIGN.CENTER,ls=1.0,sb=0,sa=0)
    rset(p.add_run(),bignum,80,bold=True,col=C_RED)
    tb2=sl.shapes.add_textbox(MAR_X,Inches(2.66),CONT_W,Inches(0.55))
    tf2=tb2.text_frame; tf2.word_wrap=True; p2=tf2.paragraphs[0]
    pfmt(p2,align=PP_ALIGN.CENTER,ls=1.15,sb=0,sa=0)
    # Shrink the headline (exact line-fit) so even when it wraps to two lines it
    # stays ABOVE bar2 and never collides with it. Gap from box top (2.66) to the
    # bar (3.18) is 0.52".
    hsize=fit_lines(len(headline),CONT_W,Inches(0.44),design=19,floor=11,ls=1.15)
    rset(p2.add_run(),headline,hsize,bold=True,col=C_DKBL)
    bar2=sl.shapes.add_shape(1,MAR_X,Inches(3.18),CONT_W,Inches(0.06))
    bar2.fill.solid(); bar2.fill.fore_color.rgb=C_RED; bar2.line.fill.background()
    tb3=sl.shapes.add_textbox(MAR_X,Inches(3.40),CONT_W,Inches(1.45))
    tf3=tb3.text_frame; tf3.word_wrap=True; p3=tf3.paragraphs[0]
    pfmt(p3,align=PP_ALIGN.CENTER,ls=LS,sb=0,sa=0)
    # Shrink the body (exact line-fit) so a long lead+bold+tail never overflows
    # the box (3.40→4.85) down onto the citation line.
    bsize=fit_lines(len(body_lead)+len(body_bold)+len(body_tail),
                    CONT_W,Inches(1.35),design=15,floor=10,ls=LS)
    rset(p3.add_run(),body_lead,bsize,col=C_DGRY)
    rset(p3.add_run(),body_bold,bsize,bold=True,col=C_RED)
    rset(p3.add_run(),body_tail,bsize,col=C_DGRY)
    add_source(sl,src)

def s_title(prs,subnum,title,subtitle):
    """Clean professional title slide: no diagram, matches theme."""
    sl = base_slide(prs)
    add_label(sl, f"{FELLOWSHIP}: Swiss IMR by Henry Harvin® Education",
              MAR_X, Inches(0.92), CONT_W, Inches(0.32),
              size=11, col=C_RED, align=PP_ALIGN.CENTER, ls=1.0)
    bar1 = sl.shapes.add_shape(1, MAR_X, Inches(1.32), CONT_W, Inches(0.06))
    bar1.fill.solid(); bar1.fill.fore_color.rgb = C_RED; bar1.line.fill.background()
    # Topic title only — the "Sub-Module N.N" heading was removed per request. The
    # title is centred in the band between the two red bars via a middle-anchored
    # frame, so it sits right whether a renderer top- or centre-anchors text.
    tb2 = sl.shapes.add_textbox(MAR_X, Inches(1.46), CONT_W, Inches(1.56))
    tf2 = tb2.text_frame; tf2.word_wrap = True; tf2.vertical_anchor = MSO_ANCHOR.MIDDLE
    p2 = tf2.paragraphs[0]
    pfmt(p2, align=PP_ALIGN.CENTER, ls=1.15, sb=0, sa=0)
    n=len(title)
    tsize = 30 if n<=40 else (26 if n<=52 else (22 if n<=64 else (18 if n<=78 else 16)))
    rset(p2.add_run(), title, tsize, bold=True, col=C_DKBL)
    bar2 = sl.shapes.add_shape(1, MAR_X, Inches(3.08), CONT_W, Inches(0.06))
    bar2.fill.solid(); bar2.fill.fore_color.rgb = C_RED; bar2.line.fill.background()
    add_label(sl, subtitle,
              MAR_X, Inches(3.22), CONT_W, Inches(0.40),
              size=14, col=C_GRY, align=PP_ALIGN.CENTER, ls=1.2)

def s_objectives(prs,items):
    sl=base_slide(prs); add_title(sl,"Training Objectives")
    add_label(sl,"By the end of this module, participants will be able to:",
              MAR_X,Inches(1.55),CONT_W,Inches(0.32),size=13,bold=True,align=PP_ALIGN.CENTER)
    add_bullets(sl,items,MAR_X,Inches(1.93),CONT_W,BULL_H)

def s_agenda(prs,items):
    sl=base_slide(prs); add_title(sl,"Training Agenda")
    add_bullets(sl,items,MAR_X,CONT_Y,CONT_W,BULL_H)

def s_expectations(prs,dont,do):
    sl=base_slide(prs); add_title(sl,"Participant Expectations")
    mid=SW/2-Inches(0.08); cw=mid-MAR_X-Inches(0.05); by=Inches(1.55); bh=Inches(3.18)
    fbox(sl,MAR_X,by,cw,bh,RGBColor(0xFF,0xFF,0xFF))
    fbox(sl,MAR_X,by,cw,Inches(0.40),RGBColor(0xDD,0xDD,0xDD),text="DON'T",ts=15,tc=C_RED,tbf=True)
    add_bullets(sl,dont,MAR_X+Inches(0.12),by+Inches(0.48),cw-Inches(0.2),bh-Inches(0.56))
    rx=mid+Inches(0.08)
    fbox(sl,rx,by,cw,bh,RGBColor(0xFF,0xFF,0xFF))
    fbox(sl,rx,by,cw,Inches(0.40),C_RED,text="DO",ts=15,tbf=True)
    add_bullets(sl,do,rx+Inches(0.12),by+Inches(0.48),cw-Inches(0.2),bh-Inches(0.56))

def s_toc(prs,sections):
    sl=base_slide(prs); add_title(sl,"Table of Contents")
    for i,(sec,desc) in enumerate(sections):
        y=Inches(1.58)+i*Inches(0.72)
        fbox(sl,MAR_X,y,Inches(0.52),Inches(0.62),C_RED,text=str(i+1),ts=16,tbf=True)
        add_label(sl,sec,MAR_X+Inches(0.62),y,CONT_W-Inches(0.65),Inches(0.30),
                  size=13,bold=True,align=PP_ALIGN.LEFT,ls=1.1)
        add_label(sl,desc,MAR_X+Inches(0.62),y+Inches(0.30),CONT_W-Inches(0.65),Inches(0.30),
                  size=11,col=C_GRY,align=PP_ALIGN.LEFT,ls=1.1)

def s_sec_obj_exp(prs,num,sec_name,objectives,expectations):
    """Per-section combined slide: Learning Objectives (left) + Learner Expectations (right)."""
    sl=base_slide(prs)
    # Title + section name in ONE text frame, as two stacked paragraphs — not two
    # boxes with a hand-tuned gap. Web PPTX viewers (the CRM's, and Odin's preview)
    # render text lower than PowerPoint, which collapsed the old title/label gap into
    # an overlap; consecutive paragraphs in a single frame can never collide.
    tb=sl.shapes.add_textbox(MAR_X,TITLE_Y,CONT_W,Inches(0.80))
    tf=tb.text_frame; tf.word_wrap=True; tf.vertical_anchor=MSO_ANCHOR.TOP
    p1=tf.paragraphs[0]; pfmt(p1,align=PP_ALIGN.CENTER,ls=1.0,sb=0,sa=0)
    rset(p1.add_run(),f"Section {num}: Learning Objectives & Learner Expectations",
         22,bold=True,col=C_BLK)
    p2=tf.add_paragraph(); pfmt(p2,align=PP_ALIGN.CENTER,ls=1.0,sb=3,sa=0)
    rset(p2.add_run(),sec_name,12,bold=True,col=C_RED)
    mid=SW/2-Inches(0.08); cw=mid-MAR_X-Inches(0.05); by=Inches(1.84); bh=Inches(2.95)
    fbox(sl,MAR_X,by,cw,bh,C_WHT)
    fbox(sl,MAR_X,by,cw,Inches(0.42),C_BLUE,text="Learning Objectives",ts=13,tbf=True)
    add_bullets(sl,objectives,MAR_X+Inches(0.12),by+Inches(0.50),cw-Inches(0.22),bh-Inches(0.58),size=12)
    rx=mid+Inches(0.08)
    fbox(sl,rx,by,cw,bh,C_WHT)
    fbox(sl,rx,by,cw,Inches(0.42),C_RED,text="Learner Expectations",ts=13,tbf=True)
    add_bullets(sl,expectations,rx+Inches(0.12),by+Inches(0.50),cw-Inches(0.22),bh-Inches(0.58),size=12)

def s_imagine(prs):
    sl=base_slide(prs)
    fbox(sl,MAR_X,Inches(1.38),CONT_W,Inches(2.7),C_BLUE,
         text='"Imagine The Possibilities\nAnd Benefits This Could Bring"',ts=24,tbf=True)

def s_benefits_split(prs,personal,professional):
    sl=base_slide(prs)
    mid=SW/2-Inches(0.08); cw=mid-MAR_X-Inches(0.05); by=Inches(1.08); bh=Inches(3.7)
    fbox(sl,MAR_X,by,cw,Inches(0.42),C_BLUE,text="Personal Benefits",ts=13,tbf=True)
    add_bullets(sl,personal[:5],MAR_X+Inches(0.1),by+Inches(0.48),cw-Inches(0.15),bh-Inches(0.56))
    rx=mid+Inches(0.08)
    fbox(sl,rx,by,cw,Inches(0.42),C_RED,text="Professional Benefits",ts=13,tbf=True)
    add_bullets(sl,professional[:5],rx+Inches(0.1),by+Inches(0.48),cw-Inches(0.15),bh-Inches(0.56))

def s_benefits(prs,items):
    sl=base_slide(prs); add_title(sl,"Benefits of This Module")
    add_bullets(sl,items,MAR_X,CONT_Y,CONT_W,BULL_H)

def s_sec_intro(prs, title, topics, num, total):
    """Clean professional section intro: matches existing theme exactly."""
    sl = base_slide(prs)
    add_label(sl, f"Section  {num}  of  {total}",
              SW - Inches(3.2), Inches(0.92), Inches(2.75), Inches(0.35),
              size=12, bold=True, col=C_RED, align=PP_ALIGN.RIGHT, ls=1.0)
    bar1 = sl.shapes.add_shape(1, MAR_X, Inches(1.38), CONT_W, Inches(0.06))
    bar1.fill.solid(); bar1.fill.fore_color.rgb = C_RED; bar1.line.fill.background()
    tb = sl.shapes.add_textbox(MAR_X, Inches(1.55), CONT_W, Inches(1.55))
    tf = tb.text_frame; tf.word_wrap = True
    tf.auto_size = NO_AUTOFIT
    p = tf.paragraphs[0]
    pfmt(p, align=PP_ALIGN.CENTER, ls=1.2, sb=0, sa=0)
    rn = p.add_run()
    # 30pt is the design size for a short section name; a long one has to come down
    # or it wraps to a third line and lands on the red bar at 3.18". cw=0.58 is the
    # bold-Arial advance (wider than the 0.55 body default).
    rset(rn, title, fit_lines(len(title), CONT_W, Inches(1.55), design=30,
                              floor=14, ls=1.2, cw=0.58),
         bold=True, col=C_DKBL)
    bar2 = sl.shapes.add_shape(1, MAR_X, Inches(3.18), CONT_W, Inches(0.06))
    bar2.fill.solid(); bar2.fill.fore_color.rgb = C_RED; bar2.line.fill.background()
    add_label(sl, topics,
              MAR_X, Inches(3.32), CONT_W, Inches(0.65),
              size=13, col=C_GRY, align=PP_ALIGN.CENTER, ls=1.4)

def s_clinical_example(prs, sec_num, history, findings, diagnosis, outcome, source):
    """End-of-section clinical case slide — two matching cards side by side.

    Both halves are built by ONE code path (`column`), so they cannot drift apart.
    They previously could, and did: the right column got a background card and the
    left did not, leaving Patient Presentation floating on the slide background
    beside a boxed Diagnosis panel, with the two text blocks starting at different
    heights and rendered at different sizes.

    Sizing is deliberately exact rather than delegated. The old version declared
    MSO_AUTO_SIZE.TEXT_TO_FIT_SHAPE and let the renderer shrink the text — which
    LibreOffice does and MS Office Online (the CRM's viewer) does NOT, so the PDF
    looked right while the PPTX overflowed its red border in the CRM. Here the size
    is computed to genuinely fit and autofit is switched OFF, so every renderer
    draws the same thing and the PDF is once again evidence."""
    sl = base_slide(prs)
    fbox(sl, Inches(0), TITLE_Y, SW, Inches(0.46),
         C_DKBL, text=f"Clinical Example: Section {sec_num}", ts=13, tbf=True)

    # Symmetric by construction: equal columns either side of a fixed gutter, with
    # the same outer margin left and right. (The old layout hard-coded a mid-point,
    # leaving 0.45" of margin on the left and 0.50" on the right.)
    gap = Inches(0.15)
    cw  = int((SW - 2 * MAR_X - gap) / 2)
    lx  = MAR_X
    rx  = MAR_X + cw + gap
    # The cards now use the full band between the title bar (ends 1.41") and the
    # citation (starts 5.11"). The old box stopped at 4.74" and left that space
    # empty while squeezing the text: its inner height fitted about 500 characters,
    # and the median clinical block in the corpus is 503 — so half of all cases were
    # at the edge by construction. Reclaiming the gap is worth roughly two lines.
    by  = Inches(1.46); bh = Inches(3.49)
    hdr = Inches(0.38)                       # header band — identical both sides
    tw  = cw - Inches(0.15)                  # text FRAME width inside the card
    th  = bh - hdr - Inches(0.20)            # text FRAME height inside the card
    # A text frame reserves its own internal padding, which python-pptx defaults to
    # 0.1" left/right and 0.05" top/bottom. Those inches are NOT available to text,
    # so pin them to known values and size against the true inner box — leaving them
    # implicit is what let the computed size overrun the card by a hairline.
    m_x = Inches(0.06); m_y = Inches(0.04)
    iw  = tw - 2 * m_x                       # inner width  actually available
    ih  = th - 2 * m_y                       # inner height actually available

    left  = [(history,                    False, C_DGRY),
             ("",                         False, None),
             (f"Findings:  {findings}",   False, C_DGRY)]
    right = [(f"Diagnosis:  {diagnosis}", True,  C_RED),
             ("",                         False, None),
             (f"Outcome:  {outcome}",     False, C_DGRY)]

    # ONE size for both columns — whichever side is tighter wins. Sizing each column
    # to its own text length is what made the two halves render at different sizes
    # (12.5pt vs 12.0pt) with baselines that did not line up.
    # lbox=1.2: real line pitch is 1.2× the point size (see fit_lines).
    # blanks=1: the separator paragraph costs a full line.
    # para_pt=12: three paragraphs × (2pt before + 2pt after).
    def size_for(blocks, lsp):
        return fit_lines(sum(len(t) for t, _, _ in blocks), iw, ih, ls=lsp,
                         design=13, floor=7.5, lbox=1.2, blanks=1, para_pt=12, pack=0.92)

    # ONE size for both columns — whichever side is tighter wins. Sizing each column
    # to its own text length is what made the two halves render at different sizes
    # (12.5pt vs 12.0pt) with baselines that did not line up.
    #
    # For an over-long case, trade LINE SPACING before font size: dense prose stays
    # readable at 1.3, and each step buys ~13% of vertical space, whereas shrinking
    # type below ~9pt does not survive a projector. The house 1.5 is tried first and
    # is what a normal-length case keeps, so the usual look is unchanged.
    for lsp in (LS, 1.3, 1.15):
        sz = min(size_for(left, lsp), size_for(right, lsp))
        if sz >= 9.0:
            break

    def column(x, accent, tint, head, blocks):
        """Header band + background card + inset text. Used for BOTH halves."""
        fbox(sl, x, by, cw, hdr, accent, text=head, ts=12, tbf=True)
        bg = sl.shapes.add_shape(1, x, by + hdr, cw, bh - hdr)
        bg.fill.solid(); bg.fill.fore_color.rgb = tint; bg.line.color.rgb = accent
        tb = sl.shapes.add_textbox(x + Inches(0.1), by + hdr + Inches(0.10), tw, th)
        tf = tb.text_frame; tf.word_wrap = True
        tf.margin_left = tf.margin_right = m_x
        tf.margin_top = tf.margin_bottom = m_y
        # Autofit OFF on purpose — `sz` above is the real size, and no renderer is
        # invited to reflow it. See the docstring.
        tf.auto_size = MSO_AUTO_SIZE.NONE
        for i, (txt, bold, col) in enumerate(blocks):
            p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
            pfmt(p, ls=lsp, sb=2, sa=2)          # the spacing `sz` was solved against
            rset(p.add_run(), txt, sz, bold=bold, col=col or C_DGRY)

    column(lx, C_TEAL, C_LTEA, "Patient Presentation", left)
    column(rx, C_RED,  C_LPNK, "Diagnosis & Outcome",  right)
    add_source(sl, source)

def s_key_fact(prs, sec_num, fact, explanation, source):
    """End-of-section key evidence/fact slide."""
    sl = base_slide(prs)
    fbox(sl, Inches(0), TITLE_Y, SW, Inches(0.46),
         C_DKBL, text=f"Key Evidence: Section {sec_num}", ts=13, tbf=True)
    fact_sz = fit_lines(len(fact) + 2, CONT_W, Inches(1.55), design=15,
                        floor=BODY_FLOOR, ls=1.2, para_pt=6)
    fbox(sl, MAR_X, Inches(1.55), CONT_W, Inches(1.55),
         RGBColor(0x00, 0x22, 0x55),
         text=f'"{fact}"', ts=fact_sz, tbf=True)
    bar = sl.shapes.add_shape(1, MAR_X, Inches(3.18), CONT_W, Inches(0.05))
    bar.fill.solid(); bar.fill.fore_color.rgb = C_RED; bar.line.fill.background()
    expl = f"Why this matters:  {explanation}"
    expl_sz = fit_lines(len(expl), CONT_W, Inches(1.4), design=14,
                        floor=BODY_FLOOR, para_pt=6)
    add_label(sl, expl,
              MAR_X, Inches(3.28), CONT_W, Inches(1.4),
              size=expl_sz, col=C_DGRY, align=PP_ALIGN.LEFT, ls=LS)
    add_source(sl, source)

def s_analogy(prs, sec_num, topic, analogy_text, medical_text):
    """End-of-section analogy slide."""
    sl = base_slide(prs)
    fbox(sl, Inches(0), TITLE_Y, SW, Inches(0.46),
         C_DKBL, text=f"Remember This: Section {sec_num}", ts=13, tbf=True)
    mid = SW / 2 - Inches(0.05)
    cw  = mid - MAR_X - Inches(0.05)
    by  = Inches(1.55); bh = Inches(3.18)
    fbox(sl, MAR_X, by, cw, Inches(0.40),
         C_TEAL, text="Everyday Analogy", ts=12, tbf=True)
    bg1 = sl.shapes.add_shape(1, MAR_X, by+Inches(0.40), cw, bh-Inches(0.40))
    bg1.fill.solid(); bg1.fill.fore_color.rgb = RGBColor(0xE8,0xF8,0xF4)
    bg1.line.color.rgb = C_TEAL
    tw = cw-Inches(0.15); th = bh-Inches(0.60)
    asz = fit_lines(len(analogy_text), tw, th, design=13, floor=BODY_FLOOR, para_pt=6)
    add_label(sl, analogy_text, MAR_X+Inches(0.1), by+Inches(0.52),
              tw, th, size=asz, col=C_DGRY, ls=LS)
    rx = mid + Inches(0.1)
    fbox(sl, rx, by, cw, Inches(0.40),
         C_BLUE, text="Medical Application", ts=12, tbf=True)
    bg2 = sl.shapes.add_shape(1, rx, by+Inches(0.40), cw, bh-Inches(0.40))
    bg2.fill.solid(); bg2.fill.fore_color.rgb = C_LBUE
    bg2.line.color.rgb = C_BLUE
    msz = fit_lines(len(medical_text), tw, th, design=13, floor=BODY_FLOOR, para_pt=6)
    add_label(sl, medical_text, rx+Inches(0.1), by+Inches(0.52),
              tw, th, size=msz, col=C_DGRY, ls=LS)

def s_ci(prs,title,bullets,src,img_buf):
    sl=base_slide(prs); add_title(sl,title,size=22)
    add_bullets(sl,bullets,MAR_X,CONT_Y,L_W,BULL_H)
    sl.shapes.add_picture(img_buf,R_X,CONT_Y,R_W,R_H)
    add_source(sl,src)

def s_cp(prs,title,bullets,src,ph,pb,ps=""):
    sl=base_slide(prs); add_title(sl,title,size=22)
    add_bullets(sl,bullets,MAR_X,CONT_Y,L_W,BULL_H)
    pearl(sl,ph,pb,ps)
    add_source(sl,src)

def s_defeats(prs,items,src):
    sl=base_slide(prs); add_title(sl,"Evidence: DEFEATS Framework",col=C_BLUE)
    labels=['D','E','F','E','A','T','S']
    names=['Demonstration','Example','Fact','Exhibit','Analogy','Testimonial','Statistic']
    colors=[C_BLUE,C_TEAL,C_RED,C_BLUE,C_ORAN,RGBColor(0x55,0x00,0x88),C_RED]
    nc=4; bw=(CONT_W-Inches(0.12)*(nc-1))/nc; bh=Inches(1.32)
    r2c=3; r2w=(CONT_W-Inches(0.12)*(r2c-1))/r2c
    for i,(lbl,nm,col,txt) in enumerate(zip(labels,names,colors,items)):
        if i<4:
            x=MAR_X+i*(bw+Inches(0.12)); y=Inches(1.55); w=bw
        else:
            j=i-4; off=(CONT_W-r2c*r2w-(r2c-1)*Inches(0.12))/2
            x=MAR_X+off+j*(r2w+Inches(0.12)); y=Inches(1.55)+bh+Inches(0.12); w=r2w
        fbox(sl,x,y,w,Inches(0.28),col,text=f"{lbl}: {nm}",ts=11,tbf=True)
        add_label(sl,txt,x+Inches(0.05),y+Inches(0.30),w-Inches(0.08),bh-Inches(0.36),
                  size=10,col=C_DGRY,ls=1.25)
    add_source(sl,src)

def s_close(prs,c,l,o,s,e,src):
    sl=base_slide(prs)
    fbox(sl,MAR_X,TITLE_Y,CONT_W,Inches(0.38),C_DKBL,text="C-L-O-S-E   Closing Statement",ts=12,tbf=True)
    ih=Inches(0.60)
    for i,(lt,nm,txt,col) in enumerate([("C","Challenge",c,C_RED),("L","Loop",l,C_BLUE),
                                         ("O","Offer",o,C_TEAL),("S","Summary",s,C_ORAN),
                                         ("E","Exaggerate",e,RGBColor(0x55,0x00,0x88))]):
        y=Inches(1.42)+i*(ih+Inches(0.05))
        fbox(sl,MAR_X,y,Inches(0.40),ih,col,text=lt,ts=17,tbf=True)
        add_label(sl,f"{nm}:  {txt}",MAR_X+Inches(0.48),y,CONT_W-Inches(0.48),ih,
                  size=12,col=C_DGRY,ls=1.3)
    add_source(sl,src)

def s_close_exaggerate(prs,body,punch_runs,src):
    """Closing 'Exaggerate' vision statement only — on-theme, no badge/label.
    punch_runs: list of (text, color) all bold, rendered inline as the climax line.

    Body and punch fonts auto-shrink with content length so a long vision
    statement never overflows its box or collides with the climax line (short,
    gold-length content keeps the original 18/23 sizing, so those decks are
    unchanged)."""
    sl=base_slide(prs)
    add_label(sl,"WHY THIS MATTERS",MAR_X,Inches(0.92),CONT_W,Inches(0.30),
              size=12,bold=True,col=C_RED,align=PP_ALIGN.CENTER,ls=1.0)
    bar1=sl.shapes.add_shape(1,MAR_X,Inches(1.30),CONT_W,Inches(0.06))
    bar1.fill.solid(); bar1.fill.fore_color.rgb=C_RED; bar1.line.fill.background()
    # body: 18pt for gold-length (<=260 chars), shrinking for longer statements
    blen=len(body or "")
    bsize=18 if blen<=260 else 16 if blen<=380 else 14 if blen<=520 else 12
    bls=1.5 if blen<=380 else 1.3
    tb=sl.shapes.add_textbox(MAR_X+Inches(0.4),Inches(1.58),CONT_W-Inches(0.8),Inches(1.98))
    tf=tb.text_frame; tf.word_wrap=True; p=tf.paragraphs[0]
    pfmt(p,align=PP_ALIGN.CENTER,ls=bls,sb=0,sa=0)
    rset(p.add_run(),body,bsize,col=C_DGRY)
    # punch: 23pt for a short climax, shrinking as the combined line grows
    plen=sum(len(t) for t,_ in punch_runs)
    psize=23 if plen<=70 else 20 if plen<=110 else 17 if plen<=150 else 15
    tb2=sl.shapes.add_textbox(MAR_X,Inches(3.62),CONT_W,Inches(0.98))
    tf2=tb2.text_frame; tf2.word_wrap=True; p2=tf2.paragraphs[0]
    pfmt(p2,align=PP_ALIGN.CENTER,ls=1.15,sb=0,sa=0)
    for txt,col in punch_runs:
        rset(p2.add_run(),txt,psize,bold=True,col=col)
    bar2=sl.shapes.add_shape(1,MAR_X,Inches(4.66),CONT_W,Inches(0.06))
    bar2.fill.solid(); bar2.fill.fore_color.rgb=C_RED; bar2.line.fill.background()
    add_source(sl,src)

def s_thankyou(prs,subtitle):
    # Minimal closing slide: just "Thank You!" and a red line beneath it — no panel,
    # no fellowship/subtitle/credit lines. `subtitle` is kept for call-signature
    # compatibility (render.py still passes it) but is intentionally not shown.
    sl=base_slide(prs)
    # Large "Thank You!" in the TRUE centre of the slide: a middle-anchored box
    # spanning the usable area (below the logo, above the footer bar) so it centres
    # vertically in every renderer, MS Office Online included — not sitting high and
    # looking small. Red line centred just beneath it.
    tb=sl.shapes.add_textbox(MAR_X,Inches(1.45),CONT_W,Inches(2.95))
    tf=tb.text_frame; tf.word_wrap=True; tf.vertical_anchor=MSO_ANCHOR.MIDDLE
    p=tf.paragraphs[0]; pfmt(p,align=PP_ALIGN.CENTER,ls=1.0,sb=0,sa=0)
    rset(p.add_run(),"Thank You!",60,bold=True,col=C_DKBL)
    bar=sl.shapes.add_shape(1,SW/2-Inches(1.7),Inches(3.62),Inches(3.4),Inches(0.06))
    bar.fill.solid(); bar.fill.fore_color.rgb=C_RED; bar.line.fill.background()

def real_img(filename):
    """Load a real image file as BytesIO for python-pptx embedding."""
    path = f"{IMG_DIR}/{filename}"
    if not os.path.exists(path) or os.path.getsize(path) < 3000:
        return None
    buf = io.BytesIO(open(path,"rb").read())
    buf.seek(0)
    return buf

def export_pdf(prs, pptx_path, pdf_path):
    """Save PPTX then convert to PDF via LibreOffice headless."""
    prs.save(pptx_path)
    outdir=os.path.dirname(pdf_path)
    subprocess.run(["libreoffice","--headless","--convert-to","pdf","--outdir",outdir,pptx_path],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    produced=os.path.join(outdir, os.path.splitext(os.path.basename(pptx_path))[0]+".pdf")
    if produced!=pdf_path and os.path.exists(produced):
        os.replace(produced, pdf_path)
    return pdf_path
