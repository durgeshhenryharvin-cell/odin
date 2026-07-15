"""Odin v2 — licensed medical-image harvesting + vision verification.

This is the SOURCING + VERIFY half of the image system (the cache/bank half lives
in images.py). It does two jobs, both pluggable as hooks into images.ensure():

  source_fn(spec) -> downloaded candidate file(s)
      Query openly-licensed image sources (Wikimedia Commons), keep only real
      raster images with an acceptable license and adequate resolution, and
      download a web-sized copy into the bank. Deterministic, 0 LLM tokens.

  verify_fn(file, spec) -> bool  (+ caption/credit captured on the side)
      Show the candidate to a vision model (local Claude CLI) and confirm it
      ACTUALLY depicts what the slide needs — right modality, right anatomy, a
      genuine clinical image (not a chart, cover page, watermark or mislabel).
      This is the quality gate: nothing reaches a slide unverified. One call per
      candidate, and the verdict is cached forever by images.py, so a concept is
      verified once and reused across every future deck.

Wikimedia full-text search is noisy, so the order matters: cheap filters first
(mime / resolution / license / lexical), then the (token-costing) vision check
only on what survives.
"""
import html
import json
import os
import re
import subprocess
import urllib.parse
import urllib.request
from pathlib import Path

_API = "https://commons.wikimedia.org/w/api.php"
_UA = "OdinDeckStudio/0.2 (educational medical slides; contact developer@henryharvin.com)"
from cli_path import resolve_cli   # auto-detects the Claude CLI (robust to updates)
_CLI = resolve_cli()
_VISION_MODEL = os.environ.get("ODIN_VISION_MODEL", "sonnet")

_MIN_SIDE = 300          # px — exclude icons / thin banners / thumbnails
_THUMB_W = 900           # px — download a web-sized copy, not the full original
_MIN_BYTES = 3000        # mirror render.py's embeddable-image floor
_OK_MIME = {"image/jpeg", "image/png"}
# Licenses usable by a COMMERCIAL education provider: public domain / CC0 / CC BY /
# CC BY-SA only. NonCommercial (NC) and NoDerivatives (ND) are excluded — Henry
# Harvin sells these courses, so NC would be a licence violation and ND forbids the
# resizing we do. Word-boundaried so "nc" inside "necrosis" can't trip the filter.
_OK_LICENSE = re.compile(r"\b(cc[ -]?by(?:[ -]sa)?|cc0|public domain|pdm)\b", re.I)
_BAD_LICENSE = re.compile(
    r"(\bnc\b|non[- ]?commercial|\bnd\b|no[- ]?deriv|non[- ]?free|fair use|"
    r"all rights reserved|©)", re.I)
# Last-verified caption/credit per file, filled by verify() / picked up by images.py.
META: dict = {}


