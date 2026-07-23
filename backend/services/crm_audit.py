"""Append-only audit log of CRM writes — who pushed / linked what, and when.

One JSONL line per action (push, link, unlink), mirroring the metrics.jsonl
pattern already used in the engine. Never raises into the caller — an audit
failure must not break a push.
"""
import json
from datetime import datetime

import paths
from logs import get_logger

log = get_logger(__name__)
AUDIT = paths.GEN_DIR / "crm_audit.jsonl"


def record(action: str, actor: str | None, odin_course_id: str, course_title: str,
           crm_course_id=None, created: dict | None = None, mapped: dict | None = None,
           ok: bool = True, errors: list | None = None) -> dict:
    """Append one audit event. `actor` is the acting user's email."""
    entry = {
        "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "action": action,
        "actor": actor or "—",
        "odin_course_id": odin_course_id,
        "course_title": course_title,
        "crm_course_id": crm_course_id,
        "ok": ok,
    }
    if created is not None:
        entry["created"] = created
    if mapped is not None:
        entry["mapped"] = mapped
    if errors:
        entry["errors"] = errors[:10]
    try:
        with AUDIT.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        log.exception("crm audit write failed")
    return entry


def recent(limit: int = 300) -> list[dict]:
    """Most-recent-first list of audit events."""
    if not AUDIT.exists():
        return []
    out = []
    try:
        for line in AUDIT.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except Exception:
                pass
    except Exception:
        return []
    return list(reversed(out))[:limit]
