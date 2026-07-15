"""Odin v2 — image bank + verified-asset cache.

Correct, fast images across modules without re-sourcing or re-verifying the same
concept. A content slide carries an `image_spec` {anatomy, modality, view}; this
module resolves it to a VERIFIED asset on disk. The verdict + filename are cached
in a manifest keyed by (anatomy|modality|view), so a concept verified once (e.g.
"aortic valve · TTE · parasternal-long-axis") is reused forever — the single
biggest reason longer/▸more decks stay fast.

Sourcing + vision-verification are pluggable hooks (source_fn / verify_fn); until
wired, a slide with no cached asset simply falls back to the gold pearl layout in
render.py, so a deck never blocks on an image.

    from images import resolve, remember, attach_images
    path = resolve({"anatomy": "aortic valve", "modality": "TTE", "view": "PLAX"})
"""
import json
import os
from pathlib import Path

BANK_DIR = Path(os.environ.get(
    "ODIN_IMAGE_BANK",
    str(Path(__file__).resolve().parent.parent / "generated" / "image_bank")))
BANK_DIR.mkdir(parents=True, exist_ok=True)
MANIFEST = BANK_DIR / "manifest.json"

# Optional gold image library to reuse (images verified by earlier decks). Defaults
# to a repo-relative folder so a fresh checkout has no machine-specific path; point
# ODIN_ENGINE_IMG at an external library to reuse it. Missing dir = harmless (a miss
# just triggers fresh web sourcing).
ENGINE_IMG = os.environ.get(
    "ODIN_ENGINE_IMG",
    str(Path(__file__).resolve().parent / "assets" / "images"))

_MIN_BYTES = 3000


def _key(spec: dict) -> str:
    # Include `query` so query-driven specs don't collide on a shared `modality`
    # (e.g. two different "clinical photo" slides must map to two different images).
    parts = [str(spec.get(k, "")).strip().lower()
             for k in ("anatomy", "modality", "view", "query")]
    key = "|".join(p for p in parts if p)
    return key or str(spec.get("title", "")).strip().lower()


# In-memory manifest cache. resolve()/resolve_entry()/ensure() call _load() many
# times per deck (once per slide, plus once per source candidate), and the manifest
# grows without bound as concepts are verified "forever". Re-reading + re-parsing
# the whole file every call is pure waste, so we cache the parsed dict keyed by the
# file's mtime — an external edit (different mtime) is still picked up, so behaviour
# is unchanged; only the redundant disk reads are removed.
_CACHE: dict = {"mtime": None, "data": None}


def _load() -> dict:
    try:
        mtime = MANIFEST.stat().st_mtime_ns
    except OSError:
        return {}                       # no manifest yet → empty (nothing to cache)
    if _CACHE["data"] is not None and _CACHE["mtime"] == mtime:
        return _CACHE["data"]           # unchanged on disk → serve the parsed copy
    try:
        data = json.loads(MANIFEST.read_text())
    except Exception:
        data = {}
    _CACHE["mtime"], _CACHE["data"] = mtime, data
    return data


def _save(m: dict):
    MANIFEST.write_text(json.dumps(m, indent=2, ensure_ascii=False))
    # keep the cache hot + consistent with what we just wrote
    try:
        _CACHE["mtime"], _CACHE["data"] = MANIFEST.stat().st_mtime_ns, m
    except OSError:
        _CACHE["mtime"] = None          # force a reload on next _load()


def _abspath(file: str) -> str | None:
    """Resolve a bank filename to a real path: bank dir first, then engine library."""
    if not file:
        return None
    if os.path.isabs(file) and os.path.exists(file):
        return file
    for base in (BANK_DIR, ENGINE_IMG):
        p = os.path.join(str(base), file)
        if os.path.exists(p) and os.path.getsize(p) >= _MIN_BYTES:
            return p
    return None


