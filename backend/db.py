"""Odin v2 — optional MongoDB mirror.

Dual-writes the data Odin already persists to the filesystem (parsed curricula,
generated deck CONTENT, and job records) into MongoDB, so a future chatbot can
query it. This is purely additive: the file store remains the source of truth for
the render pipeline. Every call NO-OPS safely if pymongo is missing or the Mongo
server is unreachable — the app never depends on Mongo being up.

Config (env):
  MONGODB_URI   default mongodb://127.0.0.1:27017
  MONGODB_DB    default odin
  ODIN_MONGO    set to "0" to disable the mirror entirely

Collections:
  curricula  — one doc per course_id: parsed outline + full curriculum text
  decks      — one doc per (course_id, subnum): the slide CONTENT the bot reads
  jobs       — one doc per job key: generation/queue state
"""
from datetime import datetime

from config import settings
from logs import get_logger

log = get_logger(__name__)

_ENABLED = settings.mongo_enabled
_URI = settings.mongo_uri
_DBNAME = settings.mongo_db

_db = None          # cached pymongo Database, or None if unavailable
_tried = False      # so we only attempt to connect once


def _get():
    """Return the connected Database (connect lazily, once), or None."""
    global _db, _tried
    if _db is not None or _tried:
        return _db
    _tried = True
    if not _ENABLED:
        log.info("Mongo mirror disabled (ODIN_MONGO=0)")
        return None
    try:
        from pymongo import MongoClient
        client = MongoClient(_URI, serverSelectionTimeoutMS=1000, connectTimeoutMS=1000)
        client.admin.command("ping")                       # fail fast if down
        db = client[_DBNAME]
        db.curricula.create_index("course_id", unique=True)
        db.decks.create_index([("course_id", 1), ("subnum", 1)], unique=True)
        db.jobs.create_index("key", unique=True)
        _db = db
        log.info("MongoDB connected → %s/%s", _URI, _DBNAME)
    except Exception as e:
        log.warning("MongoDB unavailable (%s); using file store only", e)
        _db = None
    return _db


def database():
    """Return the live pymongo Database (or None). Used by the auth layer."""
    return _get()


def status() -> dict:
    """Health snapshot for /api/health and the UI."""
    db = _get()
    if db is None:
        return {"connected": False, "uri": _URI, "db": _DBNAME}
    try:
        db.command("ping")
        return {"connected": True, "uri": _URI, "db": _DBNAME}
    except Exception:
        return {"connected": False, "uri": _URI, "db": _DBNAME}


def _upsert(coll: str, flt: dict, doc: dict):
    db = _get()
    if db is None:
        return
    try:
        now = datetime.utcnow()
        db[coll].update_one(
            flt,
            {"$set": {**doc, "updated_at": now}, "$setOnInsert": {"created_at": now}},
            upsert=True,
        )
    except Exception as e:
        log.warning("write to %s failed: %s", coll, e)


def save_curriculum(course_id: str | None, record: dict, text: str | None = None):
    """Mirror a parsed curriculum (outline + optional full text for grounding)."""
    if not course_id:
        return
    doc = {"course_id": course_id, **record}
    if text is not None:
        doc["curriculum_text"] = text
    _upsert("curricula", {"course_id": course_id}, doc)


def save_deck(course_id: str | None, subnum: str, deck: dict, meta: dict):
    """Mirror a completed deck's CONTENT + metadata (the chatbot's source data)."""
    doc = {"course_id": course_id, "subnum": subnum, "deck": deck, **meta}
    _upsert("decks", {"course_id": course_id, "subnum": subnum}, doc)


def save_job(key: str, record: dict):
    """Mirror a job/queue record."""
    if not key:
        return
    _upsert("jobs", {"key": key}, {"key": key, **record})
