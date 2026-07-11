"""Odin v2 — usage & quality metrics.

Append-only event log (one JSON object per line) plus an aggregator for the
monitoring dashboard. Every LLM/vision call records the REAL usage the Claude
CLI returns (input/output/cache tokens + cost), tagged with the stage it was
spent on (parse · shell · section · repair · image_specs · image_vision) and the
course/sub-module context. Deck-completion events add quality + image stats.

Nothing here is on the hot path's critical correctness — all writes are
best-effort and never raise into generation.
"""
import json
import os
import threading
from datetime import datetime
from pathlib import Path

_FILE = Path(os.environ.get(
    "ODIN_METRICS_FILE",
    str(Path(__file__).resolve().parent.parent / "generated" / "metrics.jsonl")))
_LOCK = threading.Lock()

# Current run context, set by the backend before a generation/parse so every
# call logged during it is attributed to the right course + sub-module.
CONTEXT: dict = {}


def set_context(**kw):
    CONTEXT.clear()
    CONTEXT.update({k: v for k, v in kw.items() if v is not None})


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def record(stage: str, usage: dict | None = None, cost: float = 0.0,
           ms: int = 0, **extra):
    """Append one metrics event. `usage` is the CLI's usage block."""
    u = usage or {}
    ev = {
        "t": _now(), "stage": stage,
        "course_id": CONTEXT.get("course_id"),
        "course": CONTEXT.get("course"),
        "subnum": CONTEXT.get("subnum"),
        "in": int(u.get("input_tokens", 0) or 0),
        "out": int(u.get("output_tokens", 0) or 0),
        "cache_read": int(u.get("cache_read_input_tokens", 0) or 0),
        "cache_create": int(u.get("cache_creation_input_tokens", 0) or 0),
        "cost": round(float(cost or 0), 6),
        "ms": int(ms or 0),
    }
    ev.update(extra)
    try:
        _FILE.parent.mkdir(parents=True, exist_ok=True)
        with _LOCK, open(_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(ev, ensure_ascii=False) + "\n")
    except Exception:
        pass


def record_cli(stage: str, data: dict, ms: int = 0):
    """Convenience: pull usage/cost out of a parsed CLI result object."""
    if not isinstance(data, dict):
        return
    record(stage, usage=data.get("usage"),
           cost=data.get("total_cost_usd", 0),
           ms=data.get("duration_ms", ms) or ms)


# ── Aggregation for /api/metrics ───────────────────────────────────────────
def _read() -> list:
    if not _FILE.exists():
        return []
    out = []
    try:
        for line in _FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except Exception:
                    pass
    except Exception:
        pass
    return out


def _blank():
    return {"in": 0, "out": 0, "cache_read": 0, "cache_create": 0,
            "cost": 0.0, "ms": 0, "calls": 0}


def _add(acc, e):
    acc["in"] += e.get("in", 0)
    acc["out"] += e.get("out", 0)
    acc["cache_read"] += e.get("cache_read", 0)
    acc["cache_create"] += e.get("cache_create", 0)
    acc["cost"] += e.get("cost", 0.0)
    acc["ms"] += e.get("ms", 0)
    acc["calls"] += 1


def avg_deck_ms(default: int = 270_000) -> int:
    """Mean real wall-clock time per completed deck, from logged 'deck' events.

    Powers the Course-outline generation-time estimate. Falls back to `default`
    (~4.5 min) until at least one deck has been generated, then self-corrects as
    real runs accumulate. Best-effort — never raises."""
    try:
        vals = [int(e.get("ms") or 0) for e in _read()
                if e.get("stage") == "deck" and (e.get("ms") or 0) > 0]
        return round(sum(vals) / len(vals)) if vals else default
    except Exception:
        return default


def summarize(since: str | None = None) -> dict:
    """Aggregate the event log into the shape the dashboard renders. If `since`
    (a 'YYYY-MM-DD HH:MM:SS' string) is given, only events at/after it are counted
    — this is how the dashboard's Reset ('monitor from now') works."""
    events = _read()
    if since:
        events = [e for e in events if (e.get("t", "") >= since)]
    today = datetime.now().strftime("%Y-%m-%d")
    totals, totals_today = _blank(), _blank()
    by_stage, by_deck, by_course = {}, {}, {}
    decks = {}          # (course_id, subnum) -> latest deck-summary event
    parse_cached = 0    # parses served from cache (0-token)

    for e in events:
        st = e.get("stage", "?")
        if st == "parse_cached":
            parse_cached += 1
            continue                       # 0-token reuse; counted separately
        if st == "deck":
            decks[(e.get("course_id"), e.get("subnum"))] = e
            continue
        # token-bearing call
        _add(totals, e)
        if (e.get("t", "")[:10] == today):
            _add(totals_today, e)
        _add(by_stage.setdefault(st, _blank()), e)
        key = f"{e.get('subnum') or '?'} · {(e.get('course') or '')[:40]}"
        _add(by_deck.setdefault(key, _blank()), e)
        c = e.get("course") or "(unknown)"
        _add(by_course.setdefault(c, _blank()), e)

    # attach deck-summary (quality + images) onto by_deck rows
    deck_rows = []
    for d in decks.values():
        key = f"{d.get('subnum') or '?'} · {(d.get('course') or '')[:40]}"
        spend = by_deck.get(key, _blank())
        deck_rows.append({
            "subnum": d.get("subnum"), "course": d.get("course"),
            "slides": d.get("slides"), "cite_pct": d.get("cite_pct"),
            "num_pct": d.get("num_pct"), "pearl_pct": d.get("pearl_pct"),
            "images": d.get("images"), "ok": d.get("ok"),
            "warnings": d.get("warnings"), "repairs": d.get("repairs"),
            "quality": d.get("quality"), "secs": round((d.get("ms") or 0) / 1000),
            "tokens": spend["in"] + spend["out"] + spend["cache_read"] + spend["cache_create"],
            "cost": round(spend["cost"], 4),
        })
    deck_rows.sort(key=lambda r: r.get("subnum") or "")

    def rnd(d):
        d = dict(d); d["cost"] = round(d["cost"], 4); return d

    return {
        "totals": rnd(totals), "today": rnd(totals_today),
        "by_stage": {k: rnd(v) for k, v in sorted(by_stage.items())},
        "by_course": {k: rnd(v) for k, v in sorted(by_course.items())},
        "decks": deck_rows,
        "parse_cached": parse_cached,
        "cache_read_tokens": totals["cache_read"],
        "deck_count": len(decks),
        "recent": list(reversed(events[-40:])),
        "since": since,
    }