def resolve(spec: dict) -> str | None:
    """Return an absolute path to a VERIFIED asset for this spec, else None."""
    if not spec:
        return None
    entry = _load().get(_key(spec))
    if entry and entry.get("verified"):
        return _abspath(entry.get("file", ""))
    return None


def remember(spec: dict, file: str, verified: bool = True, caption: str = "",
             credit: str = "", note: str = ""):
    """Cache a sourced+verified asset (+ its caption/credit) so this concept is
    instant — and free — next time, in this deck or any future one."""
    m = _load()
    m[_key(spec)] = {"file": file, "verified": bool(verified),
                     "caption": caption, "credit": credit, "note": note,
                     "anatomy": spec.get("anatomy"), "modality": spec.get("modality"),
                     "view": spec.get("view")}
    _save(m)


def resolve_entry(spec: dict) -> dict | None:
    """Return the full cached entry {path, caption, credit} for a verified spec."""
    if not spec:
        return None
    entry = _load().get(_key(spec))
    if entry and entry.get("verified"):
        path = _abspath(entry.get("file", ""))
        if path:
            return {"path": path, "caption": entry.get("caption", ""),
                    "credit": entry.get("credit", "")}
    return None


def ensure(spec: dict, source_fn=None, verify_fn=None, meta_fn=None, skip=None) -> dict | None:
    """Cache-first asset acquisition, returning {path, caption, credit} or None.

    On a miss, source_fn(spec) yields candidate file paths best-first; each is run
    through verify_fn(file, spec) (the vision gate) until ONE passes. meta_fn(path)
    supplies the credit line. The verdict + metadata are cached so the concept is
    never re-sourced or re-verified. `skip` = paths already used in this deck (a
    cache hit among them is ignored so a fresh image is sourced instead)."""
    hit = resolve_entry(spec)
    if hit and not (skip and hit.get("path") in skip):
        return hit
    if not source_fn:
        return None
    cands = source_fn(spec)
    if isinstance(cands, str):
        cands = [cands]
    for file in (cands or []):
        if not file:
            continue
        if verify_fn is None or verify_fn(file, spec):
            caption = ""
            credit = meta_fn(file) if meta_fn else ""
            remember(spec, file, verified=True, caption=caption, credit=credit)
            return {"path": _abspath(file) or file, "caption": caption, "credit": credit}
    return None


def attach_images(deck: dict, source_fn=None, verify_fn=None, meta_fn=None, say=None,
                  target: int = 12, max_verify_calls: int | None = 50,
                  should_cancel=None) -> dict:
    """Walk a deck; for each slide carrying an `image_spec`, set `image` (+ credit)
    to a verified asset (cache-first). Stops sourcing NEW images once `target` is
    reached (remaining slides keep the pearl layout), and caps total vision calls
    at `max_verify_calls` (the token budget). Cache hits are free and unbounded."""
    say = say or (lambda *_: None)
    calls = [0]
    # files already placed on a slide in THIS deck — so the same picture isn't
    # repeated across slides (each slide gets a distinct image).
    used = {sl["image"] for sec in deck.get("sections", [])
            for sl in sec.get("slides", []) if sl.get("image")}

    def budgeted_verify(path, spec):
        if path in used:                     # already on another slide → reject, try next
            return False
        if max_verify_calls is not None and calls[0] >= max_verify_calls:
            return False
        calls[0] += 1
        return verify_fn(path, spec) if verify_fn else True

    hits = misses = verified_now = 0
    for sec in deck.get("sections", []):
        for sl in sec.get("slides", []):
            if should_cancel and should_cancel():
                return {"image_hits": hits, "image_misses": misses,
                        "verified_now": verified_now, "vision_calls": calls[0],
                        "cancelled": True}
            spec = sl.get("image_spec")
            if not spec:
                continue
            hit = resolve_entry(spec)
            cached = hit is not None and hit.get("path") not in used
            # enough fresh images sourced, or out of vision budget → leave as pearl
            if not cached and (hits >= target or
                               (max_verify_calls is not None and calls[0] >= max_verify_calls)):
                misses += 1
                continue
            if not cached:
                # Heartbeat BEFORE the slow part, not just on success. Sourcing a
                # slide is minutes of network + vision; emitting only on a hit means
                # a deck that finds nothing sends nothing, and the caller's SSE
                # stream sits silent until something upstream reaps it as dead.
                say(f"Searching image for: {sl.get('title','')[:44]}…")
            entry = ensure(spec, source_fn, budgeted_verify, meta_fn, skip=used)
            if entry and entry["path"] not in used:
                sl["image"] = entry["path"]
                used.add(entry["path"])
                if entry.get("credit"):
                    sl["image_credit"] = entry["credit"]
                hits += 1
                if not cached:
                    verified_now += 1
                    say(f"Image ✓ {hits}: {sl.get('title','')[:46]}")
            else:
                misses += 1
    return {"image_hits": hits, "image_misses": misses,
            "verified_now": verified_now, "vision_calls": calls[0]}


