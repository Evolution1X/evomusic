"""
features.py — local accounts, rate limiting, playlists, settings, listening history + stats,
trending auto-downloads, and account lifecycle (deactivate / delete / reactivate / restore).
Everything persistent lives in the local SQLite database (see db.py).

Wired up from app.py with:  features.init(app_module)
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
import uuid
from collections import defaultdict, deque
from datetime import timedelta
from pathlib import Path
import requests
from flask import Blueprint, Response, abort, jsonify, request, send_file, session
from werkzeug.security import check_password_hash, generate_password_hash

import db

try:                                    # Discord Rich Presence is optional: the rest of the app works without it.
    import discord_rpc
except Exception:                       # noqa: BLE001 - any import failure means "presence unavailable"
    class _NoDiscordRPC:
        """Stand-in so the settings pane and API keep answering when the module is absent."""
        _client_id = ""

        def configured_id(self) -> str:
            return self._client_id

        def set_client_id(self, client_id: str) -> None:
            self._client_id = str(client_id or "")

        def status(self) -> dict:
            return {"enabled": False, "connected": False, "title": "",
                    "error": "Discord Rich Presence is not installed on this server"}

        def start(self, *args, **kwargs) -> None:
            return None

    discord_rpc = _NoDiscordRPC()

A = None  # the app module, set by init()
bp = Blueprint("features", __name__)

AUTH_ENABLED = True

# Recommendations download on their own: no opt-in, no prompt. Every pass pulls the whole
# shelf, and playback prefetches the songs the listener is predicted to play next.
AUTO_REC_INTERVAL = int(os.environ.get("AUTO_REC_INTERVAL", "1800"))
AUTO_REC_PER_RUN = int(os.environ.get("AUTO_REC_PER_RUN", "8"))
AUTO_REC_PER_DAY = int(os.environ.get("AUTO_REC_PER_DAY", "40"))
PREFETCH_AHEAD = int(os.environ.get("PREFETCH_AHEAD", "3"))
PREFETCH_GAP = float(os.environ.get("PREFETCH_GAP", "20"))
REC_PLAYLIST = "Recommended for you"

# Admin console (/admin). Override with MUSIFY_ADMIN_PASSWORD in .env if you want a different key.
ADMIN_PASSWORD = os.environ.get("MUSIFY_ADMIN_PASSWORD", "MusifyMusify2027@Musify")
_STARTED_AT = time.time()

TRENDING_INTERVAL = int(os.environ.get("TRENDING_INTERVAL", "21600"))   # every 6h by default
TRENDING_PER_RUN = int(os.environ.get("TRENDING_PER_RUN", "5"))
TRENDING_PLAYLIST = "Trending Now"   # legacy, no longer written
TRENDING_QUERIES = ["top trending songs this week", "new viral music hits"]


# ---------------------------------------------------------------------------
# Live activity + job health (the admin Health tab reads all of this)
#
# Worker status, failures and rate-limit hits describe *this* process, so they live in
# memory (bounded ring buffer). The tunable numbers are mirrored in the kv table, so an
# admin's changes survive a restart — no restart needed to apply them.
# ---------------------------------------------------------------------------
RUNTIME_SPECS = {
    "auto_rec_interval": {"default": AUTO_REC_INTERVAL, "min": 60, "max": 86400,
                          "label": "Recommendation loop interval", "unit": "seconds"},
    "auto_rec_per_run": {"default": AUTO_REC_PER_RUN, "min": 0, "max": 50,
                         "label": "Downloads per recommendation pass", "unit": "songs"},
    "auto_rec_per_day": {"default": AUTO_REC_PER_DAY, "min": 0, "max": 500,
                         "label": "Daily download limit per listener", "unit": "songs"},
    "prefetch_ahead": {"default": PREFETCH_AHEAD, "min": 0, "max": 20,
                       "label": "Prefetch songs ahead of playback", "unit": "songs"},
    "trending_interval": {"default": TRENDING_INTERVAL, "min": 300, "max": 604800,
                          "label": "Trending loop interval", "unit": "seconds"},
    "trending_per_run": {"default": TRENDING_PER_RUN, "min": 0, "max": 25,
                         "label": "Trending downloads per run", "unit": "songs"},
    "auto_art_per_run": {"default": int(os.environ.get("AUTO_ART_PER_RUN", "20")), "min": 0, "max": 100,
                         "label": "Cover-art lookups per run", "unit": "songs"},
}
WORKER_NAMES = ("recommendations", "trending", "artwork", "account_purge")
_RUNTIME: dict[str, int] = {}
_HEALTH_LOCK = threading.Lock()
_HEALTH_EVENTS: deque = deque(maxlen=300)
_HEALTH_COUNTS: dict[str, int] = {}
_WORKER_PAUSED: set[str] = set()
_WORKERS: dict[str, dict] = {
    name: {"status": "idle", "paused": False, "ticks": 0, "errors": 0, "last": 0.0,
           "note": "", "error": "", "error_at": 0.0}
    for name in WORKER_NAMES
}


def rt(key: str) -> int:
    """Current value of a tunable setting: the admin override, else the env default."""
    spec = RUNTIME_SPECS.get(key)
    if not spec: raise KeyError(key)
    value = _RUNTIME.get(key)
    return int(spec["default"] if value is None else value)


def set_rt(key: str, value) -> int:
    """Clamp, store and persist one tunable setting. Loops pick it up on their next pass."""
    spec = RUNTIME_SPECS.get(key)
    if not spec: raise KeyError(key)
    try: v = int(value)
    except (TypeError, ValueError): raise ValueError("That setting needs a whole number.")
    v = max(int(spec["min"]), min(int(spec["max"]), v))
    _RUNTIME[key] = v
    try: db.kv_set("runtime_settings", dict(_RUNTIME))
    except Exception as e:
        print(f"[health] could not persist runtime settings: {e}")
    return v


def health_event(kind: str, detail: dict | None = None, ok: bool = True) -> None:
    """Remember a failed download, a 429 or a worker error for the Health tab."""
    try:
        with _HEALTH_LOCK:
            _HEALTH_COUNTS[kind[:40]] = _HEALTH_COUNTS.get(kind[:40], 0) + 1
            _HEALTH_EVENTS.appendleft({"at": time.time(), "kind": kind[:40],
                                       "detail": detail or {}, "ok": bool(ok)})
    except Exception:
        pass


def worker_beat(name: str, note: str = "") -> None:
    """Called by a background loop after each pass (and while it sits paused)."""
    with _HEALTH_LOCK:
        w = _WORKERS.setdefault(name, {"status": "idle", "paused": False, "ticks": 0, "errors": 0,
                                      "last": 0.0, "note": "", "error": "", "error_at": 0.0})
        w["ticks"] += 1
        w["last"] = time.time()
        w["note"] = str(note or "")[:160]
        w["status"] = "paused" if name in _WORKER_PAUSED else "running"


def worker_error(name: str, err) -> None:
    with _HEALTH_LOCK:
        w = _WORKERS.setdefault(name, {"status": "idle", "paused": False, "ticks": 0, "errors": 0,
                                      "last": 0.0, "note": "", "error": "", "error_at": 0.0})
        w["errors"] += 1
        w["last"] = time.time()
        w["status"] = "error"
        w["error"] = str(err)[:200]
        w["error_at"] = time.time()


def worker_paused(name: str) -> bool:
    with _HEALTH_LOCK:
        return name in _WORKER_PAUSED


def set_worker_paused(name: str, paused: bool) -> bool:
    if name not in WORKER_NAMES: raise KeyError(name)
    with _HEALTH_LOCK:
        if paused: _WORKER_PAUSED.add(name)
        else: _WORKER_PAUSED.discard(name)
        w = _WORKERS.get(name)
        if w:
            w["paused"] = paused
            w["status"] = "paused" if paused else ("error" if w.get("error") else "running")
    return paused


def set_now_playing(title: str, artist: str) -> None:
    """Remember the current song for rich presence (Discord RPC)."""
    try:
        db.kv_set("now_playing", {"title": title or "", "artist": artist or "", "at": time.time()})
    except Exception:
        pass


def get_now_playing() -> dict:
    return db.kv_get("now_playing", {}) or {}

# Resend (https://resend.com) — used for every account-lifecycle email.
RESEND_API_KEY = os.environ.get("RESEND_API_KEY", "").strip()
RESEND_FROM = os.environ.get("RESEND_FROM", "Musify <onboarding@resend.dev>").strip()
APP_BASE_URL = os.environ.get("APP_BASE_URL", "").strip().rstrip("/")

AVATAR_EXTS = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp", "gif": "image/gif"}
AVATAR_MAX_BYTES = 5 * 1024 * 1024
AVATAR_DIR: Path | None = None  # set in init()

TOKEN_TTL = {"reactivate": 30 * 86400, "restore": 14 * 86400}
PURGE_AFTER = 14 * 86400   # a deleted account is permanently erased this long after deletion

# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------
def _row_user(r) -> dict | None:
    if not r: return None
    d = dict(r)
    d["prefs"] = json.loads(d.get("prefs") or "{}")
    d["prefs"].setdefault("languages", []); d["prefs"].setdefault("genres", [])
    d["settings"] = json.loads(d.get("settings") or "{}")
    d["onboarded"] = bool(d.get("onboarded"))
    d["status"] = d.get("status") or "active"
    return d

def _public(u: dict) -> dict:
    return {k: u.get(k) for k in
            ("id", "name", "username", "email", "picture", "provider", "onboarded", "prefs", "settings", "status")}

def _set(uid: str, **fields):
    for k in ("prefs", "settings"):
        if k in fields: fields[k] = json.dumps(fields[k])
    if "onboarded" in fields: fields["onboarded"] = int(bool(fields["onboarded"]))
    cols = ", ".join(f"{k}=?" for k in fields)
    db.run(f"UPDATE users SET {cols} WHERE id=?", (*fields.values(), uid))

def _create_user(uid, provider, sub, email, name, picture):
    db.run("INSERT INTO users(id,provider,sub,email,name,picture,created,last_login) VALUES(?,?,?,?,?,?,?,?)",
           (uid, provider, sub, email, name or (email.split("@")[0] if email else "Listener"), picture, time.time(), time.time()))

def current_uid() -> str | None:
    return session.get("uid")

def _user(uid: str | None) -> dict | None:
    if not uid: return None
    r = db.one("SELECT * FROM users WHERE id=?", (uid,))
    if not r and uid == "local":
        _create_user("local", "local", "local", "", "Local listener", "")
        r = db.one("SELECT * FROM users WHERE id=?", (uid,))
    return _row_user(r)

def current_user() -> dict | None:
    return _user(current_uid())

def lib_settings() -> dict:
    lib = db.kv_get("library", {}) or {}
    lib.setdefault("auto_sort", {"enabled": True, "mode": "genre"})
    return lib

def _ensure_guest_session():
    """Sign-in is never forced: anyone who shows up without a session becomes a private
    guest account automatically, so they get their own playlists/history/stats right away."""
    if session.get("uid"): return
    uid = "guest_" + uuid.uuid4().hex[:16]
    _create_user(uid, "guest", uid, "", "Guest", "")
    if db.one("SELECT 1 FROM users WHERE id='local'"):
        _merge_guest_into("local", uid)
    session.clear(); session["uid"] = uid; session.permanent = True

# ---------------------------------------------------------------------------
# Rate limiting
# ---------------------------------------------------------------------------
RULES = [
    ("/api/me", 60, 60),
    ("/api/audio", 1500, 60), ("/api/cover", 1500, 60), ("/api/avatar", 1500, 60),
    ("/api/browse", 300, 60), ("/api/play", 300, 60), ("/api/event", 180, 60),
    ("/api/listen", 600, 60), ("/api/auth/login", 8, 60), ("/api/auth/register", 4, 60),
    ("/api/auth/", 20, 60), ("/api/online/download", 6, 60),
    ("/api/spotify/download", 4, 60), ("/api/ai/sort", 4, 60), ("/api/online/search", 60, 60),
    ("/api/recommendations", 8, 60), ("/api/trending", 20, 60),
    ("/api/spotify/search", 30, 60), ("/api/spotify/song", 6, 60),
    ("/api/search/local", 120, 60), ("/api/lyrics/search", 30, 60),
    ("/api/recent/delete", 60, 60),
    ("/api/admin/login", 10, 60), ("/api/admin/", 180, 60),
    ("/api/account/", 10, 60), ("/api/me/", 20, 60), ("/api/", 240, 60),
]
PUBLIC = {"/api/config"}
_RECOVERY_PATHS = ("/api/account/reactivate", "/api/account/restore")
# Reachable even while banned: the player polls this to show (and later hide) the lockout screen.
_BAN_EXEMPT = {"/api/me/status"}
_hits: dict[tuple, deque] = defaultdict(deque)
_rl_lock = threading.Lock()

@bp.before_app_request
def _gate():
    p = request.path
    if not p.startswith("/api/"): return None

    # Admin endpoints authenticate with their own password session, not a listener account.
    is_admin = p.startswith("/api/admin/")

    # Inactive accounts are locked out everywhere except the endpoints that can bring them back.
    uid = session.get("uid")
    if uid and not is_admin and p not in PUBLIC and not p.startswith("/api/auth/") and not p.startswith(_RECOVERY_PATHS):
        row = db.one("SELECT status FROM users WHERE id=?", (uid,))
        if row and row["status"] == "banned":
            # A ban keeps the session cookie on purpose: the player polls /api/me/status to raise
            # its "account terminated" screen, and lifting the ban takes effect without a new login.
            if p not in _BAN_EXEMPT:
                return jsonify(error="Your account has been terminated by an administrator.",
                               account_status="banned", terminated=True), 403
        elif row and row["status"] in ("deactivated", "deleted"):
            session.clear()
            return jsonify(error="This account is no longer active. Check your email to come back.",
                           account_status=row["status"]), 403
        elif not row:
            session.clear()

    # Browsing uses a private guest session; saved likes require a registered account.
    if AUTH_ENABLED and not is_admin and p not in PUBLIC and not p.startswith("/api/auth/") and not p.startswith(_RECOVERY_PATHS):
        _ensure_guest_session()

    uid = session.get("uid")
    ident = (request.remote_addr or "?") if p.startswith("/api/auth/") or (uid and uid.startswith("guest_")) \
        else (uid or request.remote_addr or "?")
    for prefix, limit, window in RULES:
        if not p.startswith(prefix): continue
        now = time.time()
        with _rl_lock:
            if len(_hits) > 5000:
                for k in [k for k, q in _hits.items() if not q or q[-1] < now - 120]: _hits.pop(k, None)
            q = _hits[(prefix, ident)]
            while q and q[0] <= now - window: q.popleft()
            if len(q) >= limit:
                retry = int(q[0] + window - now) + 1
                health_event("rate_limit", {"path": p, "limit": limit, "window": window,
                                            "retry_after": retry}, ok=False)
                resp = jsonify(error=f"Slow down — too many requests. Try again in {retry}s.")
                resp.status_code = 429
                resp.headers["Retry-After"] = str(retry)
                return resp
            q.append(now)
        break
    return None

# ---------------------------------------------------------------------------
# Local username/password auth
# ---------------------------------------------------------------------------
@bp.get("/api/config")
def api_config():
    return jsonify(auth_enabled=True, methods=["username_password"])

def _merge_guest_into(guest_uid: str, real_uid: str):
    """Keep the guest's library and history when they create or enter an account."""
    try:
        db.run("UPDATE plays SET user_id=? WHERE user_id=?", (real_uid, guest_uid))
        db.run("UPDATE playlists SET user_id=? WHERE user_id=?", (real_uid, guest_uid))
        db.run("INSERT OR IGNORE INTO likes(user_id,path,at) SELECT ?,path,at FROM likes WHERE user_id=?",
               (real_uid, guest_uid))
        db.run("DELETE FROM likes WHERE user_id=?", (guest_uid,))
        db.run("UPDATE events SET user_id=? WHERE user_id=?", (real_uid, guest_uid))
        db.run("UPDATE rec_seen SET user_id=? WHERE user_id=?", (real_uid, guest_uid))
        db.run("DELETE FROM users WHERE id=?", (guest_uid,))
    except Exception as e:
        print(f"[account] could not merge guest {guest_uid} into {real_uid}: {e}")

