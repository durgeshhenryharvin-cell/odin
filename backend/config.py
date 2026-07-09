"""Odin v2 — centralized configuration.

One source of truth for every environment-driven setting. Reads an optional
`.env` file at the project root (no extra dependency), then the process
environment (which wins). Import `settings` anywhere:

    from config import settings
    settings.mongo_uri, settings.port, ...
"""
import os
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
            key, val = key.strip(), val.strip().strip('"').strip("'")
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
        # claude CLI (also honored inside the engine via ODIN_CLI)
        self.cli_path = os.environ.get("ODIN_CLI")

    def __repr__(self):
        return (f"Settings(port={self.port}, mongo_db={self.mongo_db!r}, "
                f"mongo_enabled={self.mongo_enabled}, "
                f"max_concurrent_decks={self.max_concurrent_decks})")


settings = Settings()
