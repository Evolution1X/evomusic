"""
db.py — local SQLite database for Evolution-Music (users, playlists, songs, listening history).

File: <MUSIC_ROOT>/.evolution.db   (override with EVO_DB). Uses WAL mode, one connection per thread.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

PATH: Path | None = None
_local = threading.local()

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id TEXT PRIMARY KEY, provider TEXT NOT NULL, sub TEXT NOT NULL, email TEXT, name TEXT, picture TEXT,
  username TEXT, password_hash TEXT, status TEXT DEFAULT 'active', deleted_at REAL,
  created REAL, last_login REAL, onboarded INTEGER DEFAULT 0,
  prefs TEXT DEFAULT '{}', settings TEXT DEFAULT '{}', rec_day TEXT DEFAULT '', rec_count INTEGER DEFAULT 0);
CREATE UNIQUE INDEX IF NOT EXISTS ux_users_provider ON users(provider, sub);
CREATE INDEX IF NOT EXISTS ix_users_email ON users(email);

CREATE TABLE IF NOT EXISTS playlists(
  id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  name TEXT NOT NULL, source TEXT DEFAULT 'manual', icon TEXT DEFAULT 'queue_music', created REAL,
  public INTEGER DEFAULT 1, share_id TEXT, cover TEXT);
CREATE INDEX IF NOT EXISTS ix_playlists_user ON playlists(user_id);

-- Lyrics fetched from the internet (lrclib) or read from a .lrc sidecar, cached per song.
CREATE TABLE IF NOT EXISTS lyrics(
  path TEXT PRIMARY KEY, text TEXT, found INTEGER DEFAULT 0, source TEXT, at REAL);

CREATE TABLE IF NOT EXISTS playlist_tracks(
  playlist_id TEXT NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
  path TEXT NOT NULL, position INTEGER DEFAULT 0, added REAL,
  PRIMARY KEY(playlist_id, path));

CREATE TABLE IF NOT EXISTS songs(
  id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT UNIQUE NOT NULL, name TEXT, title TEXT, artist TEXT, album TEXT,
  folder TEXT, duration REAL, has_cover INTEGER DEFAULT 0, first_seen REAL, last_seen REAL, present INTEGER DEFAULT 1);
CREATE INDEX IF NOT EXISTS ix_songs_name ON songs(name);
CREATE INDEX IF NOT EXISTS ix_songs_title ON songs(lower(title));
CREATE INDEX IF NOT EXISTS ix_songs_artist ON songs(lower(artist));
CREATE INDEX IF NOT EXISTS ix_songs_present ON songs(present);

CREATE TABLE IF NOT EXISTS plays(
  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  song_id INTEGER REFERENCES songs(id) ON DELETE SET NULL, path TEXT, title TEXT, artist TEXT,
  listened_at REAL NOT NULL, seconds REAL DEFAULT 0, duration REAL, completed INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS ix_plays_user_time ON plays(user_id, listened_at);
CREATE INDEX IF NOT EXISTS ix_plays_song ON plays(song_id);
CREATE INDEX IF NOT EXISTS ix_plays_user_path ON plays(user_id, path);
CREATE INDEX IF NOT EXISTS ix_plays_user_time_id ON plays(user_id, listened_at DESC, id DESC);

CREATE TABLE IF NOT EXISTS likes(
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  path TEXT NOT NULL, at REAL,
  PRIMARY KEY(user_id, path));
CREATE INDEX IF NOT EXISTS ix_likes_user ON likes(user_id, at);

CREATE TABLE IF NOT EXISTS rec_seen(
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, sig TEXT NOT NULL, at REAL,
  PRIMARY KEY(user_id, sig));

-- Every other trackable event (search, like, skip, share, session, theme change, ...).
-- Kept generic/freeform so new stats never need a schema change.
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  kind TEXT NOT NULL, data TEXT DEFAULT '{}', at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS ix_events_user ON events(user_id, kind, at);
CREATE INDEX IF NOT EXISTS ix_events_kind_time ON events(kind, at);
CREATE INDEX IF NOT EXISTS ix_events_user_kind_at ON events(user_id, kind, at DESC);
CREATE INDEX IF NOT EXISTS ix_lyrics_text ON lyrics(text);

-- One-time emailed links (deactivate/reactivate/delete/restore confirmations).
CREATE TABLE IF NOT EXISTS account_tokens(
  token TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  action TEXT NOT NULL, created REAL, expires REAL, used INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS ix_tokens_user ON account_tokens(user_id);

CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT);

-- Every write made from the admin console (bans, deletes, bulk actions, maintenance, exports).
-- The Audit Log tab reads this table; nothing else writes to it.
CREATE TABLE IF NOT EXISTS admin_audit_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, actor TEXT DEFAULT 'console',
  action TEXT NOT NULL, target TEXT, detail TEXT DEFAULT '{}', ip TEXT, ok INTEGER DEFAULT 1);
CREATE INDEX IF NOT EXISTS ix_audit_at ON admin_audit_log(at DESC);
CREATE INDEX IF NOT EXISTS ix_audit_action ON admin_audit_log(action, at DESC);
CREATE INDEX IF NOT EXISTS ix_audit_target ON admin_audit_log(target, at DESC);
"""