@bp.post("/api/auth/register")
def auth_register():
    data = request.get_json(silent=True) or {}
    username = str(data.get("username") or "").strip().lower()
    password = str(data.get("password") or "")
    if not _USERNAME_RE.fullmatch(username):
        return jsonify(error="Usernames must be 3–20 characters: lowercase letters, numbers, and underscores."), 400
    if len(password) < 8 or len(password) > 128:
        return jsonify(error="Choose a password between 8 and 128 characters."), 400
    guest_uid = session.get("uid")
    if guest_uid and not guest_uid.startswith("guest_"):
        return jsonify(error="Sign out before creating another account."), 409
    uid = uuid.uuid4().hex
    password_hash = generate_password_hash(password)
    try:
        db.run("INSERT INTO users(id,provider,sub,name,username,password_hash,created,last_login)"
               " VALUES(?,?,?,?,?,?,?,?)",
               (uid, "password", username, username, username, password_hash, time.time(), time.time()))
    except sqlite3.IntegrityError:
        return jsonify(error="That username is already taken."), 409
    if guest_uid:
        _merge_guest_into(guest_uid, uid)
    session.clear()
    session["uid"] = uid
    session.permanent = True
    db.log_event(uid, "register", {})
    return jsonify(user=_public(_user(uid)), new=True), 201

@bp.post("/api/auth/login")
def auth_login():
    data = request.get_json(silent=True) or {}
    username = str(data.get("username") or "").strip().lower()
    password = str(data.get("password") or "")
    if len(username) > 20 or len(password) > 128:
        return jsonify(error="Invalid username or password."), 401
    row = db.one("SELECT * FROM users WHERE username=?", (username,)) if username else None
    if not row or not row["password_hash"] or not check_password_hash(row["password_hash"], password):
        return jsonify(error="Invalid username or password."), 401
    if row["status"] == "banned":
        return jsonify(error="Your account has been terminated by an administrator.",
                       account_status="banned", terminated=True), 403
    if row["status"] in ("deactivated", "deleted"):
        return jsonify(error="This account is no longer active."), 403
    guest_uid = session.get("uid")
    if guest_uid and guest_uid.startswith("guest_"):
        _merge_guest_into(guest_uid, row["id"])
    db.run("UPDATE users SET last_login=? WHERE id=?", (time.time(), row["id"]))
    session.clear()
    session["uid"] = row["id"]
    session.permanent = True
    db.log_event(row["id"], "login", {"provider": "password"})
    return jsonify(user=_public(_user(row["id"])), new=False)

@bp.post("/api/auth/logout")
def auth_logout():
    if session.get("uid"): db.log_event(session["uid"], "logout")
    session.clear()
    return jsonify(ok=True)

@bp.get("/api/me")
def api_me():
    u = current_user()
    if not u: return jsonify(error="Sign in required"), 401
    # Username + display name are required for real accounts (guests complete this at sign-up).
    profile_required = bool(u.get("provider") != "guest"
                            and (not u.get("username") or not (u.get("name") or "").strip()))
    return jsonify(user=_public(u), profile_required=profile_required)


@bp.get("/api/me/status")
def api_me_status():
    """Live account state for the player. Polled every 15s while the app is open.

    Exempt from the ban gate so the terminated screen can be raised, and lowered again the
    moment an administrator re-activates the account — the browser keeps its cookie throughout.
    """
    uid = session.get("uid")
    row = db.one("SELECT status FROM users WHERE id=?", (uid,)) if uid else None
    if not row:
        return jsonify(logged_in=False, status="active", terminated=False, message="")
    status = row["status"] or "active"
    banned = status == "banned"
    return jsonify(logged_in=True, status=status, terminated=banned,
                   message="Your account has been terminated by an administrator." if banned else "")

@bp.get("/api/me/discord")
def api_discord_status():
    current_user()
    return jsonify(client_id=discord_rpc.configured_id(), status=discord_rpc.status())

@bp.post("/api/me/discord")
def api_discord_save():
    """Public Discord application ID (not a token) used for Rich Presence."""
    current_user()
    cid = str((request.get_json(silent=True) or {}).get("client_id") or "").strip()
    if cid and not re.fullmatch(r"\d{15,22}", cid):
        return jsonify(error="That does not look like a Discord application ID (15–22 digits)."), 400
    discord_rpc.set_client_id(cid)
    return jsonify(ok=True, client_id=cid, status=discord_rpc.status())

# ---------------------------------------------------------------------------
# Username
# ---------------------------------------------------------------------------
_USERNAME_RE = re.compile(r"^[a-z0-9_]{3,20}$")

@bp.post("/api/me/username")
def api_set_username():
    u = current_user()
    name = ((request.get_json(silent=True) or {}).get("username") or "").strip().lower()
    if not _USERNAME_RE.match(name):
        return jsonify(error="Usernames are 3–20 characters: lowercase letters, numbers, underscore."), 400
    taken = db.one("SELECT id FROM users WHERE username=? AND id<>?", (name, u["id"]))
    if taken: return jsonify(error=f'"{name}" is already taken.'), 409
    db.run("UPDATE users SET username=? WHERE id=?", (name, u["id"]))
    db.log_event(u["id"], "username_changed", {"username": name})
    return jsonify(user=_public(_user(u["id"])))

@bp.post("/api/auth/set-password")
def auth_set_password():
    user = current_user()
    if not user or user.get("provider") == "guest":
        return jsonify(error="Sign in before setting a password."), 401
    if user.get("status") != "active":
        return jsonify(error="This account is no longer active."), 403
    row = db.one("SELECT password_hash FROM users WHERE id=?", (user["id"],))
    if row["password_hash"]:
        return jsonify(error="This account already has a password."), 409
    data = request.get_json(silent=True) or {}
    username = str(data.get("username") or user.get("username") or "").strip().lower()
    password = str(data.get("password") or "")
    if not _USERNAME_RE.fullmatch(username):
        return jsonify(error="Usernames must be 3–20 characters: lowercase letters, numbers, and underscores."), 400
    if len(password) < 8 or len(password) > 128:
        return jsonify(error="Choose a password between 8 and 128 characters."), 400
    if db.one("SELECT id FROM users WHERE username=? AND id<>?", (username, user["id"])):
        return jsonify(error=f'"{username}" is already taken.'), 409
    db.run("UPDATE users SET provider='password',sub=?,username=?,password_hash=?,last_login=? WHERE id=?",
           (username, username, generate_password_hash(password), time.time(), user["id"]))
    session.clear()
    session["uid"] = user["id"]
    session.permanent = True
    db.log_event(user["id"], "password_set", {})
    return jsonify(user=_public(_user(user["id"])))

@bp.post("/api/me/profile")
def api_profile():
    """Update display name and username from the Profile tab."""
    u = current_user(); d = request.get_json(silent=True) or {}
    fields = {}
    name = (str(d.get("name")) if "name" in d else (u.get("name") or "")).strip()[:40]
    if not name:
        return jsonify(error="A display name is required."), 400
    fields["name"] = name
    uname = (str(d.get("username")) if "username" in d else (u.get("username") or "")).strip().lower()
    if not _USERNAME_RE.match(uname):
        return jsonify(error="Usernames are 3–20 characters: lowercase letters, numbers, underscore."), 400
    if db.one("SELECT id FROM users WHERE username=? AND id<>?", (uname, u["id"])):
        return jsonify(error=f'"{uname}" is already taken.'), 409
    fields["username"] = uname
    _set(u["id"], **fields)
    db.log_event(u["id"], "profile_changed", list(fields))
    return jsonify(user=_public(_user(u["id"])))

# ---------------------------------------------------------------------------
# Profile picture (custom upload, stored on disk under <MUSIC_ROOT>/.evolution_avatars)
# ---------------------------------------------------------------------------
@bp.post("/api/me/avatar")
def api_set_avatar():
    u = current_user()
    f = request.files.get("file")
    if not f or not f.filename: return jsonify(error="No image file uploaded."), 400
    ext = f.filename.rsplit(".", 1)[-1].lower() if "." in f.filename else ""
    if ext not in AVATAR_EXTS: return jsonify(error="Use a JPG, PNG, WEBP or GIF image."), 400
    data = f.read()
    if not data or len(data) > AVATAR_MAX_BYTES: return jsonify(error="Image is too large (5 MB max)."), 400
    for old in AVATAR_DIR.glob(f"{u['id']}.*"):
        try: old.unlink()
        except OSError: pass
    (AVATAR_DIR / f"{u['id']}.{ext}").write_bytes(data)
    db.run("UPDATE users SET picture=? WHERE id=?", (f"/api/avatar/{u['id']}?v={int(time.time())}", u["id"]))
    db.log_event(u["id"], "avatar_changed", {})
    return jsonify(user=_public(_user(u["id"])))

@bp.delete("/api/me/avatar")
def api_clear_avatar():
    u = current_user()
    for old in AVATAR_DIR.glob(f"{u['id']}.*"):
        try: old.unlink()
        except OSError: pass
    db.run("UPDATE users SET picture='' WHERE id=?", (u["id"],))
    return jsonify(user=_public(_user(u["id"])))

@bp.get("/api/avatar/<uid>")
def api_get_avatar(uid):
    safe_uid = re.sub(r"[^a-zA-Z0-9_]", "", uid)[:40]
    for ext, mime in AVATAR_EXTS.items():
        p = AVATAR_DIR / f"{safe_uid}.{ext}"
        if p.is_file():
            resp = send_file(p, mimetype=mime, conditional=True)
            resp.headers["Cache-Control"] = "public, max-age=86400"
            return resp
    abort(404)

# ---------------------------------------------------------------------------
# Account lifecycle: deactivate / reactivate / delete / restore — all emailed via Resend
# ---------------------------------------------------------------------------
def _send_email(to: str, subject: str, html: str) -> bool:
    if not RESEND_API_KEY: print("[email] RESEND_API_KEY is not set — skipping email."); return False
    if not to: return False
    try:
        r = requests.post("https://api.resend.com/emails",
                          headers={"Authorization": f"Bearer {RESEND_API_KEY}", "Content-Type": "application/json"},
                          json={"from": RESEND_FROM, "to": [to], "subject": subject, "html": html}, timeout=15)
        if r.status_code >= 300:
            print(f"[email] Resend rejected the message ({r.status_code}): {r.text[:300]}")
            return False
        return True
    except Exception as e:
        print(f"[email] could not reach Resend: {e}")
        return False

def _link_for(action: str, token: str) -> str:
    path = f"/api/account/{action}?token={token}"
    return f"{APP_BASE_URL}{path}" if APP_BASE_URL else path

def _make_token(uid: str, action: str, ttl: int) -> str:
    token = secrets.token_urlsafe(32)
    now = time.time()
    db.run("INSERT INTO account_tokens(token,user_id,action,created,expires) VALUES(?,?,?,?,?)",
           (token, uid, action, now, now + ttl))
    return token

def _consume_token(token: str, action: str):
    r = db.one("SELECT * FROM account_tokens WHERE token=? AND action=?", (token, action))
    if not r or r["used"] or r["expires"] < time.time(): return None
    db.run("UPDATE account_tokens SET used=1 WHERE token=?", (token,))
    return _user(r["user_id"])

@bp.post("/api/account/deactivate")
def api_account_deactivate():
    u = current_user()
    if u["provider"] == "guest":
        return jsonify(error="Guest sessions have nothing to deactivate — just close the tab."), 400
    db.run("UPDATE users SET status='deactivated' WHERE id=?", (u["id"],))
    db.log_event(u["id"], "account_deactivated", {})
    token = _make_token(u["id"], "reactivate", TOKEN_TTL["reactivate"])
    emailed = False
    if u["email"]:
        emailed = _send_email(u["email"], "Your Musify account was deactivated",
            f"<p>Hi {u['name'] or 'there'},</p>"
            f"<p>Your Musify account was just deactivated. Your playlists and history are kept safe — "
            f"you can come back any time in the next 30 days:</p>"
            f'<p><a href="{_link_for("reactivate", token)}">Reactivate my account</a></p>'
            f"<p>If this wasn't you, this link is the fastest way to undo it.</p>")
    session.clear()
    msg = "Account deactivated." + (" Check your email for a link to come back." if emailed else " (No email on file — use the reactivate link from support if you need it back.)")
    return jsonify(ok=True, message=msg)

@bp.get("/api/account/reactivate")
def api_account_reactivate_link():
    u = _consume_token(request.args.get("token", ""), "reactivate")
    if not u: return jsonify(error="That link is invalid or has expired."), 400
    db.run("UPDATE users SET status='active' WHERE id=?", (u["id"],))
    session.clear(); session["uid"] = u["id"]; session.permanent = True
    db.log_event(u["id"], "account_reactivated", {})
    return jsonify(ok=True, user=_public(_user(u["id"])))

@bp.post("/api/account/delete")
def api_account_delete():
    u = current_user()
    if u["provider"] == "guest":
        return jsonify(error="Guest sessions have nothing to delete — just close the tab."), 400
    db.run("UPDATE users SET status='deleted', deleted_at=? WHERE id=?", (time.time(), u["id"]))
    db.log_event(u["id"], "account_deleted", {})
    token = _make_token(u["id"], "restore", TOKEN_TTL["restore"])
    emailed = False
    if u["email"]:
        emailed = _send_email(u["email"], "Your Musify account will be deleted in 14 days",
            f"<p>Hi {u['name'] or 'there'},</p>"
            f"<p>We've received a request to delete your Musify account. Your playlists, profile "
            f"and listening history will be <b>permanently erased in 14 days</b>.</p>"
            f'<p>Changed your mind? <a href="{_link_for("restore", token)}">Restore my account</a></p>')
    session.clear()
    msg = "Account deleted — permanent in 14 days." + (" Check your email if you want to restore it." if emailed else "")
    return jsonify(ok=True, message=msg)

@bp.get("/api/account/restore")
def api_account_restore():
    u = _consume_token(request.args.get("token", ""), "restore")
    if not u: return jsonify(error="That link is invalid, expired, or the account was already permanently removed."), 400
    db.run("UPDATE users SET status='active', deleted_at=NULL WHERE id=?", (u["id"],))
    session.clear(); session["uid"] = u["id"]; session.permanent = True
    db.log_event(u["id"], "account_restored", {})
    return jsonify(ok=True, user=_public(_user(u["id"])))

def _purge_loop():
    """Permanently erases accounts whose 14-day delete grace period has passed."""
    while True:
        if worker_paused("account_purge"):
            worker_beat("account_purge", "paused")
        else:
            try:
                cutoff = time.time() - PURGE_AFTER
                purged = 0
                for r in db.q("SELECT id FROM users WHERE status='deleted' AND deleted_at IS NOT NULL AND deleted_at<?", (cutoff,)):
                    uid = r["id"]
                    db.run("DELETE FROM users WHERE id=?", (uid,))   # cascades playlists/plays/events/tokens
                    if AVATAR_DIR:
                        for f in AVATAR_DIR.glob(f"{uid}.*"):
                            try: f.unlink()
                            except OSError: pass
                    purged += 1
                    print(f"[account] permanently purged {uid} (14-day grace period ended).")
                worker_beat("account_purge", f"{purged} account(s) purged")
            except Exception as e:
                print(f"[account] purge loop error: {e}")
                worker_error("account_purge", e)
        time.sleep(3600)

# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
def _personal(u: dict) -> dict:
    s = u["settings"]
    return {"theme": s.get("theme", "system"), "accent": s.get("accent", "#1db954"),
            "language": s.get("language", "system"), "voice": s.get("voice", "Mira")}


@bp.get("/api/settings")
def api_settings_get():
    u = current_user()
    return jsonify(personal=_personal(u),
                   auto_recs={"enabled": bool(u["settings"].get("auto_recs"))},
                   ai_available=bool(A.ALL_KEYS))


@bp.post("/api/me/settings")
def api_personal_settings():
    """Theme, accent colour, language and voice picked by the listener."""
    u = current_user(); d = request.get_json(silent=True) or {}
    s = dict(u["settings"])
    if d.get("theme") in ("light", "dark", "system"): s["theme"] = d["theme"]
    accent = str(d.get("accent") or "").strip()
    if re.match(r"^#[0-9a-fA-F]{6}$", accent): s["accent"] = accent
    if d.get("language"): s["language"] = str(d["language"])[:20]
    if d.get("voice"): s["voice"] = str(d["voice"])[:20]
    _set(u["id"], settings=s)
    db.log_event(u["id"], "theme_change", {"theme": s.get("theme"), "accent": s.get("accent")})
    return jsonify(personal=_personal(_user(u["id"])))

@bp.post("/api/settings")
def api_settings_set():
    u = current_user(); d = request.get_json(silent=True) or {}
    r = d.get("auto_recs")
    if isinstance(r, dict) and "enabled" in r:
        settings = dict(u["settings"]); settings["auto_recs"] = bool(r["enabled"]); _set(u["id"], settings=settings)
    db.log_event(u["id"], "settings_changed", d)
    return jsonify(ok=True)

# ---------------------------------------------------------------------------
# Generic event logging (search, like, skip, theme switch, session start, ... — anything the
# front-end wants tracked without needing a new column or endpoint).
# ---------------------------------------------------------------------------
@bp.post("/api/event")
def api_event():
    u = current_user()
    d = request.get_json(silent=True) or {}
    kind = str(d.get("kind") or "")[:40]
    if not kind: return jsonify(error="Missing kind"), 400
    db.log_event(u["id"], kind, d.get("data") or {})
    return jsonify(ok=True)

# ---------------------------------------------------------------------------
# Songs table (every file in the library) — synced after each scan
# ---------------------------------------------------------------------------
_sync_lock = threading.Lock()

def sync_songs(index: dict):
    """Upsert every song in the library into the `songs` table; mark vanished files as not present."""
    now = time.time()
    rows, seen = [], set()
    for folder in index.values():
        for t in folder.get("tracks", []):
            seen.add(t["path"])
            rows.append((t["path"], t["name"], t["title"], t["artist"], t["album"], folder["path"],
                         t.get("duration"), int(bool(t.get("has_cover"))), now, now))
    try:   # loose root files are shown under the virtual "Unsorted" folder, so index them too
        known = {r["path"] for r in db.q("SELECT path FROM songs WHERE present=1")}
        for f in A.MUSIC_ROOT.iterdir():
            if f.is_file() and f.suffix.lower() in A.AUDIO_EXT:
                rel = A.rel_of(f); seen.add(rel)
                if rel in known: continue
                t = A._track_dict(f)
                rows.append((rel, t["name"], t["title"], t["artist"], t["album"], "",
                             t.get("duration"), int(bool(t.get("has_cover"))), now, now))
    except OSError:
        pass
    with _sync_lock:
        db.many("INSERT INTO songs(path,name,title,artist,album,folder,duration,has_cover,first_seen,last_seen,present)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,1)"
                " ON CONFLICT(path) DO UPDATE SET name=excluded.name,title=excluded.title,artist=excluded.artist,"
                " album=excluded.album,folder=excluded.folder,duration=excluded.duration,has_cover=excluded.has_cover,"
                " last_seen=excluded.last_seen,present=1", rows)
        gone = [(p["path"],) for p in db.q("SELECT path FROM songs WHERE present=1") if p["path"] not in seen]
        db.many("UPDATE songs SET present=0 WHERE path=?", gone)

# ---------------------------------------------------------------------------
# Listening history (every play + how long it was actually listened to)
# ---------------------------------------------------------------------------
def start_play(data: dict) -> int | None:
    u = current_user()
    title = str(data.get("title") or "")[:300]
    if not u or not title: return None
    artist = str(data.get("artist") or "")[:300]
    path = str(data.get("path") or "")
    song = db.one("SELECT id, duration FROM songs WHERE path=?", (path,)) if path else None
    dur = song["duration"] if song and song["duration"] else (float(data["duration"]) if isinstance(data.get("duration"), (int, float)) else None)
    cur = db.run("INSERT INTO plays(user_id,song_id,path,title,artist,listened_at,seconds,duration) VALUES(?,?,?,?,?,?,0,?)",
                 (u["id"], song["id"] if song else None, path, title, artist, time.time(), dur))
    return cur.lastrowid

@bp.post("/api/listen")
def api_listen():
    u = current_user(); d = request.get_json(silent=True) or {}
    try: pid, secs = int(d.get("play_id")), float(d.get("seconds", 0))
    except (TypeError, ValueError): return jsonify(error="bad request"), 400
    r = db.one("SELECT duration FROM plays WHERE id=? AND user_id=?", (pid, u["id"]))
    if not r: return jsonify(error="unknown play"), 404
    cap = (r["duration"] or 6 * 3600) * 5          # allow repeat-one loops, but cap nonsense values
    secs = max(0.0, min(secs, cap, 24 * 3600))
    db.run("UPDATE plays SET seconds=MAX(seconds,?), completed=CASE WHEN duration>0 AND MAX(seconds,?)>=duration*0.8 THEN 1 ELSE completed END"
           " WHERE id=? AND user_id=?", (secs, secs, pid, u["id"]))
    return jsonify(ok=True)

@bp.get("/api/stats")
def api_stats():
    uid = current_uid()
    rows = lambda sql, a=(): [dict(r) for r in db.q(sql, a)]
    tot = dict(db.one("SELECT COUNT(*) plays, COALESCE(SUM(seconds),0) seconds, COUNT(DISTINCT lower(artist||'|'||title)) songs,"
                      " SUM(completed) completed FROM plays WHERE user_id=?", (uid,)))
    lib = dict(db.one("SELECT COUNT(*) songs, COALESCE(SUM(duration),0) seconds FROM songs WHERE present=1"))
    key = "lower(artist), lower(title)"
    return jsonify(
        totals=tot, library=lib,
        top_songs=rows(f"SELECT title, artist, COUNT(*) plays, ROUND(SUM(seconds)) seconds FROM plays WHERE user_id=?"
                       f" GROUP BY {key} ORDER BY plays DESC, seconds DESC LIMIT 10", (uid,)),
        top_artists=rows("SELECT artist, COUNT(*) plays, ROUND(SUM(seconds)) seconds FROM plays WHERE user_id=? AND artist<>''"
                         " GROUP BY lower(artist) ORDER BY seconds DESC, plays DESC LIMIT 5", (uid,)),
        recent=rows("SELECT title, artist, listened_at, ROUND(seconds) seconds FROM plays WHERE user_id=? ORDER BY id DESC LIMIT 15", (uid,)),
        days=rows("SELECT date(listened_at,'unixepoch','localtime') day, ROUND(SUM(seconds)) seconds FROM plays"
                  " WHERE user_id=? AND listened_at>? GROUP BY day ORDER BY day", (uid, time.time() - 14 * 86400)),
        events=rows("SELECT kind, COUNT(*) c FROM events WHERE user_id=? GROUP BY kind ORDER BY c DESC", (uid,)))

# ---------------------------------------------------------------------------
# Playlists
# ---------------------------------------------------------------------------
def add_to_playlist(uid: str, name: str, paths: list[str], source: str = "manual") -> str:
    """Add tracks to the user's playlist called `name` (case-insensitive), creating it if needed."""
    r = db.one("SELECT id FROM playlists WHERE user_id=? AND lower(name)=lower(?)", (uid, name))
    if r: pid = r["id"]
    else:
        pid = uuid.uuid4().hex[:10]
        db.run("INSERT INTO playlists(id,user_id,name,source,created) VALUES(?,?,?,?,?)", (pid, uid, name, source, time.time()))
    pos = (db.one("SELECT COALESCE(MAX(position),-1) m FROM playlist_tracks WHERE playlist_id=?", (pid,))["m"]) + 1
    for p in paths:
        if p:
            cur = db.run("INSERT OR IGNORE INTO playlist_tracks(playlist_id,path,position,added) VALUES(?,?,?,?)", (pid, p, pos, time.time()))
            pos += cur.rowcount
    return pid

def on_move(old_rel: str, new_rel: str):
    """The auto-sorter moved a file: keep playlists, the songs table and history pointing at it."""
    name = Path(new_rel).name
    db.run("UPDATE OR IGNORE playlist_tracks SET path=? WHERE path=?", (new_rel, old_rel))
    db.run("UPDATE OR IGNORE songs SET path=?, name=?, folder=? WHERE path=?", (new_rel, name, str(Path(new_rel).parent).replace("\\", "/").replace(".", ""), old_rel))
    db.run("UPDATE plays SET path=? WHERE path=?", (new_rel, old_rel))

def _find_track(path: str):
    p = A.MUSIC_ROOT / path
    if p.is_file(): return p
    loose = A.MUSIC_ROOT / Path(path).name
    if loose.is_file(): return loose
    r = db.one("SELECT path FROM songs WHERE present=1 AND lower(name)=lower(?)", (Path(path).name,))
    return (A.MUSIC_ROOT / r["path"]) if r and (A.MUSIC_ROOT / r["path"]).is_file() else None

def _own_playlist(pid: str):
    uid = current_uid()
    r = db.one("SELECT * FROM playlists WHERE id=? AND user_id=?", (pid, uid))
    if not r: abort(404)
    return r

def _playlist_tracks(pid: str) -> list[dict]:
    tracks = []
    for r in db.q("SELECT path FROM playlist_tracks WHERE playlist_id=? ORDER BY position", (pid,)):
        f = _find_track(r["path"])
        if f: tracks.append(A._track_dict(f))
    return tracks


def _cover_url(pl) -> str | None:
    name = pl["cover"] if "cover" in pl.keys() else None
    if not name: return None
    return f"/api/playlists/{pl['id']}/cover?v={Path(str(name)).name}"


def browse_playlist(rel: str):
    pl = _own_playlist(rel.split("/", 1)[1])
    tracks = _playlist_tracks(pl["id"])
    cover = _cover_url(pl) or next((t["cover"] for t in tracks if t["cover"]), None)
    return jsonify({"path": f"__playlist__/{pl['id']}", "name": pl["name"], "icon": pl["icon"] or "queue_music",
                    "parent": "", "cover": cover, "folders": [], "tracks": tracks, "root": str(A.MUSIC_ROOT),
                    "playlist": True, "playlist_id": pl["id"],
                    "public": bool(pl["public"] if "public" in pl.keys() and pl["public"] is not None else 1),
                    "share_id": pl["share_id"] if "share_id" in pl.keys() else None})

@bp.get("/api/playlists")
def pl_list():
    rows = db.q("SELECT p.id, p.name, p.source, COALESCE(p.icon,'queue_music') icon, COUNT(t.path) count,"
                " COALESCE(p.public,1) public, p.share_id, p.cover FROM playlists p"
                " LEFT JOIN playlist_tracks t ON t.playlist_id=p.id WHERE p.user_id=? GROUP BY p.id ORDER BY p.created",
                (current_uid(),))
    out = []
    for r in rows:
        d = dict(r)
        d["public"] = bool(d.get("public", 1))
        d["cover"] = _cover_url(r)
        d["share_id"] = d.get("share_id") or None
        out.append(d)
    return jsonify(playlists=out)

@bp.post("/api/playlists")
def pl_create():
    uid = current_uid()
    name = ((request.get_json(silent=True) or {}).get("name") or "").strip()[:60]
    if not name: return jsonify(error="Give the playlist a name."), 400
    if db.one("SELECT 1 FROM playlists WHERE user_id=? AND lower(name)=lower(?)", (uid, name)):
        return jsonify(error=f'You already have a playlist called "{name}".'), 409
    pid = add_to_playlist(uid, name, [], "manual")
    icon = str((request.get_json(silent=True) or {}).get("icon") or "queue_music")
    if re.match(r"^[a-z_]{2,32}$", icon): db.run("UPDATE playlists SET icon=? WHERE id=?", (icon, pid))
    db.log_event(uid, "playlist_created", {"name": name})
    return jsonify(playlist={"id": pid, "name": name, "icon": icon})

@bp.patch("/api/playlists/<pid>")
def pl_rename(pid):
    _own_playlist(pid)
    d = request.get_json(silent=True) or {}
    if "name" in d:
        name = str(d.get("name") or "").strip()[:60]
        if not name: return jsonify(error="Name can't be empty."), 400
        if db.one("SELECT 1 FROM playlists WHERE user_id=? AND lower(name)=lower(?) AND id<>?", (current_uid(), name, pid)):
            return jsonify(error=f'You already have a playlist called "{name}".'), 409
        db.run("UPDATE playlists SET name=? WHERE id=?", (name, pid))
    if "icon" in d:
        icon = str(d.get("icon") or "")
        if not re.match(r"^[a-z_]{2,32}$", icon): return jsonify(error="Pick a valid icon."), 400
        db.run("UPDATE playlists SET icon=? WHERE id=?", (icon, pid))
    if "public" in d:
        db.run("UPDATE playlists SET public=? WHERE id=?", (1 if d.get("public") else 0, pid))
    row = db.one("SELECT * FROM playlists WHERE id=?", (pid,))
    return jsonify(ok=True, public=bool(row["public"]), share_id=row["share_id"], cover=_cover_url(row))

@bp.post("/api/playlists/<pid>/move")
def pl_move(pid):
    """Reorder playlists: drag & drop sends the full id order (or a to_index)."""
    _own_playlist(pid)
    d = request.get_json(silent=True) or {}
    rows = db.q("SELECT id FROM playlists WHERE user_id=? ORDER BY created, rowid", (current_uid(),))
    ids = [r["id"] for r in rows]
    if pid not in ids: abort(404)
    wanted = d.get("order")
    if isinstance(wanted, list) and wanted:
        wanted = [str(x) for x in wanted]
        if sorted(wanted) != sorted(ids): return jsonify(error="Playlist order is out of date — refresh and try again."), 409
        order = wanted
    else:
        i = ids.index(pid)
        if d.get("to_index") is not None:
            try: j = max(0, min(len(ids) - 1, int(d["to_index"])))
            except (TypeError, ValueError): j = i
        else:
            j = i - 1 if d.get("direction") == "up" else i + 1
        if j < 0 or j >= len(ids): return jsonify(ok=True, moved=False)
        order = ids[:]; order[i], order[j] = order[j], order[i]
    base = time.time() - len(ids)
    for k, other in enumerate(order):
        db.run("UPDATE playlists SET created=? WHERE id=? AND user_id=?", (base + k * 0.001, other, current_uid()))
    return jsonify(ok=True, moved=True, order=order)


