"""Odin v2 — authentication, roles, and per-user permissions.

Stored in MongoDB (the `odin` DB from db.py):
  users     — {email, password_hash, role: 'admin'|'user', perms{}, active, created_at}
  sessions  — {token, email, created_at, expires_at}   (cookie-backed, auto-expiring)

Permissions gate the three sensitive actions:
  upload    — POST /api/parse   (upload + parse a curriculum PDF)
  generate  — generate / render decks
  download  — download rendered PPTX/PDF

Admins implicitly have every permission and can manage users. The FIRST account
ever created becomes the admin (bootstrap); everyone after is a normal user whose
abilities the admin grants. Auth REQUIRES Mongo to be up (returns 503 otherwise);
the deck pipeline itself still works without Mongo.
"""
import hashlib
import hmac
import os
import secrets
from datetime import datetime, timedelta

from fastapi import Depends, HTTPException, Request, Response
from pydantic import BaseModel

import db as mongodb
from config import settings

COOKIE = "odin_session"
SESSION_DAYS = settings.session_days
DEFAULT_PERMS = {"upload": False, "generate": False, "download": True}
ALL_PERMS = {"upload": True, "generate": True, "download": True}


# ── collections ────────────────────────────────────────────────────────────
def _db():
    d = mongodb.database()
    if d is None:
        raise HTTPException(503, "Accounts need MongoDB, which is unavailable.")
    return d


def _users():
    d = _db()
    d.users.create_index("email", unique=True)
    return d.users


def _sessions():
    d = _db()
    d.sessions.create_index("token", unique=True)
    # auto-purge expired sessions
    try:
        d.sessions.create_index("expires_at", expireAfterSeconds=0)
    except Exception:
        pass
    return d.sessions


# ── password hashing (stdlib pbkdf2, no extra deps) ─────────────────────────
def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, 200_000)
    return f"pbkdf2$200000${salt.hex()}${dk.hex()}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        _, iters, salt_hex, hash_hex = stored.split("$")
        dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt_hex), int(iters))
        return hmac.compare_digest(dk.hex(), hash_hex)
    except Exception:
        return False


# ── user helpers ────────────────────────────────────────────────────────────
def _norm(email: str) -> str:
    return (email or "").strip().lower()


def public_user(u: dict) -> dict:
    """User doc as exposed to the client (never the password hash)."""
    perms = ALL_PERMS if u.get("role") == "admin" else {**DEFAULT_PERMS, **(u.get("perms") or {})}
    return {"email": u["email"], "role": u.get("role", "user"), "perms": perms,
            "active": u.get("active", True), "is_admin": u.get("role") == "admin",
            "created_at": u.get("created_at").strftime("%Y-%m-%d %H:%M")
            if isinstance(u.get("created_at"), datetime) else u.get("created_at")}


def get_user(email: str):
    return _users().find_one({"email": _norm(email)})


def create_user(email: str, password: str, role: str = None, perms: dict = None) -> dict:
    email = _norm(email)
    if not email or "@" not in email:
        raise HTTPException(400, "Enter a valid email.")
    if len(password or "") < 6:
        raise HTTPException(400, "Password must be at least 6 characters.")
    users = _users()
    if users.find_one({"email": email}):
        raise HTTPException(409, "An account with this email already exists.")
    first = users.count_documents({}) == 0          # first ever account = admin
    role = "admin" if first else (role or "user")
    doc = {"email": email, "password_hash": hash_password(password),
           "role": role, "perms": ALL_PERMS if role == "admin" else {**DEFAULT_PERMS, **(perms or {})},
           "active": True, "created_at": datetime.utcnow()}
    users.insert_one(doc)
    return doc


def authenticate(email: str, password: str) -> dict:
    u = get_user(email)
    if not u or not verify_password(password, u.get("password_hash", "")):
        raise HTTPException(401, "Incorrect email or password.")
    if not u.get("active", True):
        raise HTTPException(403, "This account is disabled. Contact an admin.")
    return u


# ── sessions ────────────────────────────────────────────────────────────────
def new_session(email: str) -> str:
    token = secrets.token_urlsafe(32)
    _sessions().insert_one({"token": token, "email": _norm(email),
                            "created_at": datetime.utcnow(),
                            "expires_at": datetime.utcnow() + timedelta(days=SESSION_DAYS)})
    return token


def drop_session(token: str):
    if token:
        try:
            _sessions().delete_one({"token": token})
        except Exception:
            pass


def drop_user_sessions(email: str):
    try:
        _sessions().delete_many({"email": _norm(email)})
    except Exception:
        pass


# ── FastAPI dependencies ────────────────────────────────────────────────────
def current_user(request: Request) -> dict:
    token = request.cookies.get(COOKIE)
    if not token:
        raise HTTPException(401, "Please sign in.")
    sess = _sessions().find_one({"token": token})
    if not sess:
        raise HTTPException(401, "Session expired. Please sign in again.")
    u = get_user(sess["email"])
    if not u or not u.get("active", True):
        raise HTTPException(401, "Account unavailable.")
    return u


def require(perm: str):
    """Dependency factory: allow if admin OR the user holds `perm`."""
    def dep(user: dict = Depends(current_user)) -> dict:
        if user.get("role") == "admin" or (user.get("perms") or {}).get(perm):
            return user
        raise HTTPException(403, f"You don't have permission to {perm}.")
    return dep