def conn() -> sqlite3.Connection:
    c = getattr(_local, "c", None)
    if c is None:
        c = sqlite3.connect(PATH, timeout=30)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA synchronous=NORMAL")
        c.execute("PRAGMA foreign_keys=ON")
        _local.c = c
    return c

def q(sql: str, args=()) -> list[sqlite3.Row]:
    return conn().execute(sql, args).fetchall()

def one(sql: str, args=()):
    return conn().execute(sql, args).fetchone()

def run(sql: str, args=()) -> sqlite3.Cursor:
    c = conn()
    cur = c.execute(sql, args)
    c.commit()
    return cur

def many(sql: str, rows) -> None:
    c = conn()
    c.executemany(sql, rows)
    c.commit()

def kv_get(key: str, default=None):
    r = one("SELECT value FROM kv WHERE key=?", (key,))
    if not r: return default
    try: return json.loads(r["value"])
    except Exception: return default

def kv_set(key: str, value) -> None:
    run("INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, json.dumps(value)))

def log_event(user_id: str, kind: str, data: dict | None = None) -> None:
    """Generic stats hook — every click worth counting goes through here."""
    if not user_id or not kind: return
    try:
        run("INSERT INTO events(user_id,kind,data,at) VALUES(?,?,?,?)",
            (user_id, kind[:40], json.dumps(data or {})[:2000], time.time()))
    except Exception as e:
        print(f"DB: could not log event {kind!r}: {e}")


def audit(action: str, target: str = "", detail: dict | None = None,
          actor: str = "console", ip: str = "", ok: bool = True) -> None:
    """Record one admin write in admin_audit_log.

    Never raises: a failed audit insert must not undo the action the administrator asked for,
    so the error is printed and the caller carries on.
    """
    try:
        run("INSERT INTO admin_audit_log(at,actor,action,target,detail,ip,ok) VALUES(?,?,?,?,?,?,?)",
            (time.time(), str(actor or "console")[:40], str(action or "?")[:60],
             str(target or "")[:200], json.dumps(detail or {}, default=str)[:4000],
             str(ip or "")[:64], 1 if ok else 0))
    except Exception as e:
        print(f"DB: could not write audit entry {action!r}: {e}")


def _ensure_columns(table: str, specs: list[tuple[str, str]]) -> None:
    """Add any missing columns to `table` (for DBs created before this column existed)."""
    c = conn()
    existing = {r["name"] for r in c.execute(f"PRAGMA table_info({table})").fetchall()}
    for name, decl in specs:
        if name not in existing:
            try:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
                print(f"DB: migrated — added {table}.{name}")
            except sqlite3.OperationalError as e:
                print(f"DB: could not add {table}.{name}: {e}")
    c.commit()


def init(path: Path) -> None:
    global PATH
    PATH = Path(path)
    conn().executescript(SCHEMA)
    conn().commit()
    # Upgrade path for databases created before these columns/tables existed.
    _ensure_columns("users", [
        ("username", "TEXT"), ("password_hash", "TEXT"),
        ("status", "TEXT DEFAULT 'active'"), ("deleted_at", "REAL"),
    ])
    _ensure_columns("playlists", [
        ("icon", "TEXT DEFAULT 'queue_music'"), ("public", "INTEGER DEFAULT 1"),
        ("share_id", "TEXT"), ("cover", "TEXT"),
    ])
    conn().execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_playlists_share ON playlists(share_id) WHERE share_id IS NOT NULL")
    conn().execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_users_username ON users(username) WHERE username IS NOT NULL")
    conn().commit()


def migrate_legacy(root: Path) -> None:
    """One-time import of the old JSON files (.evolution_users.json / .evolution_stats.json)."""
    users_file = root / ".evolution_users.json"
    stats_file = root / ".evolution_stats.json"

    if users_file.exists() and not one("SELECT 1 FROM users LIMIT 1"):
        try: old = json.loads(users_file.read_text("utf-8"))
        except Exception: old = {}
        c = conn()
        for u in (old.get("users") or {}).values():
            c.execute("INSERT OR IGNORE INTO users(id,provider,sub,email,name,picture,created,onboarded,prefs,settings,rec_day,rec_count)"
                      " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                      (u["id"], u.get("provider", "local"), u.get("sub", u["id"]), u.get("email", ""), u.get("name", ""),
                       u.get("picture", ""), u.get("created", time.time()), int(bool(u.get("onboarded"))),
                       json.dumps(u.get("prefs") or {}), json.dumps(u.get("settings") or {}),
                       u.get("rec_day", ""), int(u.get("rec_count", 0))))
            for pl in (u.get("playlists") or {}).values():
                c.execute("INSERT OR IGNORE INTO playlists(id,user_id,name,source,created) VALUES(?,?,?,?,?)",
                          (pl["id"], u["id"], pl["name"], pl.get("source", "manual"), pl.get("created", time.time())))
                for i, p in enumerate(pl.get("tracks") or []):
                    c.execute("INSERT OR IGNORE INTO playlist_tracks(playlist_id,path,position,added) VALUES(?,?,?,?)",
                              (pl["id"], p, i, time.time()))
            for sig in u.get("rec_seen") or []:
                c.execute("INSERT OR IGNORE INTO rec_seen(user_id,sig,at) VALUES(?,?,?)", (u["id"], sig, time.time()))
            st = u.get("stats") or {}
            for key, n in (st.get("plays") or {}).items():     # keep old play counts (listen time unknown -> 0)
                artist, _, title = key.partition(" - ") if " - " in key else ("", "", key)
                for _ in range(int(n)):
                    c.execute("INSERT INTO plays(user_id,path,title,artist,listened_at,seconds) VALUES(?,?,?,?,?,0)",
                              (u["id"], "", title, artist, u.get("created", time.time())))
        lib = old.get("library")
        if lib: c.execute("INSERT OR REPLACE INTO kv(key,value) VALUES('library',?)", (json.dumps(lib),))
        c.commit()
        users_file.rename(users_file.with_name(users_file.name + ".migrated"))
        print("DB: imported users/playlists from the old JSON file.")

    if stats_file.exists():      # very old global stats -> attach to the earliest account
        first = one("SELECT id FROM users ORDER BY created LIMIT 1")
        if first:
            try: old = json.loads(stats_file.read_text("utf-8"))
            except Exception: old = {}
            for key, n in (old.get("plays") or {}).items():
                artist, _, title = key.partition(" - ") if " - " in key else ("", "", key)
                for _ in range(int(n)):
                    run("INSERT INTO plays(user_id,path,title,artist,listened_at,seconds) VALUES(?,?,?,?,?,0)",
                        (first["id"], "", title, artist, time.time()))
            stats_file.rename(stats_file.with_name(stats_file.name + ".migrated"))
            print("DB: imported old listening stats.")