@bp.post("/api/playlists/<pid>/tracks/move")
def pl_move_track(pid):
    """Move a song up/down inside a playlist, or into a different playlist."""
    _own_playlist(pid)
    d = request.get_json(silent=True) or {}
    path = str(d.get("path") or "")
    rows = db.q("SELECT path FROM playlist_tracks WHERE playlist_id=? ORDER BY position, added", (pid,))
    paths = [r["path"] for r in rows]
    if path not in paths: return jsonify(error="That song is not in this playlist."), 404
    target = d.get("playlist")
    if target:
        _own_playlist(target)
        pos = db.one("SELECT COALESCE(MAX(position),-1)+1 m FROM playlist_tracks WHERE playlist_id=?", (target,))["m"]
        db.run("INSERT OR IGNORE INTO playlist_tracks(playlist_id,path,position,added) VALUES(?,?,?,?)",
               (target, path, pos, time.time()))
        db.run("DELETE FROM playlist_tracks WHERE playlist_id=? AND path=?", (pid, path))
        return jsonify(ok=True, moved_to=target)
    wanted = d.get("order")
    if isinstance(wanted, list) and wanted:
        wanted = [str(x) for x in wanted]
        if sorted(wanted) != sorted(paths): return jsonify(error="Track order is out of date — reopen the playlist."), 409
        order = wanted
    else:
        i = paths.index(path); j = i - 1 if d.get("direction") == "up" else i + 1
        if d.get("to_index") is not None:
            try: j = max(0, min(len(paths) - 1, int(d["to_index"])))
            except (TypeError, ValueError): j = i
        if not (0 <= j < len(paths)): return jsonify(ok=True)
        order = paths[:]; order.insert(j, order.pop(i))
    for k, p in enumerate(order):
        db.run("UPDATE playlist_tracks SET position=? WHERE playlist_id=? AND path=?", (k, pid, p))
    return jsonify(ok=True)

def _norm_track(path: str) -> str:
    p = A.resolve(path)
    if not p.is_file() or p.suffix.lower() not in A.AUDIO_EXT: abort(404)
    return A.rel_of(p)

@bp.post("/api/playlists/<pid>/tracks")
def pl_add(pid):
    _own_playlist(pid)
    rel = _norm_track((request.get_json(silent=True) or {}).get("path", ""))
    pos = db.one("SELECT COALESCE(MAX(position),-1)+1 m FROM playlist_tracks WHERE playlist_id=?", (pid,))["m"]
    cur = db.run("INSERT OR IGNORE INTO playlist_tracks(playlist_id,path,position,added) VALUES(?,?,?,?)", (pid, rel, pos, time.time()))
    return jsonify(added=cur.rowcount > 0)

@bp.delete("/api/playlists/<pid>")
def pl_delete(pid):
    """Delete a playlist and its track list; the audio files stay in the library."""
    _own_playlist(pid)
    db.run("DELETE FROM playlist_tracks WHERE playlist_id=?", (pid,))
    db.run("DELETE FROM playlists WHERE id=?", (pid,))
    if COVER_DIR:
        for old in COVER_DIR.glob(f"{pid}.*"):
            try: old.unlink()
            except OSError: pass
    db.log_event(current_uid(), "playlist_deleted", {"id": pid})
    return jsonify(ok=True)

@bp.delete("/api/playlists/<pid>/tracks")
def pl_remove(pid):
    _own_playlist(pid)
    name = Path((request.get_json(silent=True) or {}).get("path", "")).name
    for r in db.q("SELECT path FROM playlist_tracks WHERE playlist_id=?", (pid,)):
        if Path(r["path"]).name == name:
            db.run("DELETE FROM playlist_tracks WHERE playlist_id=? AND path=?", (pid, r["path"]))
    return jsonify(ok=True)

# ---------------------------------------------------------------------------
# Liked Songs + Recently played (Spotify's two most-used library views)
# ---------------------------------------------------------------------------
@bp.get("/api/likes")
def api_likes():
    rows = db.q("SELECT path, at FROM likes WHERE user_id=? ORDER BY at DESC", (current_uid(),))
    return jsonify(paths=[r["path"] for r in rows], likes=[dict(r) for r in rows])

@bp.post("/api/likes")
def api_like():
    """Toggle one song in Liked Songs. Body: {path, liked?} — omitted `liked` means like."""
    uid = current_uid()
    user = current_user()
    if not user or user.get("provider") == "guest":
        return jsonify(error="Sign in to save songs to Liked Songs.", login_required=True), 403
    d = request.get_json(silent=True) or {}
    raw = str(d.get("path") or "").strip()
    if not raw: return jsonify(error="Missing song"), 400
    try:
        p = A.resolve(raw)
        path = A.rel_of(p)
        if not p.is_file() or p.suffix.lower() not in A.AUDIO_EXT: return jsonify(error="That song is not in your library."), 404
    except Exception:
        return jsonify(error="That song is not in your library."), 404
    if d.get("liked") is False:
        db.run("DELETE FROM likes WHERE user_id=? AND path=?", (uid, path))
        db.log_event(uid, "unlike", {"path": path})
        return jsonify(ok=True, liked=False)
    db.run("INSERT INTO likes(user_id,path,at) VALUES(?,?,?) ON CONFLICT(user_id,path) DO NOTHING",
           (uid, path, time.time()))
    db.log_event(uid, "like", {"path": path})
    return jsonify(ok=True, liked=True)

@bp.get("/api/recent")
def api_recent():
    """The last distinct songs this listener played, newest first."""
    uid = current_uid()
    rows = db.q("SELECT path, title, artist, listened_at FROM plays"
                " WHERE user_id=? AND path<>'' ORDER BY listened_at DESC LIMIT 200", (uid,))
    seen, out = set(), []
    for r in rows:
        if r["path"] in seen: continue
        seen.add(r["path"])
        out.append({"path": r["path"], "title": r["title"], "artist": r["artist"], "at": r["listened_at"]})
        if len(out) >= 12: break
    return jsonify(tracks=out, more=len(out) >= 12)

# ---------------------------------------------------------------------------
# Recommendations (from the plays table) + optional auto-download
# ---------------------------------------------------------------------------
_reco: dict[str, dict] = {}

def _top_songs(uid: str, n: int = 8):
    return [(f"{r['artist']} - {r['title']}" if r["artist"] else r["title"], r["c"]) for r in db.q(
        "SELECT artist, title, COUNT(*) c, SUM(seconds) s FROM plays WHERE user_id=? GROUP BY lower(artist), lower(title)"
        " ORDER BY c DESC, s DESC LIMIT ?", (uid, n))]

def _recent_searches(uid: str, n: int = 8) -> list[str]:
    """The listener's own recent searches — the model learns each person separately from these."""
    out, seen = [], set()
    for r in db.q("SELECT data FROM events WHERE user_id=? AND kind='search' ORDER BY at DESC LIMIT 200", (uid,)):
        try: q = (json.loads(r["data"] or "{}") or {}).get("q") or ""
        except Exception: q = ""
        q = str(q).strip()[:120]
        if q and q.lower() not in seen:
            seen.add(q.lower()); out.append(q)
        if len(out) >= n: break
    return out


def _top_artists(uid: str, n: int = 6) -> list[str]:
    return [r["artist"] for r in db.q(
        "SELECT artist FROM plays WHERE user_id=? AND artist<>'' GROUP BY lower(artist)"
        " ORDER BY COUNT(*) DESC LIMIT ?", (uid, n))]


def get_recs(uid: str, force: bool = False) -> list[str]:
    u = _user(uid); top = _top_songs(uid); prefs = u["prefs"]
    artists = [x for x in (prefs.get("artists") or []) if x]
    searches = _recent_searches(uid, 6)
    if not top and not artists and not searches and not (prefs.get("languages") or prefs.get("genres")): return []
    key = json.dumps([top, prefs, searches])
    c = _reco.get(uid)
    if c and c["key"] == key and not force and time.time() - c["t"] < 3600: return c["data"]
    if not A.ALL_KEYS or A.ai_seconds_until_available() > 0: return c["data"] if c else []
    hist = "\n".join(f"{s} (played {n}x)" for s, n in top) or "(nothing played yet)"
    prompt = (f"Build a personal music recommendation list for ONE listener.\n"
              f"Their most played songs:\n{hist}\n"
              f"Favourite artists chosen at signup: {', '.join(artists) or 'none yet'}.\n"
              f"Recent searches: {', '.join(searches) or 'none yet'}.\n"
              f"Preferred languages: {', '.join(prefs.get('languages') or []) or 'any'}. "
              f"Preferred genres: {', '.join(prefs.get('genres') or []) or 'any'}.\n"
              "Recommend 8 real, well-known songs that fit this specific taste and are NOT in the played list. "
              "Mix safe picks with 2 discoveries. Reply with ONLY a JSON array of strings 'Artist - Title'.")
    data = A._extract_json(A._query_ai(prompt, max_tokens=360))
    if isinstance(data, list):
        recs = [str(x).strip() for x in data if str(x).strip()][:8]
        _reco[uid] = {"key": key, "t": time.time(), "data": recs}
        return recs
    return c["data"] if c else []

@bp.get("/api/recommendations")
def api_recs():
    uid = current_uid(); u = _user(uid)
    prefs = u["prefs"] if u else {}
    return jsonify(recommendations=get_recs(uid, force=request.args.get("force") == "1"),
                   artists=(prefs.get("artists") or [])[:12],
                   top_artists=_top_artists(uid, 6),
                   searches=_recent_searches(uid, 6))

# ---------------------------------------------------------------------------
# Search history (per listener, from the events log)
# ---------------------------------------------------------------------------
@bp.get("/api/search/history")
def api_search_history():
    return jsonify(history=_recent_searches(current_uid(), 12))

@bp.delete("/api/search/history")
def api_search_history_clear():
    """Clear all search history, or delete a single query when ?q= is supplied."""
    uid = current_uid()
    body = request.get_json(silent=True) or {}
    q = (request.args.get("q") or body.get("q") or "").strip()
    if not q:
        db.run("DELETE FROM events WHERE user_id=? AND kind='search'", (uid,))
        return jsonify(ok=True, cleared="all")
    ids = []
    for r in db.q("SELECT id, data FROM events WHERE user_id=? AND kind='search'", (uid,)):
        try: val = (json.loads(r["data"] or "{}") or {}).get("q") or ""
        except Exception: val = ""
        if str(val).strip().lower() == q.lower():
            ids.append((r["id"],))
    if ids: db.many("DELETE FROM events WHERE id=?", ids)
    return jsonify(ok=True, cleared=len(ids))

@bp.post("/api/recent/delete")
def api_recent_delete():
    """Remove one song from this listener's Recently played history."""
    body = request.get_json(silent=True) or {}
    path = str(body.get("path") or "").strip()
    if not path: return jsonify(error="Missing path"), 400
    db.run("DELETE FROM plays WHERE user_id=? AND path=?", (current_uid(), path))
    return jsonify(ok=True)

# ---------------------------------------------------------------------------
# Local typo-tolerant search + lyrics search
# ---------------------------------------------------------------------------
@bp.get("/api/search/local")
def api_search_local():
    q = (request.args.get("q") or "").strip()
    if not q: return jsonify(results=[], count=0)
    results = A._fuzzy_local_search(q, limit=100)
    return jsonify(results=results, count=len(results))