def attach_auto(deck: dict, say=None, mode: str = "agent", min_images: int = 8,
                target: int = 12, max_candidates: int = 6, max_verify_calls: int = 50,
                should_cancel=None) -> dict:
    """Fully-wired image attachment: licensed harvest + relevance gate + bank cache,
    with a GUARANTEED FLOOR of `min_images` per deck.

    mode:
      'agent' — token-free relevance (source metadata + local scoring). ZERO tokens.
      'ai'    — Claude vision verification of every candidate (most accurate; tokens).
      'both'  — agent filters for free; AI vision only confirms borderline (few tokens).

    The floor is enforced cheapest-first: the chosen mode runs first, then — only if
    it came up short — AI vision tops up the remaining slides until `min_images` is
    reached (so 'agent' stays free whenever it can find enough on its own).
    """
    say = say or (lambda *_: None)
    import imagesource as src  # licensed-source + relevance/vision hooks
    # the token-free agent can afford to inspect more candidates per slide (no
    # tokens), which lifts its recall toward the floor on its own.
    cand_n = 10 if mode in ("agent", "both") else max_candidates
    source_fn = src.make_source_fn(BANK_DIR, max_candidates=cand_n)

    def run(verify, budget, tgt):
        return attach_images(deck, source_fn=source_fn, verify_fn=verify,
                             meta_fn=src.credit_line, say=say, target=tgt,
                             max_verify_calls=budget, should_cancel=should_cancel)

    if mode == "ai":
        stats = run(src.make_verify_fn(), max_verify_calls, target)
    elif mode == "both":
        stats = run(src.make_hybrid_verify_fn(), max_verify_calls, target)
    else:  # agent (default) — token-free, no vision budget
        stats = run(src.make_agent_verify_fn(), None, target)

    hits = stats.get("image_hits", 0)
    # Enforce the ≥min_images floor: if the free/primary pass fell short, AI vision
    # tops up the still-empty slides (already-found images resolve from cache, so
    # only the shortfall costs tokens). Skipped if AI was already the primary mode.
    if hits < min_images and mode != "ai" and not stats.get("cancelled"):
        say(f"{hits} images so far — topping up with AI to reach {min_images}…")
        top = run(src.make_verify_fn(), max(20, (min_images - hits) * 5), min_images)
        if top.get("cancelled"):
            return top
        stats["image_hits"] = top.get("image_hits", hits)
        stats["topped_up"] = True
        stats["vision_calls"] = stats.get("vision_calls", 0) + top.get("vision_calls", 0)
    return stats


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "stats":
        m = _load()
        print(json.dumps({"bank_dir": str(BANK_DIR), "engine_img": ENGINE_IMG,
                          "cached_concepts": len(m),
                          "verified": sum(1 for v in m.values() if v.get("verified"))}, indent=2))
