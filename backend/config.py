"""Odin v2 — centralized configuration.

One source of truth for every environment-driven setting. Reads an optional
`.env` file at the project root (no extra dependency), then the process
environment (which wins). Import `settings` anywhere:

    from config import settings
    settings.mongo_uri, settings.port, ...
"""
import os
import secrets
from pathlib import Path

# Project root = parent of backend/. `.env` lives there (gitignored).
ROOT = Path(__file__).resolve().parent.parent
_ENV_FILE = ROOT / ".env"


def _load_dotenv(path: Path):
    """Minimal .env loader (KEY=VALUE lines) — avoids a python-dotenv dependency.
    Existing process env vars are NOT overwritten (env wins over the file)."""
    if not path.exists():
        return
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            val = val.strip()
            # Strip an inline comment (space + #) — the .env in this repo writes
            # `KEY=value   # note` throughout, so without this every commented value
            # keeps its note (e.g. "1   # ..."), silently breaking int()/== checks.
            # A leading-quoted value is left alone so a legitimate '#' inside quotes
            # or an unspaced URL fragment survives.
            if val[:1] not in ("'", '"'):
                val = val.split(" #", 1)[0].rstrip()
            key, val = key.strip(), val.strip('"').strip("'")
            os.environ.setdefault(key, val)
    except Exception:
        pass


_load_dotenv(_ENV_FILE)


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return default


class Settings:
    """Typed view over the environment. Instantiated once as `settings`."""
    def __init__(self):
        # server
        self.port = _int("ODIN_PORT", 1201)
        # mongo
        self.mongo_uri = os.environ.get("MONGODB_URI", "mongodb://127.0.0.1:27017")
        self.mongo_db = os.environ.get("MONGODB_DB", "odin")
        self.mongo_enabled = os.environ.get("ODIN_MONGO", "1") != "0"
        # generation
        self.max_concurrent_decks = _int("ODIN_MAX_CONCURRENT_DECKS", 1)
        # auth
        self.session_days = _int("ODIN_SESSION_DAYS", 7)
        # CRM catalog (read-only pull — see services/crm.py)
        self.crm_url = os.environ.get(
            "ODIN_CRM_URL", "https://crm.henryharvin.com/portal-new/api/course/modules")
        self.crm_timeout = _int("ODIN_CRM_TIMEOUT", 120)
        # CRM push (write — see services/crm_push.py). `enabled` is a hard interlock:
        # while 0, the push endpoint can only DRY-RUN, so an accidental click can
        # never create rows in a live CRM. Flip to 1 to let real POSTs go out.
        self.crm_push_base = os.environ.get(
            "ODIN_CRM_PUSH_BASE", "https://crm.henryharvin.com/portal-new/api")
        self.crm_push_enabled = os.environ.get("ODIN_CRM_PUSH_ENABLED", "0") == "1"
        self.crm_push_timeout = _int("ODIN_CRM_PUSH_TIMEOUT", 30)
        # Bearer token for the CRM write endpoints (they're authenticated, unlike
        # the read endpoint). A SECRET — set it in .env, never .env.example.
        self.crm_token = os.environ.get("ODIN_CRM_TOKEN", "").strip()
        # claude CLI (also honored inside the engine via ODIN_CLI)
        self.cli_path = os.environ.get("ODIN_CLI")
        # ── Microsoft PowerPoint preview (Office Online viewer) ───────────────
        # The "Preview in PowerPoint" button embeds Microsoft's hosted viewer
        # (view.officeapps.live.com), which fetches the .pptx from ITS OWN servers.
        # That requires a publicly reachable, login-free URL to this app. Set the
        # externally-visible base URL here (e.g. https://odin.example.com). While
        # empty, the feature is OFF and the button reports that it needs configuring.
        self.public_base_url = os.environ.get("ODIN_PUBLIC_BASE_URL", "").strip().rstrip("/")
        # How long a minted public preview link stays valid (seconds). Short by
        # design — the link is unauthenticated, so it should expire quickly. The
        # .pptx is still fetched (and cached) by Microsoft during this window.
        self.preview_ttl = _int("ODIN_PREVIEW_TTL", 900)
        # HMAC secret that signs preview links so only Odin can mint them and they
        # can't be forged or altered. Set a stable value in .env to keep links
        # valid across restarts; otherwise a per-process random key is used (links
        # simply expire on restart, which is safe).
        self.preview_secret = (os.environ.get("ODIN_PREVIEW_SECRET", "").strip()
                               or secrets.token_hex(32))

    def __repr__(self):
        return (f"Settings(port={self.port}, mongo_db={self.mongo_db!r}, "
                f"mongo_enabled={self.mongo_enabled}, "
                f"max_concurrent_decks={self.max_concurrent_decks})")


settings = Settings()
