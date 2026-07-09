"""Health / readiness."""
import enginepath  # noqa: F401
import generate as gen
import render as rnd

from fastapi import APIRouter

import db as mongodb
from services import generation as gensvc

router = APIRouter()


@router.get("/api/health")
def health():
    return {"status": "ok", "version": "0.2.0", "model": gen.MODEL,
            "engine_dir": rnd.ENGINE_DIR, "ready": gensvc.cli_ok(),
            "reference": "gold Module 3", "mongo": mongodb.status()}