def _lyric_snippet(text: str, q: str, span: int = 120) -> str:
    low, needle = text.lower(), q.lower()
    i = low.find(needle)
    if i < 0: return ""
    a, b = max(0, i - span // 2), min(len(text), i + len(needle) + span // 2)
    line = " ".join(text[a:b].split())
    return ("…" if a else "") + line + ("…" if b < len(text) else "")


@bp.get("/api/lyrics/search")
def api_search_lyrics():
    """Search the cached lyrics of downloaded songs first, then lrclib for anything else."""
    q = (request.args.get("q") or "").strip()
    if len(q) < 2:
        return jsonify(results=[], count=0)
    by_path = {t["path"]: t for t in A._library_tracks()}
    seen: set[str] = set()
    out: list[dict] = []
    for r in db.q("SELECT path, text FROM lyrics WHERE found=1 AND text IS NOT NULL"):
        text = r["text"] or ""
        if q.lower() not in text.lower():
            continue
        t = by_path.get(r["path"])
        if not t or t["path"] in seen:
            continue
        seen.add(t["path"])
        out.append({"title": t.get("title"), "artist": t.get("artist"), "album": t.get("album"),
                    "path": t["path"], "cover": t.get("cover"), "duration": t.get("duration"),
                    "snippet": _lyric_snippet(text, q), "source": "library", "in_library": True})
    if len(out) < 12:
        try:
            r = requests.get("https://lrclib.net/api/search", params={"q": q},
                             headers={"User-Agent": "Musify/2.0 (local music player)"}, timeout=12)
            for d in (r.json() or [])[:12] if r.ok else []:
                text = d.get("plainLyrics") or d.get("syncedLyrics") or ""
                if not text.strip():
                    continue
                title = str(d.get("trackName") or "").strip()
                artist = str(d.get("artistName") or "").strip()
                if not title:
                    continue
                existing = A._existing_path_for_title(title, artist.split(",")[0].strip())
                key = (title.lower(), artist.lower())
                if existing in seen or key in seen:
                    continue
                seen.add(existing or key)
                out.append({"title": title, "artist": artist, "album": d.get("albumName") or "",
                            "path": existing, "cover": None, "duration": d.get("duration"),
                            "snippet": _lyric_snippet(text, q) or " ".join(text.split())[:140],
                            "source": "lrclib", "in_library": bool(existing)})
        except Exception as exc:
            print(f"[lyrics] online search failed: {exc}")
    return jsonify(results=out[:20], count=len(out))


def _download_one(query: str) -> str | None:
    opts, ffmpeg_exe = A._yt_audio_options(str(A.MUSIC_ROOT / "%(title)s.%(ext)s"))
    target = query if query.startswith("http") else f"ytsearch1:{query}"
    with A.yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(target, download=True)
        entry = (info.get("entries") or [info])[0]
        rd = (entry.get("requested_downloads") or [{}])[0]
        prepared = Path(ydl.prepare_filename(entry))
        fallback = prepared.with_suffix(".mp3") if ffmpeg_exe else prepared
        fp = rd.get("filepath") or str(fallback)
        p = Path(fp).resolve()
        return A.rel_of(p) if p.is_file() else None

_busy_users: set[str] = set()
_busy_lock = threading.Lock()
_prefetch_at: dict[str, float] = {}


def _rec_worker(uid: str, job: str | None, limit: int, manual: bool):
    upd = (lambda **k: A._update_job(job, **k)) if job else (lambda **k: None)
    with _busy_lock:
        if uid in _busy_users:
            upd(status="done", message="Already fetching your next songs…"); return
        _busy_users.add(uid)
    try:
        if not A.YTDLP_OK: upd(status="error", message="yt-dlp is not installed."); return
        u = _user(uid); today = time.strftime("%Y-%m-%d")
        count = u["rec_count"] if u["rec_day"] == today else 0
        left = rt("auto_rec_per_day") - count
        if left <= 0: upd(status="done", message="Daily download limit reached — more tomorrow."); return
        upd(status="running", message="Finding songs you'll like…")
        recs = get_recs(uid, force=manual)
        if not recs:
            upd(status="done", message="Play a few songs so I can learn your taste."); return
        owned = A._get_existing_signatures()
        paths, got = [], 0
        for rec in recs:
            if got >= min(limit, left): break
            sig = A._normalize_str(rec)
            if sig in owned or db.one("SELECT 1 FROM rec_seen WHERE user_id=? AND sig=?", (uid, sig)): continue
            db.run("INSERT OR IGNORE INTO rec_seen(user_id,sig,at) VALUES(?,?,?)", (uid, sig, time.time()))
            upd(status="running", message=f"Downloading “{rec}”…")
            try:
                rel = _download_one(rec)
                if rel: paths.append(rel); got += 1
            except Exception as e:
                print(f"[recs] could not download {rec}: {e}")
                health_event("download_failed", {"source": "recommendations", "query": rec,
                                                "error": str(e)[:200]}, ok=False)
        _set(uid, rec_day=today, rec_count=count + got)
        if paths: A.scan_in_background()
        # Songs land in the library only — playlists are always created by the listener.
        upd(status="done", message=(f'Added {got} new song{"s" if got != 1 else ""} to your library.' if got else "Nothing new to download right now."))
    except Exception as e:
        upd(status="error", message=str(e))
    finally:
        with _busy_lock:
            _busy_users.discard(uid)


def prefetch_for_user(uid: str, ahead: int | None = None) -> None:
    """Download, in the background, the songs this listener is predicted to play next.

    Called on every play so the upcoming picks are already in the library when they
    reach the queue — no prompt and no consent step."""
    if not uid or uid == "?": return
    now = time.time()
    with _busy_lock:
        if now - _prefetch_at.get(uid, 0) < PREFETCH_GAP: return
        _prefetch_at[uid] = now
    threading.Thread(target=_rec_worker,
                     args=(uid, None, ahead if ahead is not None else rt("prefetch_ahead"), False),
                     daemon=True).start()


@bp.post("/api/recommendations/download")
def api_recs_download():
    job = uuid.uuid4().hex
    with A._jobs_lock: A._jobs[job] = {"status": "queued", "message": "Queued…"}
    threading.Thread(target=_rec_worker, args=(current_uid(), job, AUTO_REC_PER_RUN, True), daemon=True).start()
    return jsonify(job_id=job)

def _auto_loop():
    """Every active listener gets the full recommendation shelf downloaded automatically."""
    time.sleep(90)
    while True:
        if worker_paused("recommendations"):
            worker_beat("recommendations", "paused")
        else:
            try:
                rows = db.q("SELECT id FROM users WHERE status='active'")
                for r in rows:
                    if worker_paused("recommendations"): break
                    _rec_worker(r["id"], None, rt("auto_rec_per_run"), False)
                worker_beat("recommendations", f"{len(rows)} active listener(s)")
            except Exception as e:
                print(f"[recs] auto loop error: {e}")
                worker_error("recommendations", e)
        time.sleep(max(60, rt("auto_rec_interval")))

# ---------------------------------------------------------------------------
# Trending — songs hot right now get pulled in automatically, no user action needed
# ---------------------------------------------------------------------------
def _global_trending(n: int = 10) -> list[str]:
    """What this library's own listeners have been playing most in the last 7 days."""
    rows = db.q("SELECT artist, title, COUNT(*) c FROM plays WHERE listened_at>? AND title<>''"
                " GROUP BY lower(artist), lower(title) ORDER BY c DESC LIMIT ?",
                (time.time() - 7 * 86400, n))
    return [f"{r['artist']} - {r['title']}" if r["artist"] else r["title"] for r in rows]

def _online_trending(n: int = 10) -> list[str]:
    """Falls back to a live online chart search when there isn't enough local play history yet."""
    if not A.YTDLP_OK: return []
    out: list[str] = []
    try:
        opts = {"format": "bestaudio/best", "noplaylist": True, "quiet": True, "extract_flat": "in_playlist",
                "nocheckcertificate": True, "ignoreerrors": True, "user_agent": A._UA}
        opts.update(A._yt_cookies_options())
        with A.yt_dlp.YoutubeDL(opts) as ydl:
            for query in TRENDING_QUERIES:
                info = ydl.extract_info(f"ytsearch{n}:{query}", download=False)
                for e in (info or {}).get("entries", []) or []:
                    if e and e.get("title"): out.append(e["title"])
                if len(out) >= n: break
    except Exception as ex:
        print(f"[trending] online lookup failed: {ex}")
    return out[:n]

def get_trending(n: int = 10) -> list[str]:
    songs = _global_trending(n)
    if len(songs) < n:
        songs += [s for s in _online_trending(n - len(songs)) if s not in songs]
    return songs[:n]

@bp.get("/api/trending")
def api_trending():
    return jsonify(trending=get_trending())

def _trending_worker():
    """Pull trending *songs* into the shared library — music only, official uploads only,
    and never an automatic playlist (listeners make their own)."""
    try:
        if not A.YTDLP_OK: return
        owned = A._get_existing_signatures()
        got = 0
        per_run = max(1, rt("trending_per_run"))
        for query in TRENDING_QUERIES:
            if got >= per_run: break
            try: results = A._search_songs(query, per_run)
            except Exception as e:
                print(f"[trending] search failed for {query!r}: {e}"); continue
            for item in results:
                if got >= per_run: break
                sig = A._normalize_str(item.get("title") or "")
                if not sig or sig in owned: continue
                try:
                    if _download_one(item["url"]):
                        got += 1; owned.add(sig)
                        print(f"[trending] downloaded {item['title']}")
                except Exception as e:
                    print(f"[trending] could not download {item.get('title')}: {e}")
                    health_event("download_failed", {"source": "trending", "query": item.get("title") or "",
                                                    "error": str(e)[:200]}, ok=False)
        if got:
            A.scan_in_background()
            print(f"[trending] {got} trending song(s) added to the library.")
    except Exception as e:
        print(f"[trending] worker error: {e}")

def _trending_loop():
    time.sleep(60)
    while True:
        if worker_paused("trending"):
            worker_beat("trending", "paused")
        else:
            try:
                _trending_worker()
                worker_beat("trending")
            except Exception as e:
                print(f"[trending] loop error: {e}")
                worker_error("trending", e)
        time.sleep(max(300, rt("trending_interval")))

# ---------------------------------------------------------------------------
# Admin console — /admin (password in MUSIFY_ADMIN_PASSWORD, default below)
# ---------------------------------------------------------------------------
def _admin_ok() -> bool:
    return bool(session.get("admin"))

def _admin_guard():
    if not _admin_ok(): return jsonify(error="Admin login required."), 401
    return None


def _audit(action: str, target: str = "", detail: dict | None = None, ok: bool = True) -> None:
    """Every console write lands in admin_audit_log so the Audit Log tab can show it."""
    db.audit(action, target=target, detail=detail or {}, actor="console",
             ip=(request.remote_addr or ""), ok=ok)


def _admin_label(uid: str) -> str:
    """A human name for the audit trail, captured before a delete wipes the row."""
    r = db.one("SELECT name, username, email FROM users WHERE id=?", (uid,))
    if not r: return uid
    return r["name"] or r["username"] or r["email"] or uid


_USER_STATUS_ACTIONS = {"ban": "banned", "unban": "active", "activate": "active", "deactivate": "deactivated"}
_USER_ACTIONS = (*_USER_STATUS_ACTIONS, "delete", "reset")


def _apply_user_action(uid: str, action: str) -> dict | None:
    """Run one lifecycle action on one account. None means the account no longer exists."""
    if action not in _USER_ACTIONS:
        raise ValueError("Unknown action.")
    if not db.one("SELECT id FROM users WHERE id=?", (uid,)):
        return None
    if action in _USER_STATUS_ACTIONS:
        status = _USER_STATUS_ACTIONS[action]
        db.run("UPDATE users SET status=? WHERE id=?", (status, uid))
        return {"status": status}
    if action == "delete":
        for old in AVATAR_DIR.glob(f"{uid}.*"):
            try: old.unlink()
            except OSError: pass
        db.run("DELETE FROM users WHERE id=?", (uid,))
        _reco.pop(uid, None)
        return {"deleted": True}
    db.run("DELETE FROM rec_seen WHERE user_id=?", (uid,))
    db.run("DELETE FROM events WHERE user_id=? AND kind='search'", (uid,))
    _reco.pop(uid, None)
    return {"reset": True}

@bp.get("/admin")
def admin_page():
    page = Path(__file__).parent / "admin.html"
    if not page.is_file(): return "<h1>Admin console not installed</h1>", 404
    return send_file(page)

@bp.get("/api/admin/session")
def admin_session():
    return jsonify(logged_in=_admin_ok())

@bp.post("/api/admin/login")
def admin_login():
    d = request.get_json(silent=True) or {}
    given = str(d.get("password") or "")
    if not secrets.compare_digest(given, ADMIN_PASSWORD):
        time.sleep(0.5)
        return jsonify(error="Wrong password."), 401
    session["admin"] = True; session.permanent = True
    return jsonify(ok=True)

@bp.post("/api/admin/logout")
def admin_logout():
    session.pop("admin", None)
    return jsonify(ok=True)

def _dir_size(path: Path) -> tuple[int, int]:
    total = files = 0
    try:
        for root, _dirs, names in os.walk(path):
            for n in names:
                try:
                    total += os.path.getsize(os.path.join(root, n)); files += 1
                except OSError:
                    pass
    except OSError:
        pass
    return total, files

@bp.get("/api/admin/stats")
def admin_stats():
    g = _admin_guard()
    if g: return g
    import psutil
    counts = {r["status"]: r["c"] for r in db.q("SELECT COALESCE(status,'active') status, COUNT(*) c FROM users GROUP BY status")}
    total = sum(counts.values())
    plays = dict(db.one("SELECT COUNT(*) n, COALESCE(SUM(seconds),0) secs FROM plays"))
    today = dict(db.one("SELECT COUNT(*) n FROM plays WHERE listened_at>?", (time.time() - 86400,)))
    lib = dict(db.one("SELECT COUNT(*) n, COALESCE(SUM(duration),0) secs FROM songs WHERE present=1"))
    music_bytes, music_files = _dir_size(A.MUSIC_ROOT)
    avatar_bytes, _ = _dir_size(AVATAR_DIR) if AVATAR_DIR else (0, 0)
    db_file = Path(db.PATH) if db.PATH else None
    db_bytes = sum((p.stat().st_size for p in (db_file, Path(str(db_file) + "-wal"), Path(str(db_file) + "-shm")) if p and p.exists()), 0) if db_file else 0
    try: disk = psutil.disk_usage(str(A.DATA_ROOT))
    except OSError: disk = None
    vm = psutil.virtual_memory()
    proc = psutil.Process()
    try: proc.cpu_percent(None)
    except Exception: pass
    time.sleep(0.15)
    try: proc_cpu = proc.cpu_percent(None)
    except Exception: proc_cpu = 0.0
    lat = []
    for _ in range(12):
        t0 = time.perf_counter(); db.one("SELECT COUNT(*) c FROM songs WHERE present=1"); lat.append((time.perf_counter() - t0) * 1000)
    ev = dict(db.one("SELECT (SELECT COUNT(*) FROM events WHERE kind='search') searches,"
                     " (SELECT COUNT(*) FROM events WHERE kind='search' AND at>?) searches_24h,"
                     " (SELECT COUNT(*) FROM events) events", (time.time() - 86400,)))
    return jsonify(
        users={"total": total, "active": counts.get("active", 0), "banned": counts.get("banned", 0),
               "deactivated": counts.get("deactivated", 0), "deleted": counts.get("deleted", 0),
               "onboarded": db.one("SELECT COUNT(*) c FROM users WHERE onboarded=1")["c"],
               "new_7d": db.one("SELECT COUNT(*) c FROM users WHERE created>?", (time.time() - 7 * 86400,))["c"]},
        plays={"total": plays["n"], "hours": round((plays["secs"] or 0) / 3600, 1), "last_24h": today["n"]},
        library={"tracks": lib["n"], "hours": round((lib["secs"] or 0) / 3600, 1)},
        storage={"music_bytes": music_bytes, "music_files": music_files, "db_bytes": db_bytes,
                 "avatar_bytes": avatar_bytes, "free_bytes": disk.free if disk else None,
                 "total_bytes": disk.total if disk else None},
        server={"cpu": psutil.cpu_percent(interval=0.2), "proc_cpu": proc_cpu,
                "ram_used": vm.used, "ram_total": vm.total, "ram_percent": vm.percent,
                "proc_rss": proc.memory_info().rss, "uptime": int(time.time() - _STARTED_AT),
                "latency_ms": round(sum(lat) / len(lat), 3), "platform": sys.platform},
        activity={"searches": ev["searches"], "searches_24h": ev["searches_24h"], "events": ev["events"]})

def _admin_user_where() -> tuple[str, list, dict]:
    """The WHERE clause shared by the users table, the CSV export and anything else filtered."""
    q = (request.args.get("q") or "").strip().lower()[:80]
    status = (request.args.get("status") or "").strip().lower()
    if status not in ("active", "banned", "deactivated", "deleted"):
        status = ""
    where, args = [], []
    if q:
        like = f"%{q}%"
        where.append("(lower(COALESCE(u.name,'')) LIKE ? OR lower(COALESCE(u.username,'')) LIKE ?"
                     " OR lower(COALESCE(u.email,'')) LIKE ? OR lower(u.id) LIKE ?)")
        args += [like, like, like, like]
    if status:
        where.append("COALESCE(u.status,'active')=?")
        args.append(status)
    return ((" WHERE " + " AND ".join(where)) if where else ""), args, {"q": q, "status": status}


_USER_SELECT = ("SELECT u.id, u.name, u.username, u.email, u.provider, COALESCE(u.status,'active') status,"
                " u.created, u.last_login, u.onboarded, u.rec_day, u.rec_count, u.prefs,"
                " (SELECT COUNT(*) FROM plays p WHERE p.user_id=u.id) plays,"
                " (SELECT COALESCE(SUM(seconds),0) FROM plays p WHERE p.user_id=u.id) seconds,"
                " (SELECT COUNT(*) FROM playlists l WHERE l.user_id=u.id) playlists"
                " FROM users u")


def _page_args(default_size: int = 25) -> tuple[int, int]:
    try: page = max(1, int(request.args.get("page") or 1))
    except (TypeError, ValueError): page = 1
    try: per_page = max(5, min(200, int(request.args.get("per_page") or default_size)))
    except (TypeError, ValueError): per_page = default_size
    return page, per_page


def _user_row(r) -> dict:
    d = dict(r)
    try: d["artists"] = (json.loads(d.get("prefs") or "{}") or {}).get("artists") or []
    except Exception: d["artists"] = []
    d.pop("prefs", None)
    today = time.strftime("%Y-%m-%d")
    d["downloads_today"] = int(d.get("rec_count") or 0) if (d.pop("rec_day", "") or "") == today else 0
    d.pop("rec_count", None)
    return d


def _iso(ts) -> str:
    try: return time.strftime("%Y-%m-%d %H:%M", time.localtime(float(ts))) if ts else ""
    except (TypeError, ValueError): return ""


def _csv_safe(v) -> str:
    """Stop a spreadsheet from running a name like `=cmd()` as a formula."""
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


@bp.get("/api/admin/users")
def admin_users():
    """One page of accounts, filtered and paginated in SQL (not in the browser)."""
    g = _admin_guard()
    if g: return g
    where, args, filters = _admin_user_where()
    page, per_page = _page_args()
    total = db.one(f"SELECT COUNT(*) c FROM users u{where}", tuple(args))["c"]
    pages = max(1, (total + per_page - 1) // per_page)
    page = min(page, pages)
    rows = db.q(f"{_USER_SELECT}{where} ORDER BY u.created DESC LIMIT ? OFFSET ?",
                tuple(args) + (per_page, (page - 1) * per_page))
    counts = {r["status"]: r["c"] for r in
              db.q("SELECT COALESCE(status,'active') status, COUNT(*) c FROM users GROUP BY status")}
    return jsonify(users=[_user_row(r) for r in rows], total=total, page=page, per_page=per_page,
                   pages=pages, counts=counts, download_limit=rt("auto_rec_per_day"), filters=filters)


@bp.get("/api/admin/users.csv")
def admin_users_csv():
    """Export every account the current filters match — not just the visible page."""
    g = _admin_guard()
    if g: return g
    where, args, filters = _admin_user_where()
    rows = db.q(f"{_USER_SELECT}{where} ORDER BY u.created DESC LIMIT 20000", tuple(args))
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["id", "name", "username", "email", "provider", "status", "plays", "seconds",
                "playlists", "joined", "last_login", "onboarded", "downloads_today"])
    for r in rows:
        d = _user_row(r)
        w.writerow([_csv_safe(d.get(k)) for k in ("id", "name", "username", "email", "provider", "status")]
                   + [d["plays"], round(float(d["seconds"] or 0), 1), d["playlists"],
                      _iso(d.get("created")), _iso(d.get("last_login")),
                      1 if d["onboarded"] else 0, d["downloads_today"]])
    _audit("export_csv", "users", {"rows": len(rows), **filters})
    resp = Response(buf.getvalue(), mimetype="text/csv")
    resp.headers["Content-Disposition"] = f'attachment; filename="musify-users-{time.strftime("%Y%m%d-%H%M")}.csv"'
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp.post("/api/admin/users/bulk")
def admin_users_bulk():
    """Apply one lifecycle action to every checked account, then log it once."""
    g = _admin_guard()
    if g: return g
    d = request.get_json(silent=True) or {}
    action = str(d.get("action") or "").strip().lower()
    raw = d.get("ids") if isinstance(d.get("ids"), list) else []
    ids = [str(x).strip() for x in raw if isinstance(x, (str, int)) and str(x).strip()][:500]
    if action not in _USER_ACTIONS:
        return jsonify(error="Pick a bulk action first."), 400
    if not ids:
        return jsonify(error="Select at least one account."), 400
    changed, missing, labels = [], [], {}
    for uid in dict.fromkeys(ids):
        label = _admin_label(uid)
        try: res = _apply_user_action(uid, action)
        except ValueError: res = None
        if res is None:
            missing.append(uid)
        else:
            changed.append(uid); labels[uid] = label
    _audit("bulk_" + action, ", ".join(changed)[:200],
           {"count": len(changed), "ids": changed[:200], "labels": dict(list(labels.items())[:50]),
            "missing": missing[:50]})
    done = {"ban": "banned", "unban": "unbanned", "activate": "activated",
            "deactivate": "deactivated", "delete": "deleted", "reset": "reset"}[action]
    return jsonify(ok=True, action=action, affected=len(changed), ids=changed, missing=missing,
                   message=f"{len(changed)} account(s) {done}." +
                           (f" {len(missing)} were already gone." if missing else ""))


@bp.get("/api/admin/users/<uid>")
def admin_user_detail(uid):
    """Everything the console's detail modal shows for one account."""
    g = _admin_guard()
    if g: return g
    r = db.one("SELECT * FROM users WHERE id=?", (uid,))
    if not r: return jsonify(error="That user no longer exists."), 404
    d = dict(r)
    try: prefs = json.loads(d.pop("prefs", None) or "{}") or {}
    except Exception: prefs = {}
    today = time.strftime("%Y-%m-%d")
    used = int(d.get("rec_count") or 0) if (d.get("rec_day") or "") == today else 0
    top = [dict(x) for x in db.q(
        "SELECT COALESCE(NULLIF(TRIM(title),''), NULLIF(path,''), 'Unknown song') title,"
        " COALESCE(NULLIF(TRIM(artist),''), 'Unknown artist') artist,"
        " COUNT(*) plays, COALESCE(SUM(seconds),0) seconds, MAX(listened_at) last_at"
        " FROM plays WHERE user_id=? GROUP BY 1, 2 ORDER BY plays DESC, seconds DESC LIMIT 10", (uid,))]
    playlists = [dict(x) for x in db.q(
        "SELECT l.id, l.name, COALESCE(l.icon,'queue_music') icon, l.created,"
        " COALESCE(l.public,1) public, l.share_id,"
        " (SELECT COUNT(*) FROM playlist_tracks t WHERE t.playlist_id=l.id) tracks"
        " FROM playlists l WHERE l.user_id=? ORDER BY l.created DESC LIMIT 40", (uid,))]
    totals = dict(db.one("SELECT COUNT(*) plays, COALESCE(SUM(seconds),0) seconds,"
                         " COALESCE(SUM(completed),0) completed FROM plays WHERE user_id=?", (uid,)))
    return jsonify(
        user={"id": d["id"], "name": d.get("name") or "", "username": d.get("username") or "",
              "email": d.get("email") or "", "picture": d.get("picture") or "",
              "provider": d.get("provider") or "", "status": d.get("status") or "active",
              "created": d.get("created"), "last_login": d.get("last_login"),
              "onboarded": bool(d.get("onboarded"))},
        prefs={"artists": prefs.get("artists") or [], "languages": prefs.get("languages") or [],
               "genres": prefs.get("genres") or []},
        counts={"plays": totals["plays"], "seconds": round(float(totals["seconds"] or 0), 1),
                "completed": totals["completed"],
                "likes": db.one("SELECT COUNT(*) c FROM likes WHERE user_id=?", (uid,))["c"],
                "playlists": len(playlists),
                "events": db.one("SELECT COUNT(*) c FROM events WHERE user_id=?", (uid,))["c"]},
        quota={"day": today, "used": used, "limit": rt("auto_rec_per_day"),
               "remaining": max(0, rt("auto_rec_per_day") - used)},
        top_songs=top, playlists=playlists)


@bp.get("/api/admin/audit")
def admin_audit():
    """The Audit Log tab: newest first, filterable by free text and by action."""
    g = _admin_guard()
    if g: return g
    q = (request.args.get("q") or "").strip().lower()[:80]
    action = (request.args.get("action") or "").strip()[:60]
    page, per_page = _page_args(50)
    where, args = [], []
    if q:
        like = f"%{q}%"
        where.append("(lower(action) LIKE ? OR lower(COALESCE(target,'')) LIKE ?"
                     " OR lower(COALESCE(detail,'')) LIKE ? OR lower(COALESCE(ip,'')) LIKE ?)")
        args += [like, like, like, like]
    if action:
        where.append("action=?")
        args.append(action)
    w = (" WHERE " + " AND ".join(where)) if where else ""
    total = db.one(f"SELECT COUNT(*) c FROM admin_audit_log{w}", tuple(args))["c"]
    pages = max(1, (total + per_page - 1) // per_page)
    page = min(page, pages)
    rows = db.q(f"SELECT * FROM admin_audit_log{w} ORDER BY at DESC, id DESC LIMIT ? OFFSET ?",
                tuple(args) + (per_page, (page - 1) * per_page))
    out = []
    for r in rows:
        d = dict(r)
        try: d["detail"] = json.loads(d.get("detail") or "{}")
        except Exception: d["detail"] = {}
        out.append(d)
    actions = [{"action": r["action"], "count": r["c"]} for r in
               db.q("SELECT action, COUNT(*) c FROM admin_audit_log GROUP BY action ORDER BY c DESC LIMIT 40")]
    return jsonify(entries=out, total=total, page=page, per_page=per_page, pages=pages,
                   actions=actions, filters={"q": q, "action": action})


@bp.post("/api/admin/users/<uid>/<action>")
def admin_user_action(uid, action):
    g = _admin_guard()
    if g: return g
    label = _admin_label(uid)
    try: res = _apply_user_action(uid, action)
    except ValueError as e:
        return jsonify(error=str(e)), 400
    if res is None:
        _audit(action, uid, {"error": "not found"}, ok=False)
        return jsonify(error="That user no longer exists."), 404
    _audit(action, uid, {"label": label, **res})
    return jsonify(ok=True, **res)

@bp.post("/api/admin/maintenance")
def admin_maintenance():
    g = _admin_guard()
    if g: return g
    action = (request.get_json(silent=True) or {}).get("action")
    if action == "scan":
        A.scan_in_background(); _audit("maintenance_scan", "library", {})
        return jsonify(ok=True, message="Library rescan started.")
    if action == "cache":
        A._search_cache.clear(); A._search_plan_cache.clear(); _reco.clear()
        _audit("maintenance_cache", "server", {})
        return jsonify(ok=True, message="Search and recommendation caches cleared.")
    if action == "vacuum":
        db.run("VACUUM"); _audit("maintenance_vacuum", "database", {})
        return jsonify(ok=True, message="Database vacuumed.")
    return jsonify(error="Unknown action."), 400


# ---------------------------------------------------------------------------
# Admin · Library manager — search, duplicate detection, delete, re-fetch
# ---------------------------------------------------------------------------
def _song_sig(title, name, artist) -> str:
    """A stable 'artist|title' signature, used to spot the same song twice."""
    t = _norm((title or "").strip() or Path(str(name or "")).stem)
    a = _norm((artist or "").strip())
    return f"{a}|{t}"


def _song_file(rel: str) -> Path | None:
    """Resolve a library path safely; None when it is outside the root or missing."""
    if not rel: return None
    try: p = A.resolve(rel)
    except Exception: return None
    try: return p if p.is_file() else None
    except OSError: return None


def _song_sigs() -> dict[str, int]:
    sigs: dict[str, int] = {}
    for r in db.q("SELECT title, name, artist FROM songs WHERE present=1"):
        sig = _song_sig(r["title"], r["name"], r["artist"])
        sigs[sig] = sigs.get(sig, 0) + 1
    return sigs


def _song_row(r, sigs: dict | None = None) -> dict:
    d = dict(r)
    p = _song_file(d.get("path") or "")
    d["exists"] = bool(p)
    try: d["size"] = p.stat().st_size if p else 0
    except OSError: d["size"] = 0
    d["sig"] = _song_sig(d.get("title"), d.get("name"), d.get("artist"))
    if sigs is not None: d["dupes"] = sigs.get(d["sig"], 0)
    return d


@bp.get("/api/admin/library")
def admin_library():
    """Search the library, filtered server-side (all / dupes / missing / no cover)."""
    g = _admin_guard()
    if g: return g
    q = (request.args.get("q") or "").strip().lower()[:80]
    flt = (request.args.get("filter") or "all").strip().lower()
    if flt not in ("all", "dupes", "missing", "nocover"): flt = "all"
    page, per_page = _page_args(25)
    sigs = _song_sigs()
    where, args = [], []
    if q:
        like = f"%{q}%"
        where.append("(lower(COALESCE(title,'')) LIKE ? OR lower(COALESCE(artist,'')) LIKE ?"
                     " OR lower(COALESCE(album,'')) LIKE ? OR lower(path) LIKE ?)")
        args += [like, like, like, like]
    if flt == "missing":
        where.append("present=0")
    elif flt == "nocover":
        where.append("present=1 AND COALESCE(has_cover,0)=0")
    w = (" WHERE " + " AND ".join(where)) if where else ""
    if flt == "dupes":
        rows = [r for r in db.q(f"SELECT * FROM songs{w} ORDER BY lower(COALESCE(title,'')), id", tuple(args))
                if sigs.get(_song_sig(r["title"], r["name"], r["artist"]), 0) > 1]
        total = len(rows)
        pages = max(1, (total + per_page - 1) // per_page)
        page = min(page, pages)
        rows = rows[(page - 1) * per_page: page * per_page]
    else:
        total = db.one(f"SELECT COUNT(*) c FROM songs{w}", tuple(args))["c"]
        pages = max(1, (total + per_page - 1) // per_page)
        page = min(page, pages)
        rows = db.q(f"SELECT * FROM songs{w} ORDER BY lower(COALESCE(title,'')), id LIMIT ? OFFSET ?",
                    tuple(args) + (per_page, (page - 1) * per_page))
    counts = dict(db.one(
        "SELECT COUNT(*) total, COALESCE(SUM(present=1),0) present, COALESCE(SUM(present=0),0) missing,"
        " COALESCE(SUM(present=1 AND COALESCE(has_cover,0)=0),0) nocover FROM songs"))
    counts["dupes"] = sum(c for c in sigs.values() if c > 1)
    return jsonify(tracks=[_song_row(r, sigs) for r in rows], total=total, page=page, per_page=per_page,
                   pages=pages, counts=counts, filters={"q": q, "filter": flt})


@bp.get("/api/admin/library/duplicates")
def admin_library_duplicates():
    """Every signature that appears more than once, biggest files first (the suggested keep)."""
    g = _admin_guard()
    if g: return g
    groups: dict[str, list[dict]] = {}
    for r in db.q("SELECT * FROM songs WHERE present=1"):
        row = _song_row(r)
        groups.setdefault(row["sig"], []).append(row)
    out = []
    for sig, tracks in groups.items():
        if len(tracks) < 2: continue
        tracks.sort(key=lambda t: (-(t.get("size") or 0), t["path"]))
        out.append({"key": sig, "title": tracks[0].get("title") or tracks[0].get("name"),
                    "artist": tracks[0].get("artist") or "", "count": len(tracks), "tracks": tracks})
    out.sort(key=lambda g: (-g["count"], (g["title"] or "").lower()))
    return jsonify(groups=out[:200], total=len(out),
                   redundant_bytes=sum((t.get("size") or 0) for g in out for t in g["tracks"][1:]))


@bp.post("/api/admin/library/delete")
def admin_library_delete():
    """Drop a track from the database and (optionally) from disk, cleaning up every reference."""
    g = _admin_guard()
    if g: return g
    d = request.get_json(silent=True) or {}
    rel = str(d.get("path") or "").replace("\\", "/").strip().lstrip("/")
    if not rel: return jsonify(error="Pick a track first."), 400
    delete_file = bool(d.get("delete_file"))
    row = db.one("SELECT * FROM songs WHERE path=?", (rel,))
    p = _song_file(rel)
    if not row and not p:
        return jsonify(error="That track is no longer in the library."), 404
    if delete_file and not p:
        return jsonify(error="The audio file is already missing — clear the database row instead."), 400
    removed = {"db": bool(row), "file": False}
    if row: db.run("DELETE FROM songs WHERE path=?", (rel,))
    removed["playlists"] = db.run("DELETE FROM playlist_tracks WHERE path=?", (rel,)).rowcount
    removed["likes"] = db.run("DELETE FROM likes WHERE path=?", (rel,)).rowcount
    db.run("UPDATE plays SET song_id=NULL WHERE path=?", (rel,))
    db.run("DELETE FROM lyrics WHERE path=?", (rel,))
    if delete_file and p:
        try: p.unlink()
        except OSError as e:
            return jsonify(error=f"The file could not be deleted: {e}"), 500
        removed["file"] = True
        for side in (".jpg", ".jpeg", ".png", ".webp", ".lrc"):
            s = p.parent / (p.stem + side)
            if s.is_file():
                try: s.unlink()
                except OSError: pass
    A._invalidate_library_cache()
    if removed["file"]: A.scan_in_background()
    _audit("library_delete", rel, {**removed, "title": (row["title"] if row else ""),
                                   "delete_file": delete_file})
    return jsonify(ok=True, **removed)


@bp.post("/api/admin/library/refetch")
def admin_library_refetch():
    """Re-read tags, look up cover art and/or fetch lyrics for one song, on demand."""
    g = _admin_guard()
    if g: return g
    d = request.get_json(silent=True) or {}
    rel = str(d.get("path") or "").replace("\\", "/").strip().lstrip("/")
    scope = str(d.get("scope") or "all").strip().lower()
    if scope not in ("metadata", "art", "lyrics", "all"): scope = "all"
    p = _song_file(rel)
    if not p: return jsonify(error="That file is not in the library right now."), 404
    out: dict = {"metadata": None, "art": None, "lyrics": None}
    meta = A.read_meta(p)
    if scope in ("metadata", "all"):
        db.run("INSERT INTO songs(path,name,title,artist,album,duration,has_cover,first_seen,last_seen,present)"
               " VALUES(?,?,?,?,?,?,?,?,?,1) ON CONFLICT(path) DO UPDATE SET name=excluded.name,"
               " title=excluded.title,artist=excluded.artist,album=excluded.album,duration=excluded.duration,"
               " has_cover=excluded.has_cover,last_seen=excluded.last_seen,present=1",
               (rel, p.name, meta["title"] or p.stem, meta["artist"] or "", meta["album"] or "",
                meta["duration"], int(bool(meta["has_cover"])), time.time(), time.time()))
        out["metadata"] = {"title": meta["title"] or p.stem, "artist": meta["artist"] or "",
                           "album": meta["album"] or "", "duration": meta["duration"]}
        A._invalidate_library_cache()
    if scope in ("art", "all"):
        out["art"] = bool(_fetch_art_one(p, force=True))
    if scope in ("lyrics", "all"):
        text, source = _lookup_lyrics(meta["artist"] or "", meta["title"] or p.stem,
                                      meta["album"] or "", meta["duration"])
        db.run("INSERT INTO lyrics(path,text,found,source,at) VALUES(?,?,?,?,?) ON CONFLICT(path)"
               " DO UPDATE SET text=excluded.text,found=excluded.found,source=excluded.source,at=excluded.at",
               (rel, text, 1 if text else 0, source, time.time()))
        out["lyrics"] = {"found": bool(text), "source": source}
    if out["metadata"] is not None or out["art"]:
        A.scan_in_background()
    _audit("library_refetch", rel, {"scope": scope, **{k: v for k, v in out.items() if v is not None}})
    return jsonify(ok=True, path=rel, **out)


# ---------------------------------------------------------------------------
# Admin · live activity and job health
# ---------------------------------------------------------------------------
@bp.get("/api/admin/health")
def admin_health():
    g = _admin_guard()
    if g: return g
    with _HEALTH_LOCK:
        workers = []
        for name in WORKER_NAMES:
            w = dict(_WORKERS.get(name) or {})
            w["name"] = name
            w["paused"] = name in _WORKER_PAUSED
            workers.append(w)
        events = [dict(e) for e in list(_HEALTH_EVENTS)[:120]]
        counts = dict(_HEALTH_COUNTS)
    try:
        with A._jobs_lock:
            jobs = [{"id": k, **v} for k, v in list(A._jobs.items())[-10:]]
        jobs_running = sum(1 for j in A._jobs.values() if j.get("status") == "running")
    except Exception:
        jobs, jobs_running = [], 0
    with _busy_lock:
        busy = len(_busy_users)
    library = dict(db.one(
        "SELECT COUNT(*) total, COALESCE(SUM(present=1),0) present, COALESCE(SUM(present=0),0) missing,"
        " COALESCE(SUM(present=1 AND COALESCE(has_cover,0)=0),0) nocover FROM songs"))
    settings = [{"key": k, "value": rt(k), "min": s["min"], "max": s["max"],
                 "label": s["label"], "unit": s["unit"]} for k, s in RUNTIME_SPECS.items()]
    return jsonify(workers=workers, events=events, counts=counts, settings=settings, jobs=jobs,
                   snapshot={"jobs_running": jobs_running, "downloads_busy": busy,
                             "scanning": bool(getattr(A, "IS_SCANNING", False)),
                             "library": library, "uptime": int(time.time() - _STARTED_AT),
                             "download_limit": rt("auto_rec_per_day")})


@bp.post("/api/admin/health/worker")
def admin_health_worker():
    """Pause or resume one background loop, live — no restart, no lost state."""
    g = _admin_guard()
    if g: return g
    d = request.get_json(silent=True) or {}
    name = str(d.get("name") or "").strip()
    if name not in WORKER_NAMES:
        return jsonify(error="Unknown background worker."), 400
    paused = bool(d.get("paused"))
    set_worker_paused(name, paused)
    _audit("worker_pause" if paused else "worker_resume", name, {})
    return jsonify(ok=True, name=name, paused=paused,
                   message=f"{name.replace('_', ' ').title()} {'paused' if paused else 'resumed'}.")


@bp.post("/api/admin/health/settings")
def admin_health_settings():
    """Change one runtime number; the running loops pick it up on their next pass."""
    g = _admin_guard()
    if g: return g
    d = request.get_json(silent=True) or {}
    key = str(d.get("key") or "").strip()
    try: old = rt(key)
    except KeyError:
        return jsonify(error="Unknown setting."), 400
    try: new = set_rt(key, d.get("value"))
    except ValueError as e:
        return jsonify(error=str(e)), 400
    _audit("setting_change", key, {"from": old, "to": new})
    return jsonify(ok=True, key=key, value=new, previous=old,
                   message=f"{RUNTIME_SPECS[key]['label']} set to {new}.")

# ---------------------------------------------------------------------------
# Playlist covers, privacy and public sharing
# ---------------------------------------------------------------------------
COVER_DIR: Path | None = None
COVER_EXTS = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp", "gif": "image/gif"}
COVER_MAX_BYTES = 8 * 1024 * 1024


def _ensure_share(pl) -> str:
    """Every shareable playlist needs a stable, unguessable link id."""
    if pl["share_id"]: return pl["share_id"]
    sid = uuid.uuid4().hex[:12]
    db.run("UPDATE playlists SET share_id=? WHERE id=?", (sid, pl["id"]))
    return sid


@bp.post("/api/playlists/<pid>/cover")
def pl_cover_upload(pid):
    pl = _own_playlist(pid)
    f = request.files.get("file")
    if not f or not f.filename: return jsonify(error="No image file uploaded."), 400
    ext = f.filename.rsplit(".", 1)[-1].lower() if "." in f.filename else ""
    if ext not in COVER_EXTS: return jsonify(error="Use a JPG, PNG, WEBP or GIF image."), 400
    data = f.read()
    if not data: return jsonify(error="That image is empty."), 400
    if len(data) > COVER_MAX_BYTES: return jsonify(error="Image is too large (8 MB max)."), 400
    for old in COVER_DIR.glob(f"{pid}.*"):
        try: old.unlink()
        except OSError: pass
    name = f"{pid}.{ext}"
    (COVER_DIR / name).write_bytes(data)
    db.run("UPDATE playlists SET cover=? WHERE id=?", (name, pid))
    db.log_event(pl["user_id"], "playlist_cover", {"id": pid})
    return jsonify(ok=True, cover=f"/api/playlists/{pid}/cover?v={name}")


@bp.delete("/api/playlists/<pid>/cover")
def pl_cover_delete(pid):
    pl = _own_playlist(pid)
    for old in COVER_DIR.glob(f"{pid}.*"):
        try: old.unlink()
        except OSError: pass
    db.run("UPDATE playlists SET cover=NULL WHERE id=?", (pid,))
    return jsonify(ok=True)


@bp.get("/api/playlists/<pid>/cover")
def pl_cover_get(pid):
    """Custom covers are public only when the playlist is public (shared links need them)."""
    r = db.one("SELECT id, user_id, cover, COALESCE(public,1) public FROM playlists WHERE id=?", (pid,))
    if not r or not r["cover"]: abort(404)
    if not r["public"] and current_uid() != r["user_id"]: abort(404)
    f = COVER_DIR / Path(r["cover"]).name
    if not f.is_file(): abort(404)
    resp = send_file(f, mimetype=COVER_EXTS.get(f.suffix.lower().lstrip("."), "image/jpeg"), conditional=True)
    resp.headers["Cache-Control"] = "public, max-age=300"
    return resp


@bp.post("/api/playlists/<pid>/share")
def pl_share(pid):
    pl = _own_playlist(pid)
    sid = _ensure_share(pl)
    db.run("UPDATE playlists SET public=1 WHERE id=?", (pid,))
    db.log_event(pl["user_id"], "playlist_shared", {"id": pid})
    return jsonify(ok=True, share_id=sid, url=f"/p/{sid}", public=True)


@bp.delete("/api/playlists/<pid>/share")
def pl_unshare(pid):
    _own_playlist(pid)
    db.run("UPDATE playlists SET share_id=NULL, public=0 WHERE id=?", (pid,))
    return jsonify(ok=True, public=False)


@bp.get("/api/share/<sid>")
def api_shared_playlist(sid):
    """Public read-only view used by /p/<id> links — no sign-in needed."""
    pl = db.one("SELECT * FROM playlists WHERE share_id=? AND COALESCE(public,1)=1", (sid,))
    if not pl: return jsonify(error="This playlist is private or is no longer shared."), 404
    owner = db.one("SELECT name, username, picture FROM users WHERE id=?", (pl["user_id"],))
    tracks = _playlist_tracks(pl["id"])
    return jsonify(
        playlist={"id": pl["id"], "name": pl["name"], "icon": pl["icon"] or "queue_music",
                  "public": True, "share_id": sid,
                  "cover": _cover_url(pl) or next((t["cover"] for t in tracks if t["cover"]), None)},
        owner=dict(owner) if owner else {"name": "A listener", "username": "", "picture": ""},
        tracks=tracks, count=len(tracks))


# ---------------------------------------------------------------------------
# Listeners: search people and browse their public playlists
# ---------------------------------------------------------------------------
def _people_card(r) -> dict:
    return {"username": r["username"], "name": r["name"] or r["username"],
            "picture": r["picture"] or "", "playlists": r["playlists"] or 0,
            "likes": r["likes"] or 0}


@bp.get("/api/people")
def api_people():
    """Find listeners by username or display name; only public, active accounts."""
    q = (request.args.get("q") or "").strip().lower()[:40]
    sql = ("SELECT u.id, u.username, u.name, u.picture,"
           " (SELECT COUNT(*) FROM playlists p WHERE p.user_id=u.id AND COALESCE(p.public,1)=1 AND p.share_id IS NOT NULL) playlists,"
           " (SELECT COUNT(*) FROM likes l WHERE l.user_id=u.id) likes"
           " FROM users u WHERE u.username IS NOT NULL AND u.username<>'' AND COALESCE(u.status,'active')='active'")
    args: tuple = ()
    if q:
        sql += " AND (lower(u.username) LIKE ? OR lower(u.name) LIKE ?)"
        args = (f"%{q}%", f"%{q}%")
    sql += " ORDER BY (lower(u.username) LIKE ?) DESC, u.username LIMIT 30"
    args += (f"{q}%",)
    rows = db.q(sql, args)
    return jsonify(people=[_people_card(r) for r in rows], me=current_uid())


def _public_playlists(uid: str) -> list[dict]:
    out = []
    for r in db.q("SELECT * FROM playlists WHERE user_id=? AND COALESCE(public,1)=1 ORDER BY created", (uid,)):
        sid = _ensure_share(r)
        out.append({"id": r["id"], "name": r["name"], "icon": r["icon"] or "queue_music",
                    "share_id": sid, "cover": _cover_url(r),
                    "count": db.one("SELECT COUNT(*) c FROM playlist_tracks WHERE playlist_id=?", (r["id"],))["c"]})
    return out


@bp.get("/api/people/<username>")
def api_person(username):
    r = db.one("SELECT id, username, name, picture FROM users WHERE lower(username)=lower(?)"
               " AND COALESCE(status,'active')='active'", (username.strip(),))
    if not r: return jsonify(error="No listener with that username."), 404
    likes = db.one("SELECT COUNT(*) c FROM likes WHERE user_id=?", (r["id"],))["c"]
    return jsonify(person={"username": r["username"], "name": r["name"] or r["username"],
                           "picture": r["picture"] or "", "likes": likes},
                   playlists=_public_playlists(r["id"]))


# ---------------------------------------------------------------------------
# Uploads: drag songs in from the desktop/phone
# ---------------------------------------------------------------------------
UPLOAD_MAX_BYTES = 512 * 1024 * 1024


def _clean_upload_name(raw: str) -> str:
    name = Path(str(raw or "")).name.replace("\\", "_")
    stem = Path(name).stem[:120]
    ext = Path(name).suffix.lower()
    stem = re.sub(r"[\x00-\x1f<>:\"/\\|?*]", "", stem).strip(" .") or "song"
    return stem + ext


def _unique_dest(name: str) -> Path:
    dest = A.MUSIC_ROOT / name
    n = 1
    while dest.exists():
        dest = A.MUSIC_ROOT / f"{Path(name).stem} ({n}){Path(name).suffix}"
        n += 1
    return dest


@bp.post("/api/upload")
def api_upload():
    """Accept any number of audio files (multipart form field `files`) and add them to the library.
    Optionally appends them to `playlist` in the same request. The browser reports upload progress."""
    files = request.files.getlist("files") or request.files.getlist("file")
    if not files: return jsonify(error="No audio files in that drop."), 400
    target_pl = (request.form.get("playlist") or "").strip()
    if target_pl:
        if not db.one("SELECT id FROM playlists WHERE id=? AND user_id=?", (target_pl, current_uid())):
            target_pl = ""
    saved, failed = [], []
    for f in files:
        if not f or not f.filename: continue
        name = _clean_upload_name(f.filename)
        ext = Path(name).suffix.lower()
        if ext not in A.AUDIO_EXT:
            failed.append({"name": f.filename, "error": "Not a supported audio file"})
            continue
        dest = _unique_dest(name)
        tmp = dest.with_name(dest.name + ".part")
        try:
            f.save(tmp)
            if not tmp.is_file() or tmp.stat().st_size < 1024:
                raise ValueError("File is empty or corrupted")
            tmp.replace(dest)
        except Exception as e:
            try: tmp.unlink()
            except OSError: pass
            failed.append({"name": f.filename, "error": str(e)})
            continue
        rel = A.rel_of(dest)
        t = A._track_dict(dest)
        saved.append({"path": rel, "title": t["title"], "artist": t["artist"], "duration": t["duration"],
                      "cover": t["cover"], "audio": t["audio"]})
    if saved and target_pl:
        pos = db.one("SELECT COALESCE(MAX(position),-1)+1 m FROM playlist_tracks WHERE playlist_id=?", (target_pl,))["m"]
        for s in saved:
            db.run("INSERT OR IGNORE INTO playlist_tracks(playlist_id,path,position,added) VALUES(?,?,?,?)",
                   (target_pl, s["path"], pos, time.time()))
            pos += 1
    if saved:
        try: A.scan_in_background().join(timeout=15)   # make the new songs visible in the same request
        except Exception: pass
        db.log_event(current_uid(), "upload", {"count": len(saved), "playlist": target_pl})
        threading.Thread(target=lambda: _fill_art_for([A.MUSIC_ROOT / s["path"] for s in saved]), daemon=True).start()
    return jsonify(ok=True, saved=saved, failed=failed, count=len(saved))


# ---------------------------------------------------------------------------
# Automatic cover art (iTunes Search) for songs that have none
# ---------------------------------------------------------------------------
_art_lock = threading.Lock()
_art_state = {"running": False, "checked": 0, "found": 0, "total": 0, "last": "", "at": 0.0}


def _norm(s: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", (s or "").lower()).split())


_NOISE_RE = re.compile(
    r"\b(official\s*(music\s*)?(video|audio)?|music\s*video|lyric(s)?\s*video|with\s*lyrics|lyrics?|full\s*song|"
    r"video\s*song|4k|8k|hd|hq|remaster(ed)?|audio|visuali[sz]er|explicit)\b", re.I)


def _clean_title(s: str) -> str:
    """Turn a YouTube-style filename into something a lyrics/art database can match."""
    s = re.split(r"[｜|]", s or "")[0]
    s = re.sub(r"[([{][^)\]}]*[)\]}]", " ", s)
    s = _NOISE_RE.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip(" -–—:.,")
    return s


def _artist_title(p: Path) -> tuple[str, str]:
    meta = A.read_meta(p)
    title = (meta.get("title") or "").strip()
    artist = (meta.get("artist") or "").strip()
    if not artist:
        parts = re.split(r"\s+[-–—]\s+", p.stem, maxsplit=1)
        if len(parts) == 2:
            artist = parts[0].strip()
            title = title or parts[1]
    if not title: title = p.stem
    return _clean_title(artist), _clean_title(title)


def _fetch_art_one(p: Path, force: bool = False) -> bool:
    """Look one song up on iTunes and store the artwork as a sidecar <song>.jpg.

    `force` re-fetches even when the track already has art (the admin "re-fetch" button).
    """
    try:
        if not force and A.read_meta(p).get("has_cover"): return False
        artist, title = _artist_title(p)
        if not title: return False
        term = f"{artist} {title}".strip()
        r = requests.get("https://itunes.apple.com/search",
                         params={"term": term, "media": "music", "entity": "song", "limit": 6},
                         headers={"User-Agent": A._UA}, timeout=15)
        if r.status_code != 200: return False
        want_a, want_t = _norm(artist), _norm(title)
        for item in (r.json().get("results") or []):
            got_a, got_t = _norm(item.get("artistName", "")), _norm(item.get("trackName", ""))
            if not got_t: continue
            if want_t and not (got_t in want_t or want_t in got_t): continue
            if want_a and not (got_a in want_a or want_a in got_a): continue
            art = (item.get("artworkUrl100") or "").replace("100x100bb", "600x600bb")
            if not art: continue
            img = requests.get(art, headers={"User-Agent": A._UA}, timeout=20)
            if img.status_code != 200 or len(img.content) < 2048: continue
            if not (img.content[:3] == b"\xff\xd8\xff" or img.content[:8] == b"\x89PNG\r\n\x1a\n"): continue
            p.parent.joinpath(p.stem + ".jpg").write_bytes(img.content)
            with A._lock: A._cover_cache.pop(str(p), None)
            return True
    except Exception:
        return False
    return False


def _fill_art_for(paths: list[Path], rescan: bool = True) -> int:
    found = 0
    with _art_lock:
        _art_state.update(running=True, checked=0, found=0, total=len(paths), at=time.time())
    try:
        for p in paths:
            try:
                if p.is_file() and p.suffix.lower() in A.AUDIO_EXT and _fetch_art_one(p): found += 1
            except Exception:
                pass
            with _art_lock:
                _art_state["checked"] += 1
                _art_state["found"] = found
                _art_state["last"] = p.name
    finally:
        with _art_lock: _art_state["running"] = False
    if found and rescan: A.scan_in_background()
    return found


def _missing_art(limit: int) -> list[Path]:
    out = []
    try:
        for p in sorted(A.MUSIC_ROOT.rglob("*")):
            if not p.is_file() or p.suffix.lower() not in A.AUDIO_EXT: continue
            if A.read_meta(p).get("has_cover"): continue
            out.append(p)
            if len(out) >= limit: break
    except OSError:
        pass
    return out


@bp.get("/api/art/status")
def api_art_status():
    with _art_lock: st = dict(_art_state)
    return jsonify(st, missing=len(_missing_art(1)) if not st["running"] else None)


@bp.post("/api/art/fetch")
def api_art_fetch():
    """Fetch artwork for one song ({path}) or for the next N songs that lack art."""
    d = request.get_json(silent=True) or {}
    path = str(d.get("path") or "").strip()
    if path:
        try:
            p = A.resolve(path)
        except Exception:
            return jsonify(error="That song is not in your library."), 404
        if not p.is_file(): return jsonify(error="That song is not in your library."), 404
        ok = _fetch_art_one(p)
        if ok: A.scan_in_background()
        return jsonify(ok=ok, found=ok, message="Cover art added" if ok else "No artwork found for this song")
    if _art_state.get("running"): return jsonify(ok=True, running=True, **{k: _art_state[k] for k in ("checked", "found", "total")})
    try: limit = max(1, min(80, int(d.get("limit") or 25)))
    except (TypeError, ValueError): limit = 25
    paths = _missing_art(limit)
    if not paths: return jsonify(ok=True, found=0, message="Every song already has cover art")
    threading.Thread(target=_fill_art_for, args=(paths,), daemon=True).start()
    return jsonify(ok=True, running=True, total=len(paths))


def _art_loop():
    """Keep missing artwork filled in, quietly, in the background."""
    time.sleep(25)
    while True:
        if worker_paused("artwork"):
            worker_beat("artwork", "paused")
        else:
            try:
                limit = max(0, rt("auto_art_per_run"))
                done = 0
                if limit and not _art_state.get("running"):
                    paths = _missing_art(limit)
                    if paths:
                        found = _fill_art_for(paths)
                        done = found
                        print(f"[art] filled cover art for {found}/{len(paths)} song(s).")
                worker_beat("artwork", f"{done} cover(s) found")
            except Exception as e:
                print(f"[art] loop error: {e}")
                worker_error("artwork", e)
        time.sleep(6 * 3600)


# ---------------------------------------------------------------------------
# Lyrics (lrclib.net, with .lrc sidecar support)
# ---------------------------------------------------------------------------
_LYRICS_TTL_MISS = 7 * 86400


def _lrc_sidecar(p: Path) -> str | None:
    try:
        f = p.with_suffix(".lrc")
        if f.is_file():
            return f.read_text("utf-8", errors="replace").strip() or None
    except OSError:
        pass
    return None


def _lookup_lyrics(artist: str, title: str, album: str, duration) -> tuple[str, str]:
    hdrs = {"User-Agent": "Musify/2.0 (local music player)"}
    params = {"artist_name": artist or "", "track_name": title or "", "album_name": album or ""}
    if isinstance(duration, (int, float)) and duration > 0: params["duration"] = int(duration)
    try:
        r = requests.get("https://lrclib.net/api/get", params=params, headers=hdrs, timeout=15)
        if r.status_code == 200:
            d = r.json()
            text = d.get("syncedLyrics") or d.get("plainLyrics") or ""
            if text.strip(): return text.strip(), "lrclib"
    except Exception:
        pass
    try:  # fall back to a fuzzy search when the exact match misses
        r = requests.get("https://lrclib.net/api/search",
                         params={"q": f"{artist} {title}".strip() or title or "", "track_name": title or ""},
                         headers=hdrs, timeout=15)
        if r.status_code == 200:
            want_a, want_t = _norm(artist), _norm(title)
            for d in (r.json() or []):
                text = d.get("syncedLyrics") or d.get("plainLyrics") or ""
                if not text.strip(): continue
                if want_t and want_t not in _norm(d.get("trackName", "")) and _norm(d.get("trackName", "")) not in want_t: continue
                if want_a and want_a not in _norm(d.get("artistName", "")) and _norm(d.get("artistName", "")) not in want_a: continue
                return text.strip(), "lrclib"
    except Exception:
        pass
    return "", ""


@bp.get("/api/lyrics")
def api_lyrics():
    try:
        p = A.resolve(request.args.get("path", ""))
    except Exception:
        return jsonify(error="That song is not in your library."), 404
    if not p.is_file() or p.suffix.lower() not in A.AUDIO_EXT:
        return jsonify(error="That song is not in your library."), 404
    rel = A.rel_of(p)
    row = db.one("SELECT * FROM lyrics WHERE path=?", (rel,))
    if row and (row["found"] or time.time() - (row["at"] or 0) < _LYRICS_TTL_MISS):
        return jsonify(found=bool(row["found"]), lyrics=row["text"] or "", source=row["source"] or "")
    side = _lrc_sidecar(p)
    if side:
        db.run("INSERT INTO lyrics(path,text,found,source,at) VALUES(?,?,1,'file',?) ON CONFLICT(path)"
               " DO UPDATE SET text=excluded.text,found=1,source='file',at=excluded.at", (rel, side, time.time()))
        return jsonify(found=True, lyrics=side, source="file")
    meta = A.read_meta(p)
    artist, title = _artist_title(p)
    text, source = _lookup_lyrics(artist, title, meta.get("album") or "", meta.get("duration"))
    db.run("INSERT INTO lyrics(path,text,found,source,at) VALUES(?,?,?,?,?) ON CONFLICT(path)"
           " DO UPDATE SET text=excluded.text,found=excluded.found,source=excluded.source,at=excluded.at",
           (rel, text, 1 if text else 0, source, time.time()))
    return jsonify(found=bool(text), lyrics=text, source=source,
                   message="" if text else "No lyrics found for this song")


# ---------------------------------------------------------------------------
# Sync: one account, every device
# ---------------------------------------------------------------------------
def _library_paths() -> set[str]:
    out = set()
    try:
        for p in A.MUSIC_ROOT.rglob("*"):
            if p.is_file() and p.suffix.lower() in A.AUDIO_EXT:
                out.add(A.rel_of(p)); out.add(p.name.lower())
    except OSError:
        pass
    return out


def _resolve_any(raw: str, known: set[str]) -> str | None:
    raw = str(raw or "").strip().replace("\\", "/").lstrip("/")
    if not raw: return None
    if raw in known: return raw
    name = Path(raw).name
    if name.lower() in known:
        f = _find_track(raw)
        return A.rel_of(f) if f else None
    return None


@bp.get("/api/sync/export")
def sync_export():
    u = current_user()
    uid = u["id"]
    playlists = []
    for r in db.q("SELECT * FROM playlists WHERE user_id=? ORDER BY created", (uid,)):
        playlists.append({"name": r["name"], "icon": r["icon"] or "queue_music",
                          "public": bool(r["public"] if r["public"] is not None else 1),
                          "share_id": r["share_id"], "cover": bool(r["cover"]),
                          "tracks": [x["path"] for x in db.q("SELECT path FROM playlist_tracks"
                                                             " WHERE playlist_id=? ORDER BY position", (r["id"],))]})
    bundle = {
        "version": 1, "app": "musify", "exported_at": time.time(),
        "user": {"name": u["name"], "username": u["username"], "prefs": u["prefs"], "settings": u["settings"]},
        "playlists": playlists,
        "likes": [x["path"] for x in db.q("SELECT path FROM likes WHERE user_id=? ORDER BY at", (uid,))],
        "recent": [dict(x) for x in db.q("SELECT path,title,artist,listened_at FROM plays WHERE user_id=?"
                                        " ORDER BY listened_at DESC LIMIT 200", (uid,))],
    }
    db.log_event(uid, "sync_export", {"playlists": len(playlists)})
    return jsonify(bundle=bundle)


@bp.post("/api/sync/import")
def sync_import():
    """Restore playlists/likes from an exported bundle — used when the app is installed
    on a new phone or another computer. Songs already on this device are matched by path or filename."""
    u = current_user()
    uid = u["id"]
    data = request.get_json(silent=True) or {}
    bundle = data.get("bundle") if isinstance(data.get("bundle"), dict) else data
    if not isinstance(bundle, dict) or not isinstance(bundle.get("playlists"), list):
        return jsonify(error="That file is not a Musify backup."), 400
    known = _library_paths()
    made, added, likes = 0, 0, 0
    for pl in bundle.get("playlists") or []:
        if not isinstance(pl, dict): continue
        name = str(pl.get("name") or "").strip()[:60]
        if not name: continue
        row = db.one("SELECT id FROM playlists WHERE user_id=? AND lower(name)=lower(?)", (uid, name))
        if row: pid = row["id"]
        else:
            pid = add_to_playlist(uid, name, [], "imported"); made += 1
        icon = str(pl.get("icon") or "queue_music")
        if re.match(r"^[a-z_]{2,32}$", icon): db.run("UPDATE playlists SET icon=? WHERE id=?", (icon, pid))
        pos = db.one("SELECT COALESCE(MAX(position),-1)+1 m FROM playlist_tracks WHERE playlist_id=?", (pid,))["m"]
        for raw in pl.get("tracks") or []:
            rel = _resolve_any(raw, known)
            if not rel: continue
            cur = db.run("INSERT OR IGNORE INTO playlist_tracks(playlist_id,path,position,added) VALUES(?,?,?,?)",
                         (pid, rel, pos, time.time()))
            if cur.rowcount: added += 1; pos += 1
    for raw in bundle.get("likes") or []:
        rel = _resolve_any(raw, known)
        if not rel: continue
        cur = db.run("INSERT OR IGNORE INTO likes(user_id,path,at) VALUES(?,?,?)", (uid, rel, time.time()))
        if cur.rowcount: likes += 1
    settings = bundle.get("user", {}).get("settings") if isinstance(bundle.get("user"), dict) else None
    if isinstance(settings, dict) and settings:
        merged = dict(u["settings"]); merged.update(settings); _set(uid, settings=merged)
    db.log_event(uid, "sync_import", {"playlists": made, "tracks": added, "likes": likes})
    return jsonify(ok=True, playlists=made, tracks=added, likes=likes,
                   message=f"Synced {made} new playlist(s), {added} song(s) and {likes} like(s).")


@bp.get("/api/sync/status")
def sync_status():
    """What this account already has, plus how many songs this device can play."""
    uid = current_uid()
    try:
        songs = sum(1 for p in A.MUSIC_ROOT.rglob("*") if p.is_file() and p.suffix.lower() in A.AUDIO_EXT)
    except OSError:
        songs = 0
    return jsonify(playlists=db.one("SELECT COUNT(*) c FROM playlists WHERE user_id=?", (uid,))["c"],
                   likes=db.one("SELECT COUNT(*) c FROM likes WHERE user_id=?", (uid,))["c"],
                   songs=songs, server_time=time.time())


# ---------------------------------------------------------------------------
def _secret() -> str:
    env = os.environ.get("SECRET_KEY")
    if env: return env
    f = A.DATA_ROOT / ".evolution_secret"
    try: return f.read_text("utf-8").strip()
    except OSError:
        s = secrets.token_hex(32)
        try: f.write_text(s, "utf-8")
        except OSError: pass
        return s

def init(app_module):
    global A, AVATAR_DIR, COVER_DIR
    A = app_module
    db.init(os.environ.get("EVO_DB") or (A.DATA_ROOT / ".evolution.db"))
    db.migrate_legacy(A.DATA_ROOT)
    # Runtime settings an admin changed in the Health tab, restored across restarts.
    try:
        stored = db.kv_get("runtime_settings", {}) or {}
        for k, v in stored.items():
            if k in RUNTIME_SPECS:
                try: _RUNTIME[k] = int(v)
                except (TypeError, ValueError): pass
    except Exception as e:
        print(f"[health] could not restore runtime settings: {e}")
    AVATAR_DIR = A.DATA_ROOT / ".evolution_avatars"
    AVATAR_DIR.mkdir(exist_ok=True)
    COVER_DIR = A.DATA_ROOT / ".evolution_covers"
    COVER_DIR.mkdir(exist_ok=True)
    app = A.app
    app.secret_key = _secret()
    app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                      SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "").lower() in {"1", "true", "yes"},
                      PERMANENT_SESSION_LIFETIME=timedelta(days=30),
                      MAX_CONTENT_LENGTH=UPLOAD_MAX_BYTES)
    app.register_blueprint(bp)
    # The old auto-generated "Trending Now" playlist is gone — only listeners make playlists.
    try: db.run("DELETE FROM playlists WHERE source='trending'")
    except Exception: pass
    threading.Thread(target=_auto_loop, daemon=True).start()
    threading.Thread(target=_trending_loop, daemon=True).start()
    threading.Thread(target=_purge_loop, daemon=True).start()
    threading.Thread(target=_art_loop, daemon=True).start()
    try:
        import discord_rpc
        discord_rpc.start(get_now_playing)
    except Exception as e:
        print(f"Discord RPC: not started ({e}).")
    if not RESEND_API_KEY:
        print("Email      : RESEND_API_KEY not set — deactivate/delete still work, but no emails are sent.")