def _strip(htmltext: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", " ", htmltext or "")).strip()


def _terms(s) -> set:
    # `s` is usually a string, but a spec field the model was asked to make a
    # string (e.g. `query`) can arrive as a list — flatten it rather than crash.
    if isinstance(s, (list, tuple)):
        s = " ".join(str(x) for x in s)
    return {w.lower() for w in re.findall(r"[a-zA-Z][a-zA-Z\-]{2,}", s or "")}


def _query(spec: dict) -> str:
    """Build a Commons search string from the spec (model-provided query wins).

    The model is asked for a string `query`, but occasionally emits a LIST of
    query variants (e.g. ["da Vinci robotic system", "operating room"]). Take the
    first non-empty variant as the primary; `_query_variants` picks up the rest."""
    q = spec.get("query")
    if isinstance(q, (list, tuple)):
        q = next((str(x) for x in q if x), "")
    if q:
        return str(q)
    parts = [spec.get(k, "") for k in ("anatomy", "finding", "modality", "view")]
    return " ".join(str(p) for p in parts if p).strip() or str(spec.get("title", ""))


def _must_terms(spec: dict) -> set:
    blob = " ".join(str(spec.get(k, "")) for k in
                    ("must_show", "anatomy", "finding", "query", "title"))
    if isinstance(spec.get("must_show"), list):
        blob += " " + " ".join(spec["must_show"])
    # generic words that don't help a lexical relevance check
    stop = {"the", "and", "for", "with", "image", "photo", "pediatric", "child",
            "children", "view", "clinical", "medical"}
    return _terms(blob) - stop


# ── Shared HTTP + candidate builder ────────────────────────────────────────
_WIKI_API = "https://en.wikipedia.org/w/api.php"


def _get_json(api: str, params: dict):
    url = api + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": _UA})
    with urllib.request.urlopen(req, timeout=25) as r:
        return json.loads(r.read().decode("utf-8"))


def _candidate(title: str, ii: dict, categories: str = "") -> dict | None:
    """Build a licensed, embeddable candidate from a Commons imageinfo block, or
    None if it fails the mime/resolution/license gate."""
    em = ii.get("extmetadata", {}) or {}
    lic = (em.get("LicenseShortName", {}) or {}).get("value", "")
    terms = (em.get("UsageTerms", {}) or {}).get("value", "")
    low = title.lower()
    if ii.get("mime") not in _OK_MIME:
        return None
    if min(ii.get("width", 0), ii.get("height", 0)) < _MIN_SIDE:
        return None
    if not _OK_LICENSE.search(lic) or _BAD_LICENSE.search(lic + " " + terms):
        return None
    if any(j in low for j in ("logo", "icon", "flag", "barnstar", "map of", "seal of")):
        return None
    desc = _strip((em.get("ImageDescription", {}) or {}).get("value", ""))[:220]
    return {
        "title": title,
        "thumburl": ii.get("thumburl") or ii.get("url"),
        "descurl": ii.get("descriptionurl", ""),
        "license": lic,
        "artist": _strip((em.get("Artist", {}) or {}).get("value", "")),
        # categories carry strong semantic tags ("Echocardiograms") → fold into desc
        "desc": (desc + " " + categories).strip()[:280],
        "source": "Wikimedia Commons",
    }


# ── Source: Wikimedia Commons full-text ─────────────────────────────────────
def search_commons(query: str, limit: int = 25) -> list[dict]:
    """Return licensed raster-image candidates for `query`, best-first."""
    params = {
        "action": "query", "format": "json", "generator": "search",
        "gsrsearch": query, "gsrnamespace": "6", "gsrlimit": str(limit),
        "prop": "imageinfo|categories", "cllimit": "20",
        "iiprop": "url|size|extmetadata|mime", "iiurlwidth": str(_THUMB_W),
    }
    try:
        data = _get_json(_API, params)
    except Exception:
        return []
    out = []
    for p in (data.get("query", {}).get("pages", {}) or {}).values():
        ii = (p.get("imageinfo") or [{}])[0]
        cats = " ".join(c.get("title", "").replace("Category:", "")
                        for c in (p.get("categories") or []))
        c = _candidate(p.get("title", ""), ii, cats)
        if c:
            out.append(c)
    return out


# ── Source: the topic's Wikipedia ARTICLE images (high relevance, token-free) ─
# Images editors place in the article ABOUT the topic are relevant by construction
# — the single strongest free relevance signal. We find the best medical article
# for the query, take its embedded images, and resolve their Commons metadata.
def search_wikipedia_article_images(query: str, articles: int = 2, per: int = 10) -> list[dict]:
    try:
        data = _get_json(_WIKI_API, {
            "action": "query", "format": "json", "generator": "search",
            "gsrsearch": query, "gsrnamespace": "0", "gsrlimit": str(articles),
            "prop": "images", "imlimit": "30"})
    except Exception:
        return []
    art_of = {}
    for p in (data.get("query", {}).get("pages", {}) or {}).values():
        art = p.get("title", "")
        for im in (p.get("images") or []):
            t = im.get("title", "")
            if t.lower().endswith((".jpg", ".jpeg", ".png")):
                art_of.setdefault(t, art)
    if not art_of:
        return []
    out = []
    titles = list(art_of)[:30]
    for i in range(0, len(titles), 40):
        batch = titles[i:i + 40]
        try:
            info = _get_json(_API, {
                "action": "query", "format": "json", "titles": "|".join(batch),
                "prop": "imageinfo|categories", "cllimit": "20",
                "iiprop": "url|size|extmetadata|mime", "iiurlwidth": str(_THUMB_W)})
        except Exception:
            continue
        for p in (info.get("query", {}).get("pages", {}) or {}).values():
            ii = (p.get("imageinfo") or [{}])[0]
            cats = " ".join(c.get("title", "").replace("Category:", "")
                            for c in (p.get("categories") or []))
            c = _candidate(p.get("title", ""), ii, cats)
            if c:
                c["source"] = f"Wikipedia · {art_of.get(p.get('title',''), '')}"[:70]
                c["from_article"] = True
                out.append(c)
    return out[:per]


# ── Source: Openverse (CC aggregator) — commercial-safe licenses only ───────
_OV_API = "https://api.openverse.org/v1/images/"


def search_openverse(query: str, limit: int = 12) -> list[dict]:
    """Second source for recall on image-poor topics. Restricted at the API to
    cc0/pdm/by/by-sa (commercial-usable, modifiable) and re-checked locally."""
    params = {"q": query, "license": "cc0,pdm,by,by-sa",
              "page_size": str(limit), "mature": "false"}
    url = _OV_API + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": _UA})
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            data = json.loads(r.read().decode("utf-8"))
    except Exception:
        return []
    out = []
    for c in data.get("results", []) or []:
        lic = (c.get("license") or "").lower()
        parts = set(lic.split("-"))
        if "nc" in parts or "nd" in parts:           # belt-and-braces
            continue
        w, h = c.get("width") or 0, c.get("height") or 0
        if w and h and min(w, h) < _MIN_SIDE:
            continue
        ext = (c.get("filetype") or "").lower()
        if ext and ext not in ("jpg", "jpeg", "png"):
            continue
        lic_label = f"CC {lic.upper()} {c.get('license_version','')}".strip() \
            if lic not in ("cc0", "pdm") else lic.upper()
        out.append({
            "title": c.get("title") or "",
            "thumburl": c.get("url"),
            "descurl": c.get("foreign_landing_url", ""),
            "license": lic_label,
            "artist": c.get("creator") or "",
            "desc": (c.get("title") or "")[:200],
            "source": c.get("source") or "Openverse",
        })
    return out


def _lexical_score(cand: dict, spec: dict) -> int:
    """How many of the slide's key terms the file's own title/description shares.
    Used to RANK candidates (lexical matches verified first) — never to exclude,
    since Commons filenames are often abbreviated (so the vision gate decides)."""
    must = _must_terms(spec)
    if not must:
        return 0
    blob = (cand.get("title", "") + " " + cand.get("desc", "")).lower()
    have = _terms(blob)
    score = len(must & have)
    # partial/substring credit for abbreviated filenames (capno ~ capnography)
    for t in must:
        if t not in have and (t[:5] in blob or t in blob):
            score += 1
    return score


def _download(url: str, dest: Path) -> Path | None:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": _UA})
        with urllib.request.urlopen(req, timeout=30) as r:
            blob = r.read()
        if len(blob) < _MIN_BYTES:
            return None
        dest.write_bytes(blob)
        return dest
    except Exception:
        return None


def _slug(s: str) -> str:
    s = re.sub(r"^File:", "", s)
    s = "".join(c if c.isalnum() else "_" for c in s)
    return re.sub(r"_+", "_", s).strip("_")[:80] or "img"


def make_source_fn(bank_dir, max_candidates: int = 5):
    """Return a source_fn(spec) that yields LICENSED candidate file paths (a
    generator), best-first, already downloaded into bank_dir. images.ensure()
    pairs each with verify_fn and stops at the first that passes."""
    bank = Path(bank_dir)
    bank.mkdir(parents=True, exist_ok=True)

    def source_fn(spec: dict):
        # Gather from the STRONGEST source first — the topic's Wikipedia article
        # images (relevant by construction) — then full-text Commons + Openverse
        # across query variants. Dedup, then rank article-images first.
        cands, seen = [], set()
        variants = _query_variants(spec)
        for q in variants[:2]:                       # article lookup on the top queries
            for c in search_wikipedia_article_images(q):
                t = (c.get("title", "") + "|" + (c.get("thumburl") or "")).lower()
                if c.get("thumburl") and t not in seen:
                    seen.add(t); cands.append(c)
        for q in variants:
            for c in search_commons(q, limit=20) + search_openverse(q, limit=10):
                t = (c.get("title", "") + "|" + (c.get("thumburl") or "")).lower()
                if c.get("thumburl") and t not in seen:
                    seen.add(t); cands.append(c)
        # Drop clearly off-domain (genital/urological) candidates up front — 0 tokens,
        # before ranking/download/vision. Keeps a penile ultrasound off a fascia slide.
        domain = spec.get("domain", "")
        cands = [c for c in cands
                 if not _off_domain(c.get("title", "") + " " + c.get("desc", ""), domain)]
        # RELEVANCE-first: rank by specific-term match so the most on-topic image is
        # tried first (a real cath image beats a generic ICU photo), article images
        # and broader lexical score only as tie-breakers.
        cands.sort(key=lambda c: (-_cand_specific(c, spec),
                                  -int(bool(c.get("from_article"))),
                                  -_lexical_score(c, spec)))
        for c in cands[:max_candidates]:
            ext = ".png" if c["thumburl"].lower().split("?")[0].endswith(".png") else ".jpg"
            dest = bank / (_slug(c["title"]) + ext)
            path = dest if dest.exists() and dest.stat().st_size >= _MIN_BYTES \
                else _download(c["thumburl"], dest)
            if not path:
                continue
            META[str(path)] = {
                "license": c["license"], "artist": c["artist"],
                "title": _strip(c["title"]).replace("File:", ""),
                "descurl": c["descurl"], "desc": c["desc"],
                "source": c.get("source", "Wikimedia Commons"),
                "from_article": bool(c.get("from_article")),
            }
            yield str(path)

    return source_fn


_GENERIC = {"care", "self care", "health care", "healthcare", "child", "children",
            "baby", "infant", "patient", "hospital", "medical", "treatment",
            "nursing", "support", "team", "safety", "quality"}

# Deterministic off-domain reject (0 tokens): genital / urological / reproductive
# images are almost never relevant to a non-uro/gyn course, yet a generic query
# ("deep fascia", "Doppler vessel", "scar ultrasound") keeps matching them. Drop
# them before the vision gate — UNLESS the course itself is about that region.
_OFFDOMAIN = re.compile(
    r"\b(penis|penile|peyronie|circumcis|foreskin|scrotum|scrotal|testic|testis|"
    r"epididym|hydrocele|nuck|vagina|vaginal|vulva|labia|clitor|uterus|uterine|"
    r"cervix|cervical os|endometri|ovary|ovarian|prostate|erectile|dapivirine|prep)\b",
    re.I)
_OFFDOMAIN_OK = ("urolog", "gynec", "obstet", "pelvic", "genito", "reproduct", "sexual")


def _off_domain(text: str, domain: str) -> bool:
    d = (domain or "").lower()
    if any(k in d for k in _OFFDOMAIN_OK):   # the course IS about that region → keep
        return False
    # normalize slug separators (_ / -) to spaces so word-boundaries fire on both
    # filenames and titles ("erect_penis_with" → "erect penis with")
    norm = re.sub(r"[_\-]+", " ", text or "")
    return bool(_OFFDOMAIN.search(norm))


def _cand_specific(cand: dict, spec: dict) -> int:
    """Specific-term relevance of a candidate dict (used to RANK before download).
    Mirrors _agent_score but on the raw candidate metadata."""
    have = _terms(cand.get("title", "") + " " + cand.get("desc", ""))
    want = _must_terms(spec) | _terms(spec.get("query", ""))
    specific = {w for w in want if len(w) >= 4 and w not in _WEAK and w not in _GENERIC}
    return len(specific & have)


def _shorten(primary: str) -> list:
    """Progressively broader forms of `primary`: its first 2 and 3 SPECIFIC words,
    with filler/modality words ("diagram", "heart", "view") dropped."""
    words = [w for w in re.findall(r"[a-zA-Z][a-zA-Z\-]{2,}", primary or "")
             if w.lower() not in _WEAK]
    return [" ".join(words[:n]) for n in (2, 3) if len(words) >= n]


def _query_variants(spec: dict) -> list[str]:
    """Primary query plus CONSERVATIVE fallbacks. Only specific, multi-word medical
    phrases widen the search — generic terms ("care", "child") are skipped, because
    they pull off-topic junk that wastes the (token-costing) vision gate.

    Commons/Openverse full-text matches every word, so each extra one shrinks the
    result set toward nothing ("fetal circulation diagram ductus arteriosus" → 0
    candidates; "fetal circulation" → 22). The primary is therefore ALWAYS also
    searched in shortened form. Breadth is safe here: relevance ranking,
    `_off_domain` and the vision gate still decide what reaches a slide.

    The specialty deliberately does NOT go in the query. Anchoring it there
    ("ductus arteriosus pediatric cardiology") returns 0 every time — it only
    displaced a variant that works. `domain` earns its keep in the filters."""
    out, seen = [], set()

    def add(q):
        if isinstance(q, (list, tuple)):   # a list-valued query/must_show → each item
            for item in q:
                add(item)
            return
        q = (str(q) if q else "").strip()
        if (q and q.lower() not in seen and q.lower() not in _GENERIC
                and len(q.split()) >= 2):
            seen.add(q.lower()); out.append(q)

    primary = _query(spec)
    add(primary)               # the model's query, as written
    for b in _shorten(primary):
        add(b)                 # …and broader forms of it, so a long query still hits
    add(spec.get("query"))     # remaining variants when `query` is a list
    add(spec.get("must_show")) # only specific phrases, not single generic words
    add(spec.get("anatomy", ""))
    return out[:4]


# ── Verify: vision gate via the local Claude CLI ───────────────────────────
def vision_verify(path: str, spec: dict) -> dict:
    """Ask the vision model whether `path` truly depicts what the slide needs.
    Returns {ok, confidence, caption}. Fails closed on any error (quality > fill)."""
    if not _CLI.exists():
        return {"ok": False, "confidence": 0, "caption": ""}
    topic = _query(spec)
    hint = spec.get("must_show")
    hint = ", ".join(hint) if isinstance(hint, list) else (hint or "")
    domain = (spec.get("domain") or "").strip()
    domain_rule = (
        f" This slide is from a course on {domain.upper()}. REJECT the image if it does "
        f"NOT belong to {domain} — e.g. it depicts a different body region, a different "
        f"organ, or a different specialty (for example genital/urological images, "
        f"unrelated surgery, or ventilator/ICU equipment when the course is about nerve "
        f"blocks), EVEN IF it is a genuine, high-quality medical image.\n"
        if domain else "")
    prompt = (
        f"Use the Read tool to view the image at {path}.\n"
        f"It will illustrate a medical teaching slide about: \"{topic}\""
        + (f" (ideally depicting {hint})" if hint else "") + ".\n"
        + domain_rule +
        "Judge RELEVANCE and accuracy: is this a real, medically accurate image that "
        "would reasonably illustrate that topic FOR THIS COURSE? A clinical/anatomical "
        "PHOTOGRAPH, an imaging SCAN, OR a clear medical/anatomical DIAGRAM all qualify — "
        "it does NOT need every detail, just be on-topic, on-specialty and correct.\n"
        "Reject if: it shows the wrong subject/anatomy or a different body region; it is "
        "off-specialty (see above); it is non-medical; it is a pure data chart/graph, a "
        "text page, a book/journal cover, a logo, or a screenshot of text; it is clearly "
        "mislabeled; or it has a prominent watermark.\n"
        'Reply with ONLY compact JSON: '
        '{"ok": true|false, "confidence": 0.0-1.0, "caption": "<=12 word factual description"}'
    )
    try:
        proc = subprocess.run(
            [str(_CLI), "-p", prompt, "--allowedTools", "Read",
             "--output-format", "json", "--model", _VISION_MODEL],
            capture_output=True, text=True, timeout=150)
        raw = proc.stdout
        try:
            cli = json.loads(raw)
            raw = cli.get("result", raw)
            try:
                import metrics
                metrics.record_cli("image_vision", cli)   # vision tokens + cost
            except Exception:
                pass
        except json.JSONDecodeError:
            pass
        m = re.search(r"\{.*\}", raw, re.DOTALL)
        verdict = json.loads(m.group(0)) if m else {"ok": False}
    except Exception:
        return {"ok": False, "confidence": 0, "caption": ""}
    return {"ok": bool(verdict.get("ok")),
            "confidence": float(verdict.get("confidence", 0) or 0),
            "caption": str(verdict.get("caption", ""))[:120]}


def make_verify_fn(min_conf: float = 0.55):
    """Return a verify_fn(file, spec)->bool that runs the vision gate and records
    the caption/credit into META for images.py to persist."""
    def verify_fn(path: str, spec: dict) -> bool:
        v = vision_verify(path, spec)
        if v["ok"] and v["confidence"] >= min_conf:
            META.setdefault(str(path), {})
            META[str(path)]["caption"] = v["caption"]
            META[str(path)]["confidence"] = v["confidence"]
            return True
        return False
    return verify_fn


# A medical "anchor" must appear in the candidate's own metadata, so a coincidental
# word match (e.g. a military photo captioned "…collaborate on pressure…") can't be
# embedded in a clinical deck. This is the token-free agent's safety net.
_MEDICAL = set((
    "anatomy anatomical anatomic artery arteries arterial vein venous cardiac heart "
    "valve valvular aortic aorta mitral tricuspid pulmonary pulmonic ventricle ventricular "
    "atrial atrium myocardium myocardial coronary echocardiogram echocardiography echo "
    "doppler ultrasound sonography sonographic catheter catheterization angiography angiogram "
    "radiograph radiography radiology histology histological histopathology micrograph "
    "physiology physiological hemodynamic hemodynamics electrocardiogram ecg ekg waveform "
    "stenosis regurgitation ejection systole diastole systolic diastolic perfusion shunt "
    "septal septum annulus gradient ventriculogram lesion infarction ischemia clinical "
    "patient diagnosis disease syndrome tomography radiograph scan biopsy specimen organ "
    "lung renal hepatic cerebral neonatal pediatric airway intubation ventilator monitor").split())


def _has_medical(path: str) -> bool:
    m = META.get(str(path), {})
    return bool(_terms(m.get("title", "") + " " + m.get("desc", "")) & _MEDICAL)


# ── Expert anatomical reasoning (the token-free "domain expert") ────────────
# A specific anatomical/structural vocabulary. If a slide names one of these, the
# image MUST name at least one of the SAME ones — so an aortic slide can't get a
# mitral image, and a heart slide can't get an appendix. This is what a human
# expert checks first, encoded as a whole-word set intersection.
_ANATOMY = set((
    # cardiac valves & apparatus
    "aortic aorta mitral tricuspid pulmonic bicuspid valve valvular leaflet leaflets cusp "
    "cusps annulus annular commissure chordae tendineae papillary "
    # chambers, walls, pericardium
    "ventricle ventricular ventricles atrium atrial atria septum septal interventricular "
    "interatrial myocardium myocardial endocardium epicardium pericardium pericardial apex "
    "lv rv la ra lvot rvot outflow "
    # great vessels & coronaries
    "coronary coronaries artery arterial arteries vein veins venous vena cava sinus valsalva "
    "sinuses aortic-root root ostia ostium "
    # conduction
    "atrioventricular sinoatrial node bundle purkinje "
    # congenital
    "asd vsd pfo ductus arteriosus fossa ovalis shunt tetralogy coarctation "
    # other organs (so the rule generalises to non-cardiac decks)
    "lung lungs pulmonary bronchus bronchial trachea airway alveolar pleura "
    "kidney renal glomerulus nephron liver hepatic biliary brain cerebral cranial spinal "
    "stomach gastric intestine bowel colon pancreas thyroid").split())

# Mutually-exclusive VALVE identities: if a slide references one valve and the image
# references a DIFFERENT one (and not the slide's), that's a wrong-valve mismatch.
_VALVES = [{"aortic", "aorta"}, {"mitral"}, {"tricuspid"}, {"pulmonic", "bicuspid"}]

# Subjects that must never appear in a human clinical deck (they only ever match by
# coincidence — a bird's respiratory system, a veterinary or non-medical image).
_OFFTOPIC = set((
    "bird birds avian poultry dog dogs canine cat cats feline horse equine bovine cattle "
    "sheep pig porcine fish amphibian reptile insect rodent mouse rat zoo wildlife veterinary "
    "plant botanical flower tree aircraft airplane ship tank military soldier vehicle car "
    "building architecture landscape mountain food recipe sport game logo flag map").split())


def _expert_reject(cand_terms: set, spec_terms: set) -> bool:
    """Return True if an EXPERT would reject this image for the slide: it shows an
    off-topic/animal subject, the wrong valve, or a different organ than the slide."""
    if cand_terms & _OFFTOPIC:                      # animal / non-clinical → never
        return True
    slide_anat = spec_terms & _ANATOMY
    cand_anat = cand_terms & _ANATOMY
    if slide_anat and not (slide_anat & cand_anat):
        return True                                 # slide is anatomical; image shares none
    sv = {i for i, g in enumerate(_VALVES) if spec_terms & g}
    cv = {i for i, g in enumerate(_VALVES) if cand_terms & g}
    if sv and cv and sv.isdisjoint(cv):
        return True                                 # different valve than the slide wants
    return False


def _spec_terms(spec: dict) -> set:
    return _must_terms(spec) | _terms(spec.get("query", "")) | _terms(spec.get("anatomy", ""))


# Words too COMMON to disambiguate a slide — sharing only these with a candidate
# is a coincidence, not relevance (this is what let a BP-cuff photo onto a PCWP
# slide, or a kidney onto a Sinus-of-Valsalva slide). They don't count as a match.
_WEAK = set((
    "pressure blood patient care disease normal adult human medical clinical health "
    "chart image diagram picture photo monitor machine device hospital bed room ward icu "
    "flow rate level test study data method function response mechanism principle technique "
    "assessment management measurement value range sign symptom condition procedure therapy "
    "treatment heart cardiac cardiovascular cardiology chest body system model type view "
    "analysis structure size effect change state phase index score curve graph line").split())


def _agent_score(path: str, spec: dict) -> int:
    """Token-free relevance = how many of the slide's SPECIFIC terms appear as whole
    words in the candidate's own title/description. Generic medical words (pressure,
    blood, patient, heart…) are excluded, so a candidate must share the actual
    subject (e.g. 'wedge', 'valsalva', 'chordae') — coincidental matches score 0."""
    m = META.get(str(path), {})
    have = _terms(m.get("title", "") + " " + m.get("desc", ""))
    want = _must_terms(spec) | _terms(spec.get("query", ""))
    specific = {w for w in want if len(w) >= 4 and w not in _WEAK and w not in _GENERIC}
    return len(specific & have)


def _set_caption_from_meta(path: str):
    m = META.setdefault(str(path), {})
    m["caption"] = (m.get("desc") or m.get("title") or "").strip()[:90]


def make_agent_verify_fn(min_score: int = 2):
    """Option 1 — the token-free AGENT gate. Accepts a candidate only when ≥2 of the
    slide's medical terms appear as whole words in the source metadata — strict, so
    it embeds fewer images but never an off-topic one. No vision call → ZERO tokens."""
    def verify_fn(path: str, spec: dict) -> bool:
        m = META.get(str(path), {})
        if not _has_medical(path):          # no medical content → never embed
            return False
        ct = _terms(m.get("title", "") + " " + m.get("desc", ""))
        st = _spec_terms(spec)
        # EXPERT gate: reject animal/off-topic, wrong valve, or wrong organ outright.
        if _expert_reject(ct, st):
            return False
        # Then require ≥2 specific-term matches (two of the slide's real subjects),
        # so only genuinely on-topic images pass. Article images that already share
        # the slide's ANATOMY are allowed on one precise (≥7-char) subject word.
        if _agent_score(path, spec) >= min_score:
            _set_caption_from_meta(path)
            return True
        if m.get("from_article") and (st & _ANATOMY & ct):
            precise = {w for w in (st & ct)
                       if len(w) >= 7 and w not in _WEAK and w not in _GENERIC}
            if precise:
                _set_caption_from_meta(path)
                return True
        return False
    return verify_fn


def make_hybrid_verify_fn(strong: int = 2, min_conf: float = 0.55):
    """Option 1 + 2 — the agent does the free filtering; AI vision is spent ONLY on
    borderline candidates. Strong metadata matches are accepted token-free; weak
    matches go to the vision gate; no-match is rejected without a vision call —
    so this costs a fraction of the tokens of pure AI."""
    vision = make_verify_fn(min_conf)

    def verify_fn(path: str, spec: dict) -> bool:
        s = _agent_score(path, spec)
        if s >= strong:               # confident lexical match → trust agent (0 tokens)
            _set_caption_from_meta(path)
            return True
        if s >= 1:                    # borderline → let AI confirm (tokens)
            return vision(path, spec)
        return False                  # no signal → skip (0 tokens)
    return verify_fn


def credit_line(path: str) -> str:
    """Human-readable image credit for the slide footer, from harvested metadata."""
    m = META.get(str(path), {})
    bits = []
    if m.get("caption"):
        bits.append(m["caption"].rstrip("."))
    src = m.get("title", "")
    by = f" by {m['artist']}" if m.get("artist") else ""
    lic = m.get("license", "")
    source = m.get("source", "Wikimedia Commons")
    tail = " · ".join(x for x in [f"{src}{by}".strip(), lic, f"{source} · educational use"] if x)
    if tail:
        bits.append(tail)
    return "Image: " + "; ".join(bits) if bits else ""