def require_admin(user: dict = Depends(current_user)) -> dict:
    if user.get("role") != "admin":
        raise HTTPException(403, "Admins only.")
    return user


# ── request bodies ──────────────────────────────────────────────────────────
class Credentials(BaseModel):
    email: str
    password: str


class UserCreate(BaseModel):
    email: str
    password: str
    role: str = "user"
    perms: dict | None = None


class UserUpdate(BaseModel):
    email: str
    perms: dict | None = None
    role: str | None = None
    active: bool | None = None


class EmailRef(BaseModel):
    email: str


# ── route registration ──────────────────────────────────────────────────────
def _set_cookie(resp: Response, token: str):
    resp.set_cookie(COOKIE, token, httponly=True, samesite="lax",
                    max_age=SESSION_DAYS * 86400, path="/")


def register(app):
    """Attach auth + admin + page routes to the FastAPI app."""
    from pathlib import Path
    from fastapi.responses import FileResponse

    STATIC = Path(__file__).resolve().parent / "static"

    # -- pages --
    @app.get("/login")
    def login_page():
        return FileResponse(str(STATIC / "login.html"))

    @app.get("/admin")
    def admin_page():
        return FileResponse(str(STATIC / "admin.html"))

    # -- auth --
    @app.post("/api/auth/signup")
    def signup(body: Credentials, response: Response):
        u = create_user(body.email, body.password)
        _set_cookie(response, new_session(u["email"]))
        return {"user": public_user(u)}

    @app.post("/api/auth/login")
    def login(body: Credentials, response: Response):
        u = authenticate(body.email, body.password)
        _set_cookie(response, new_session(u["email"]))
        return {"user": public_user(u)}

    @app.post("/api/auth/logout")
    def logout(request: Request, response: Response):
        drop_session(request.cookies.get(COOKIE))
        response.delete_cookie(COOKIE, path="/")
        return {"ok": True}

    @app.get("/api/auth/me")
    def me(user: dict = Depends(current_user)):
        return {"user": public_user(user)}

    @app.get("/api/auth/state")
    def state():
        """Unauthenticated: does any account exist yet? (drives signup-vs-login UI)"""
        try:
            return {"has_users": _users().count_documents({}) > 0, "mongo": True}
        except HTTPException:
            return {"has_users": False, "mongo": False}

    # -- admin: monitoring (who generated what, completion) --
    @app.get("/api/admin/overview")
    def admin_overview(admin: dict = Depends(require_admin)):
        import repositories as repo
        return repo.admin_overview()

    # -- admin: user management --
    @app.get("/api/admin/users")
    def list_users(admin: dict = Depends(require_admin)):
        return {"users": [public_user(u) for u in _users().find().sort("created_at", 1)]}

    @app.post("/api/admin/user/create")
    def admin_create(body: UserCreate, admin: dict = Depends(require_admin)):
        u = create_user(body.email, body.password, role=body.role, perms=body.perms)
        # create_user forces the very first account to admin; honor the admin's choice otherwise
        if _users().count_documents({}) > 1 and body.role in ("admin", "user"):
            _users().update_one({"email": u["email"]}, {"$set": {
                "role": body.role,
                "perms": ALL_PERMS if body.role == "admin" else {**DEFAULT_PERMS, **(body.perms or {})}}})
        return {"user": public_user(get_user(u["email"]))}

    @app.post("/api/admin/user/update")
    def admin_update(body: UserUpdate, admin: dict = Depends(require_admin)):
        target = get_user(body.email)
        if not target:
            raise HTTPException(404, "User not found.")
        updates = {}
        if body.perms is not None:
            updates["perms"] = {**DEFAULT_PERMS, **(target.get("perms") or {}), **body.perms}
        if body.role is not None:
            if body.role not in ("admin", "user"):
                raise HTTPException(400, "Role must be 'admin' or 'user'.")
            # don't let the last admin demote themselves into lockout
            if (target["email"] == admin["email"] and body.role != "admin"
                    and _users().count_documents({"role": "admin"}) <= 1):
                raise HTTPException(400, "You are the only admin — promote someone else first.")
            updates["role"] = body.role
            if body.role == "admin":
                updates["perms"] = ALL_PERMS
        if body.active is not None:
            if target["email"] == admin["email"] and body.active is False:
                raise HTTPException(400, "You can't disable your own account.")
            updates["active"] = body.active
        if updates:
            _users().update_one({"email": target["email"]}, {"$set": updates})
            if updates.get("active") is False or "role" in updates:
                drop_user_sessions(target["email"])   # force re-login under new state
        return {"user": public_user(get_user(target["email"]))}

    @app.post("/api/admin/user/delete")
    def admin_delete(body: EmailRef, admin: dict = Depends(require_admin)):
        target = get_user(body.email)
        if not target:
            raise HTTPException(404, "User not found.")
        if target["email"] == admin["email"]:
            raise HTTPException(400, "You can't delete your own account.")
        if (target.get("role") == "admin"
                and _users().count_documents({"role": "admin"}) <= 1):
            raise HTTPException(400, "Can't delete the last admin.")
        _users().delete_one({"email": target["email"]})
        drop_user_sessions(target["email"])
        return {"ok": True}
