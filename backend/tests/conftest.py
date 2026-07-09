"""Test bootstrap — put backend/ and engine/ on sys.path so tests can import the
app modules (paths, auth, services.parsing) and engine modules (schema) the same
way the running server does.
"""
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
ENGINE = BACKEND.parent / "engine"
for p in (str(BACKEND), str(ENGINE)):
    if p not in sys.path:
        sys.path.insert(0, p)
