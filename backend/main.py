"""Odin v2 — FastAPI backend (composition root).

Pipeline: parse curriculum PDF → generate content JSON (parallel, gold Module-3
pedagogy) → deterministic validate → render gold-format PPTX/PDF via the chosen
template engine.

This module is intentionally thin — it wires the app together. The work lives in:
    config.py            central settings          logs.py        logging
    paths.py             filesystem layout         models.py      request models
    services/parsing     deterministic parser      repositories   curriculum data
    services/generation  gen + batch subsystem     auth.py        accounts/roles
    routers/*            HTTP endpoints            db.py          Mongo mirror

Run (port 1201 — required):
    uvicorn main:app --reload --port 1201     (or: ./run.sh)
"""
import enginepath  # noqa: F401  (sets sys.path so engine modules import)

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pathlib import Path

import auth
import preflight
from config import settings
from logs import get_logger
from services import generation as gensvc
from routers import (assets, crm, curriculum, decks, generation as generation_router,
                     health, metrics_routes)

log = get_logger("odin")

app = FastAPI(title="Odin v2 API", version="0.2.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

# Auth pages/APIs (/login, /admin, /api/auth/*, /api/admin/*)
auth.register(app)

# Feature routers
for r in (health, curriculum, generation_router, decks, metrics_routes, assets, crm):
    app.include_router(r.router)


@app.on_event("startup")
def _startup():
    log.info("Odin v2 starting — %s", settings)
    preflight.log_report()       # surface missing deps (claude/soffice/mongo) up front
    gensvc.resume_on_startup()   # re-queue anything mid-batch after a restart


# Serve the single-page UI at / (mounted last so /api/* and explicit routes win).
app.mount("/", StaticFiles(directory=str(Path(__file__).resolve().parent / "static"),
                           html=True), name="ui")
