#!/usr/bin/env python3
"""
Odin template engine — "French (Language)".

A self-contained slide-format engine (same builder API as every Odin engine),
re-skinned for the Henry Harvin language courses with the French
tricolore palette (blue / white / red) and the Paris-Lyon French Language School
branding instead of the medical SwissIMR look. Every builder is defined here (a
full copy) so its own palette + branding constants take effect cleanly — the
layout/geometry is identical to the other engines; only the colours and wordmark
differ. The course LEVEL (e.g. Post Graduate Program) is chosen separately via
the ISCED level control, so this theme stays level-neutral.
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
ENGINE_LABEL = "French (Language)"
ENGINE_DESCRIPTION = "French-tricolore language-school theme — blue/white/red, Paris-Lyon branding."

IMG_DIR = os.environ.get(
    "ODIN_ENGINE_IMG",
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "images"))
# Course/fellowship name shown on the title + thank-you slides. Defaults to the
# ultrasound fellowship (so existing gold decks render byte-identically); render
# callers override it per deck (e.g. E.FELLOWSHIP = "Fellowship in ...").
FELLOWSHIP = "French Language Program"
# Official SwissIMR brand logo (cross + ECG-pulse + wordmark). Placed top-left on
# every slide by base_slide so ALL decks share one logo (previously each deck had
# to monkey-patch this in; Module 2.x and a few others were left with a plain text
# wordmark, which is why the logo looked different between decks).
# Repo-tracked logo so the brand mark travels with the code — works on any machine
# after a plain `git pull`. Falls back to the external image bank if that asset is
# ever removed, so this never breaks an existing checkout.
_ASSET_LOGO = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           "assets", "swissimr_logo.png")
# Language themes use the text wordmark (below), not the medical SwissIMR logo.
LOGO_PATH = ""
SW   = Inches(10.0); SH = Inches(5.625)
# ── Palette — French tricolore: blue accent, deep-navy headings, flag-red touch ──
C_BG = RGBColor(0xEE,0xF3,0xFA); C_RED= RGBColor(0x00,0x55,0xA4)   # accent = French blue (was red)
C_BLK= RGBColor(0x00,0x00,0x00); C_WHT= RGBColor(0xFF,0xFF,0xFF)
C_GRY= RGBColor(0x55,0x55,0x55); C_DGRY=RGBColor(0x33,0x33,0x33)
C_BLUE=RGBColor(0x00,0x55,0xA4); C_TEAL=RGBColor(0xEF,0x41,0x35)   # flag red as 2nd accent
C_LPNK=RGBColor(0xED,0xF2,0xFB); C_DKBL=RGBColor(0x00,0x26,0x54)   # deep French navy (was navy)
C_ORAN=RGBColor(0xEF,0x41,0x35); C_LBUE=RGBColor(0xE6,0xEF,0xF8)
# Language-lesson theme hooks (used by engine/lang_lesson.py)
SCHOOL = "Paris-Lyon French Language School"
LOGO_INITIALS = "PL"
LANG_NAME = "French"
FONT='Arial'; LS=1.5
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

def fit_lines(nchars, w_emu, h_emu, design=15, floor=9, ls=LS, cw=0.55):
    """Largest font size (pt) at which `nchars` characters wrap to whole lines
    that actually FIT a box `w_emu` wide × `h_emu` tall.

    Unlike fit_font (which estimates by AREA and is too optimistic for short,
    wide boxes — e.g. a one-line headline gap), this counts discrete wrapped
    lines, so text can never spill past the box onto the bar/citation below it.
    `cw` is the average glyph advance as a fraction of the point size (Arial≈0.52)."""
    if nchars <= 0:
        return design
    w = w_emu / 914400.0; h = h_emu / 914400.0          # EMU → inches
    s = design
    while s > floor:
        cpl = max(1, int((w * 72.0) / (cw * s)))         # chars per line
        lines = -(-nchars // cpl)                        # ceil
        if lines * (ls * s / 72.0) <= h * 0.97:          # whole lines fit height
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
        r1=p0.add_run(); rset(r1,"Paris-",24,bold=True,col=C_RED)
        r2=p0.add_run(); rset(r2,"Lyon",24,bold=True,col=C_ORAN)
        p1=tf.add_paragraph(); p1.alignment=PP_ALIGN.LEFT; p1.line_spacing=1.0
        r3=p1.add_run(); rset(r3,"French Language School",9.5,col=C_GRY)
        p2=tf.add_paragraph(); p2.alignment=PP_ALIGN.LEFT; p2.line_spacing=1.0
        r4=p2.add_run(); rset(r4,"by Henry Harvin® Education",8.5,col=RGBColor(0x99,0x99,0x99))
    return sl

def add_title(sl,text,size=26,col=None,anchor=None):
    tb=sl.shapes.add_textbox(MAR_X,TITLE_Y,CONT_W,TITLE_H)
    tf=tb.text_frame; tf.word_wrap=True; tf.auto_size=MSO_AUTO_SIZE.TEXT_TO_FIT_SHAPE
    # Opt-in vertical anchor. Default (None) keeps the historic look. Pass
    # MSO_ANCHOR.TOP where a subtitle sits right below the title so viewers that
    # centre-anchor text (some web PPTX renderers) can't drop the title onto it.
    if anchor is not None: tf.vertical_anchor=anchor
    p=tf.paragraphs[0]; pfmt(p,align=PP_ALIGN.CENTER,ls=1.15,sb=0,sa=0)
    rn=p.add_run(); rset(rn,text,size,bold=True,col=col or C_BLK)

def add_source(sl,text):
    # auto-shrink long source/citation lines so they stay on ONE line and never
    # wrap down into the red footer bar (QC fix — applies to every deck)
    sz = 8 if len(text)<=130 else (7 if len(text)<=160 else 6.3)
    tb=sl.shapes.add_textbox(MAR_X,SRC_Y,CONT_W,Inches(0.22))
    tf=tb.text_frame; tf.word_wrap=False; p=tf.paragraphs[0]; pfmt(p,ls=1.0,sb=0,sa=0)
    rn=p.add_run(); rset(rn,text,sz,italic=True,col=C_DGRY)

def add_bullets(sl,items,left,top,width,height,size=15,col=None):
    items=[str(i) for i in items[:5]]
    # shrink to fit if the (capped) bullets would overflow the box height
    nchars=sum(len(i) for i in items)+3*len(items)   # +marker/indent per bullet
    size=fit_font(nchars,width,height,ls=LS,design=size,floor=10)
    tb=sl.shapes.add_textbox(left,top,width,height)
    tf=tb.text_frame; tf.word_wrap=True; tf.auto_size=MSO_AUTO_SIZE.TEXT_TO_FIT_SHAPE
    for i,item in enumerate(items):
        p=tf.paragraphs[0] if i==0 else tf.add_paragraph()
        pfmt(p,ls=LS,sb=3,sa=3)
        rn=p.add_run(); rset(rn,f"●  {item}",size,col=col or C_BLK)

def add_label(sl,text,x,y,w,h,size=15,bold=False,col=None,align=PP_ALIGN.LEFT,ls=LS):
    tb=sl.shapes.add_textbox(x,y,w,h)
    tf=tb.text_frame; tf.word_wrap=True; tf.auto_size=MSO_AUTO_SIZE.TEXT_TO_FIT_SHAPE
    p=tf.paragraphs[0]; pfmt(p,align=align,ls=ls,sb=0,sa=0)
    rn=p.add_run(); rset(rn,text,size,bold=bold,col=col or C_BLK)

def fbox(sl,x,y,w,h,col,text=None,ts=14,tc=None,tbf=False):
    shp=sl.shapes.add_shape(1,x,y,w,h)
    shp.fill.solid(); shp.fill.fore_color.rgb=col; shp.line.fill.background()
    if text:
        tf=shp.text_frame; tf.word_wrap=True; tf.auto_size=MSO_AUTO_SIZE.TEXT_TO_FIT_SHAPE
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
    bsize=fit_font(nchars,tw,th,ls=LS,design=12,floor=9)
    tb=sl.shapes.add_textbox(x+Inches(0.1),y+Inches(0.52),tw,th)
    tf=tb.text_frame; tf.word_wrap=True; tf.auto_size=MSO_AUTO_SIZE.TEXT_TO_FIT_SHAPE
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
    add_label(sl, f"{FELLOWSHIP}  ·  Paris-Lyon French Language School by Henry Harvin® Education",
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
    sl=base_slide(prs); add_title(sl,"Learning Objectives")
    add_label(sl,"By the end of this module, participants will be able to:",
              MAR_X,Inches(1.55),CONT_W,Inches(0.32),size=13,bold=True,align=PP_ALIGN.CENTER)
    add_bullets(sl,items,MAR_X,Inches(1.93),CONT_W,BULL_H)

def s_agenda(prs,items):
    sl=base_slide(prs); add_title(sl,"Lesson Agenda")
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
    tf.auto_size = MSO_AUTO_SIZE.TEXT_TO_FIT_SHAPE
    p = tf.paragraphs[0]
    pfmt(p, align=PP_ALIGN.CENTER, ls=1.2, sb=0, sa=0)
    rn = p.add_run()
    rset(rn, title, 30, bold=True, col=C_DKBL)
    bar2 = sl.shapes.add_shape(1, MAR_X, Inches(3.18), CONT_W, Inches(0.06))
    bar2.fill.solid(); bar2.fill.fore_color.rgb = C_RED; bar2.line.fill.background()
    add_label(sl, topics,
              MAR_X, Inches(3.32), CONT_W, Inches(0.65),
              size=13, col=C_GRY, align=PP_ALIGN.CENTER, ls=1.4)

def s_clinical_example(prs, sec_num, history, findings, diagnosis, outcome, source):
    """End-of-section clinical case slide."""
    sl = base_slide(prs)
    fbox(sl, Inches(0), TITLE_Y, SW, Inches(0.46),
         C_DKBL, text=f"In Context: Section {sec_num}", ts=13, tbf=True)
    mid = SW / 2 - Inches(0.05)
    cw  = mid - MAR_X - Inches(0.05)
    by  = Inches(1.52); bh = Inches(3.22)
    fbox(sl, MAR_X, by, cw, Inches(0.38),
         C_TEAL, text="Situation", ts=12, tbf=True)
    tw = cw-Inches(0.15); thL = bh-Inches(0.48)
    lsz = fit_font(len(history)+len(findings)+40, tw, thL, ls=LS, design=13, floor=10)
    tb = sl.shapes.add_textbox(MAR_X+Inches(0.1), by+Inches(0.42), tw, thL)
    tf = tb.text_frame; tf.word_wrap = True
    tf.auto_size = MSO_AUTO_SIZE.TEXT_TO_FIT_SHAPE
    for i, line in enumerate([history, "", f"Exchange:  {findings}"]):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        pfmt(p, ls=LS, sb=2, sa=2)
        rn = p.add_run()
        rset(rn, line, lsz, col=C_DGRY)
    rx = mid + Inches(0.1)
    fbox(sl, rx, by, cw, Inches(0.38),
         C_RED, text="Correct Usage", ts=12, tbf=True)
    bg = sl.shapes.add_shape(1, rx, by+Inches(0.38), cw, bh-Inches(0.38))
    bg.fill.solid(); bg.fill.fore_color.rgb = C_LPNK; bg.line.color.rgb = C_RED
    thR = bh-Inches(0.56)
    rsz = fit_font(len(diagnosis)+len(outcome)+40, tw, thR, ls=LS, design=13, floor=10)
    tb2 = sl.shapes.add_textbox(rx+Inches(0.1), by+Inches(0.5), tw, thR)
    tf2 = tb2.text_frame; tf2.word_wrap = True
    tf2.auto_size = MSO_AUTO_SIZE.TEXT_TO_FIT_SHAPE
    for i, line in enumerate([f"Usage:  {diagnosis}", "", f"Outcome:  {outcome}"]):
        p = tf2.paragraphs[0] if i == 0 else tf2.add_paragraph()
        pfmt(p, ls=LS, sb=2, sa=2)
        rn = p.add_run()
        rset(rn, line, rsz, bold=(i==0), col=C_RED if i==0 else C_DGRY)
    add_source(sl, source)

def s_key_fact(prs, sec_num, fact, explanation, source):
    """End-of-section key evidence/fact slide."""
    sl = base_slide(prs)
    fbox(sl, Inches(0), TITLE_Y, SW, Inches(0.46),
         C_DKBL, text=f"Key Phrase: Section {sec_num}", ts=13, tbf=True)
    fact_sz = fit_font(len(fact)+2, CONT_W, Inches(1.55), ls=1.2, design=15, floor=10)
    fbox(sl, MAR_X, Inches(1.55), CONT_W, Inches(1.55),
         C_DKBL,
         text=f'"{fact}"', ts=fact_sz, tbf=True)
    bar = sl.shapes.add_shape(1, MAR_X, Inches(3.18), CONT_W, Inches(0.05))
    bar.fill.solid(); bar.fill.fore_color.rgb = C_RED; bar.line.fill.background()
    expl = f"Why this matters:  {explanation}"
    expl_sz = fit_font(len(expl), CONT_W, Inches(1.4), ls=LS, design=14, floor=10)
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
    asz = fit_font(len(analogy_text), tw, th, ls=LS, design=13, floor=10)
    add_label(sl, analogy_text, MAR_X+Inches(0.1), by+Inches(0.52),
              tw, th, size=asz, col=C_DGRY, ls=LS)
    rx = mid + Inches(0.1)
    fbox(sl, rx, by, cw, Inches(0.40),
         C_BLUE, text="In the Language", ts=12, tbf=True)
    bg2 = sl.shapes.add_shape(1, rx, by+Inches(0.40), cw, bh-Inches(0.40))
    bg2.fill.solid(); bg2.fill.fore_color.rgb = C_LBUE
    bg2.line.color.rgb = C_BLUE
    msz = fit_font(len(medical_text), tw, th, ls=LS, design=13, floor=10)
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
    tb=sl.shapes.add_textbox(MAR_X,Inches(2.95),CONT_W,Inches(1.0))
    tf=tb.text_frame; p=tf.paragraphs[0]; pfmt(p,align=PP_ALIGN.CENTER,ls=1.0,sb=0,sa=0)
    rset(p.add_run(),"Thank You!",44,bold=True,col=C_DKBL)
    bar=sl.shapes.add_shape(1,SW/2-Inches(1.6),Inches(3.98),Inches(3.2),Inches(0.06))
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
