"""Odin v2 — environment preflight ("doctor").

One place that answers "will this machine actually generate a deck?" — so a fresh
checkout fails LOUDLY and CLEARLY at startup instead of deep inside a render. Each
check is best-effort and never raises; the result is logged at startup and exposed
at /api/preflight for the UI/ops.

Checks:
  claude CLI   — required for Claude-backed generation (auto-detected binary)
  libreoffice  — required: PPTX -> PDF conversion (`soffice`/`libreoffice`)
  pdfinfo      — optional: PDF page counts (poppler); render still works without it
  mongodb      — required only for accounts/roles; generation works without it
"""
import shutil

import enginepath  # noqa: F401  (sets sys.path for engine imports)
import generate as gen

import db as mongodb
from config import settings
from logs import get_logger

log = get_logger(__name__)


def _which(*names):
    """First of `names` found on PATH, else None."""
    for n in names:
        p = shutil.which(n)
        if p:
            return p
    return None


def check_environment() -> list[dict]:
    """Return a list of {name, ok, required, detail} checks. Never raises."""
    checks = []

    # Claude CLI (deck generation shells out to it)
    try:
        cli = gen._CLI
        checks.append({
            "name": "claude CLI",
            "ok": bool(cli) and cli.exists(),
            "required": True,
            "detail": str(cli) if cli else "not found — set ODIN_CLI or install the Claude extension",
        })
    except Exception as e:  # pragma: no cover - defensive
        checks.append({"name": "claude CLI", "ok": False, "required": True, "detail": f"error: {e}"})

    # LibreOffice — PPTX -> PDF
    soffice = _which("soffice", "libreoffice")
    checks.append({
        "name": "libreoffice",
        "ok": bool(soffice),
        "required": True,
        "detail": soffice or "not found — install libreoffice (PPTX→PDF conversion)",
    })

    # poppler pdfinfo — page counts (optional)
    pdfinfo = _which("pdfinfo")
    checks.append({
        "name": "pdfinfo",
        "ok": bool(pdfinfo),
        "required": False,
        "detail": pdfinfo or "not found — install poppler-utils (only for PDF page counts)",
    })

    # MongoDB — accounts/roles (optional for generation)
    if settings.mongo_enabled:
        try:
            st = mongodb.status()
            ok = bool(st.get("connected")) if isinstance(st, dict) else bool(st)
        except Exception:
            ok = False
        checks.append({
            "name": "mongodb",
            "ok": bool(ok),
            "required": False,
            "detail": f"{settings.mongo_uri}/{settings.mongo_db}" if ok
                      else "unreachable — accounts disabled; generation still works",
        })
    else:
        checks.append({"name": "mongodb", "ok": True, "required": False, "detail": "disabled (ODIN_MONGO=0)"})

    return checks


def log_report() -> list[dict]:
    """Run the checks and log a concise report. Returns the checks (for reuse)."""
    checks = check_environment()
    for c in checks:
        mark = "OK " if c["ok"] else ("!! " if c["required"] else " ~ ")
        level = log.info if c["ok"] or not c["required"] else log.warning
        level("preflight %s %-12s %s", mark, c["name"], c["detail"])
    missing_required = [c["name"] for c in checks if c["required"] and not c["ok"]]
    if missing_required:
        log.warning("preflight: missing REQUIRED dependencies: %s — generation will fail "
                    "until these are installed/configured.", ", ".join(missing_required))
    return checks
