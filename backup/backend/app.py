#!/usr/bin/env python3
"""
app.py — Flask backend for Musify.
Free-tier-only AI layer with cooldowns, batching, caching and a no-AI fallback.
Local accounts, playlists, rate limiting and auto-recommendations live in features.py.

Secrets are read from environment variables ONLY (see .env.example).
"""

from __future__ import annotations

import base64
import datetime as dt
import difflib
import io
import json
import math
import os
import re
import shutil
import sys
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import quote

import requests
from flask import Flask, abort, jsonify, request, send_file
from werkzeug.middleware.proxy_fix import ProxyFix

if __package__:
    from . import db
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from backend import db

ROOT_DIR = Path(__file__).resolve().parent.parent


def _load_env_file() -> None:
    """Load KEY=VALUE pairs from the project's .env (no python-dotenv needed).
    Real environment variables always win."""
    path = ROOT_DIR / ".env"
    if not path.is_file(): return
    try: lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError: return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line: continue
        key, _, val = line.partition("=")
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key: os.environ.setdefault(key, val)

_load_env_file()

try:
    from mutagen import File as MutagenFile
except Exception:
    MutagenFile = None

SPOTDL_OK = False
try:
    from spotdl import Spotdl
    SPOTDL_OK = True
except Exception:
    Spotdl = None

YTDLP_OK = False
try:
    import yt_dlp
    YTDLP_OK = True
except Exception:
    yt_dlp = None


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
def _env_path(name: str, default: Path) -> Path:
    raw = os.environ.get(name)
    return Path(raw).expanduser().resolve() if raw else default

def _env_list(name: str, default: str = "") -> list[str]:
    raw = os.environ.get(name, "").strip() or default
    items = [k.strip() for k in raw.split(",") if k.strip()]
    return list(dict.fromkeys(items))

def _resolve_ffmpeg() -> str | None:
    configured = os.environ.get("FFMPEG_BINARY") or os.environ.get("FFMPEG_PATH")
    candidates = [configured, shutil.which("ffmpeg"), "/usr/bin/ffmpeg", "/usr/local/bin/ffmpeg"]
    for candidate in candidates:
        if not candidate:
            continue
        path = Path(candidate).expanduser()
        has_directory = os.sep in candidate or (os.altsep and os.altsep in candidate)
        resolved = str(path) if path.is_absolute() or has_directory else shutil.which(candidate)
        if not resolved:
            continue
        executable = Path(resolved).resolve()
        if not executable.is_file() or not os.access(executable, os.X_OK):
            continue
        bin_dir = str(executable.parent)
        path_dirs = os.environ.get("PATH", "").split(os.pathsep)
        if bin_dir not in path_dirs:
            os.environ["PATH"] = os.pathsep.join([bin_dir, *filter(None, path_dirs)])
        return str(executable)
    if configured:
        print(f"! Configured FFmpeg executable is not executable: {configured}")
    return None

DATA_ROOT = ROOT_DIR
DB_DIR = _env_path("DB_DIR", ROOT_DIR / "db")
MUSIC_ROOT = _env_path("MUSIC_ROOT", ROOT_DIR / "music")
HOST = os.environ.get("HOST", "0.0.0.0")
PORT = int(os.environ.get("PORT", "8080"))
FRONTEND = os.environ.get("PLAYER_HTML", "dist/index.html")
DEBUG = os.environ.get("DEBUG", "").lower() in {"1", "true", "yes"}
FFMPEG_EXE = _resolve_ffmpeg()
STARTED_AT = time.monotonic()
STARTED_AT_EPOCH = time.time()

def get_ffmpeg_executable() -> str | None:
    global FFMPEG_EXE
    if not FFMPEG_EXE:
        FFMPEG_EXE = _resolve_ffmpeg()
    return FFMPEG_EXE

# --- secrets: environment only, never hardcode ---
SPOTIFY_CLIENT_ID = os.environ.get("SPOTIFY_CLIENT_ID", "")
SPOTIFY_CLIENT_SECRET = os.environ.get("SPOTIFY_CLIENT_SECRET", "")
GROQ_API_KEYS = _env_list("GROQ_API_KEYS")
GOOGLE_API_KEYS = _env_list("GOOGLE_API_KEYS")
OPENROUTER_API_KEYS = _env_list("OPENROUTER_API_KEYS")
ALL_KEYS = GROQ_API_KEYS + GOOGLE_API_KEYS + OPENROUTER_API_KEYS

GROQ_MODELS = _env_list("GROQ_MODELS", "llama-3.1-8b-instant")
GOOGLE_MODELS = _env_list("GOOGLE_MODELS", "gemini-2.5-flash-lite,gemini-2.5-flash")
OPENROUTER_MODELS = _env_list(
    "OPENROUTER_MODELS",
    "openrouter/free,meta-llama/llama-3.3-70b-instruct:free,google/gemma-3-27b-it:free",
)

AI_SORT_INTERVAL = int(os.environ.get("AI_SORT_INTERVAL", "1800"))
AI_BATCH_SIZE = int(os.environ.get("AI_BATCH_SIZE", "25"))
AI_RETRY_AFTER = int(os.environ.get("AI_RETRY_AFTER", "21600"))

AUDIO_EXT = {
    ".mp3", ".m4a", ".m4b", ".aac", ".wav", ".ogg", ".oga", ".opus",
    ".flac", ".weba", ".webm", ".aif", ".aiff", ".wma", ".alac",
}
COVER_NAMES = [
    "cover.jpg", "cover.jpeg", "cover.png", "cover.webp",
    "folder.jpg", "folder.jpeg", "folder.png",
    "album.jpg", "album.jpeg", "albumart.jpg", "albumartsmall.jpg",
    "front.jpg", "artwork.jpg", "thumb.jpg", "poster.jpg",
]
MIME_BY_EXT = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
    ".webp": "image/webp", ".gif": "image/gif", ".bmp": "image/bmp",
}
BLACKLISTED_DIRS = {
    "myenv", "venv", "env", ".venv", "__pycache__",
    ".git", ".github", "node_modules", "site-packages",
}
SORT_CACHE_FILE = MUSIC_ROOT / ".evolution_sort_cache.json"
MUSIC_ROOT.mkdir(parents=True, exist_ok=True)

def migrate_into_music_root():
    """Move any audio sitting next to the app (or in old genre folders) into MUSIC_ROOT.
    Every song must live under the music directory, not the project folder."""
    root = Path.cwd()
    moved = 0
    try:
        for f in list(root.iterdir()):
            if f.is_file() and f.suffix.lower() in AUDIO_EXT:
                dest = MUSIC_ROOT / f.name
                if not dest.exists():
                    try: shutil.move(str(f), str(dest)); moved += 1
                    except Exception: pass
    except OSError: pass
    try:
        for d in list(root.iterdir()):
            if not d.is_dir() or d.resolve() == MUSIC_ROOT.resolve(): continue
            if d.name.startswith(".") or d.name.lower() in BLACKLISTED_DIRS: continue
            try: entries = list(d.iterdir())
            except OSError: continue
            for f in entries:
                if f.is_file() and f.suffix.lower() in AUDIO_EXT:
                    dest = MUSIC_ROOT / f.name
                    if not dest.exists():
                        try: shutil.move(str(f), str(dest)); moved += 1
                        except Exception: pass
            try:
                if not any(d.iterdir()): d.rmdir()
            except OSError: pass
    except OSError: pass
    try:
        for part in root.glob("*.part"):
            try: part.unlink()
            except OSError: pass
    except OSError: pass
    if moved: print(f"Library    : moved {moved} song(s) into {MUSIC_ROOT}")

app = Flask(__name__, static_folder=None)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

# ---------------------------------------------------------------------------
# Global state
# ---------------------------------------------------------------------------
LIBRARY_INDEX: dict = {}
LIBRARY_LOCK = threading.Lock()
IS_SCANNING = False
IS_SORTING = False
_sort_wake = threading.Event()          # set to run the auto-sorter right now

_lock = threading.Lock()
_cover_cache: dict[str, tuple] = {}
_MAX_COVER_BYTES = 12 * 1024 * 1024

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def resolve(rel: str) -> Path:
    rel = (rel or "").replace("\\", "/").strip().lstrip("/")
    if rel.startswith("~"): abort(404)
    path = (MUSIC_ROOT / rel).resolve() if rel else MUSIC_ROOT
    if path != MUSIC_ROOT:
        try: path.relative_to(MUSIC_ROOT)
        except ValueError: abort(404)
    return path

def rel_of(path: Path) -> str:
    if path == MUSIC_ROOT: return ""
    try: return path.relative_to(MUSIC_ROOT).as_posix()
    except ValueError: return ""

_NUM = re.compile(r"(\d+)")
def natural(name: str):
    return [int(part) if part.isdigit() else part.lower() for part in _NUM.split(name)]

def _first_str(value) -> str | None:
    if isinstance(value, str): return value.strip() or None
    if isinstance(value, (list, tuple)):
        for item in value:
            found = _first_str(item)
            if found: return found
    return None

def _tag(tags, *keys) -> str | None:
    for key in keys:
        try: value = tags.get(key)
        except Exception: value = None
        if value is None: continue
        if hasattr(value, "text"): value = getattr(value, "text", None) or []
        found = _first_str(value)
        if found: return found
    return None

def _embedded_cover(handle, tags):
    if tags is not None:
        try: covr = tags.get("covr")
        except Exception: covr = None
        if covr:
            try:
                first = covr[0]
                mime = "image/png" if getattr(first, "imageformat", None) == 14 else "image/jpeg"
                return bytes(first), mime
            except Exception: pass
        try: apics = tags.getall("APIC")
        except Exception: apics = None
        if apics:
            try:
                pic = apics[0]
                return pic.data, (pic.mime or "image/jpeg")
            except Exception: pass
        try: blocks = tags.get("metadata_block_picture") or []
        except Exception: blocks = []
        if blocks:
            try:
                from mutagen.flac import Picture
                pic = Picture(base64.b64decode(blocks[0]))
                return pic.data, (pic.mime or "image/jpeg")
            except Exception: pass
    pictures = getattr(handle, "pictures", None)
    if pictures:
        try:
            pic = pictures[0]
            return pic.data, (pic.mime or "image/jpeg")
        except Exception: pass
    return None

def _sidecar_cover(folder: Path) -> Path | None:
    try: files = {p.name.lower(): p for p in folder.iterdir() if p.is_file()}
    except OSError: return None
    for name in COVER_NAMES:
        if name in files: return files[name]
    return None

def _sidecar_for(path: Path) -> Path | None:
    for ext in (".jpg", ".jpeg", ".png", ".webp"):
        candidate = path.parent / (path.stem + ext)
        if candidate.is_file(): return candidate
    return _sidecar_cover(path.parent)

def _store_cover(path: Path, found):
    data, mime = found
    if not data or len(data) > _MAX_COVER_BYTES: return
    with _lock: _cover_cache[str(path)] = (data, mime)

def cover_bytes(path: Path):
    with _lock: hit = _cover_cache.get(str(path))
    if hit: return hit
    found = None
    if MutagenFile is not None:
        try:
            handle = MutagenFile(path)
            found = _embedded_cover(handle, getattr(handle, "tags", None))
        except Exception: pass
    if not found:
        side = _sidecar_for(path)
        if side:
            try: found = (side.read_bytes(), MIME_BY_EXT.get(side.suffix.lower(), "image/jpeg"))
            except OSError: pass
    if found: _store_cover(path, found)
    return found

def read_meta(path: Path) -> dict:
    meta = {"title": None, "artist": None, "album": None, "genre": None, "language": None,
            "duration": None, "has_cover": False}
    if MutagenFile is not None:
        try: handle = MutagenFile(path)
        except Exception: handle = None
        if handle is not None:
            info = getattr(handle, "info", None)
            length = getattr(info, "length", None) if info is not None else None
            if length and length > 0: meta["duration"] = round(float(length), 2)
            tags = getattr(handle, "tags", None)
            if tags:
                meta["title"] = _tag(tags, "TIT2", "title", "\xa9nam", "TITLE")
                meta["artist"] = _tag(tags, "TPE1", "artist", "\xa9ART", "ARTIST")
                meta["album"] = _tag(tags, "TALB", "album", "\xa9alb", "ALBUM")
                meta["genre"] = _tag(tags, "TCON", "genre", "\xa9gen", "GENRE")
                meta["language"] = _tag(tags, "TLAN", "language", "LANGUAGE")
            if _embedded_cover(handle, tags): meta["has_cover"] = True
    if not meta["has_cover"] and _sidecar_for(path): meta["has_cover"] = True
    return meta

def _track_dict(f: Path) -> dict:
    meta = read_meta(f)
    f_rel = rel_of(f)
    return {
        "name": f.name, "path": f_rel, "title": meta["title"] or f.stem,
        "artist": meta["artist"] or "", "album": meta["album"] or "",
        "duration": meta["duration"], "has_cover": bool(meta["has_cover"]),
        "audio": "/api/audio?path=" + quote(f_rel),
        "cover": ("/api/cover?path=" + quote(f_rel)) if meta["has_cover"] else None,
    }

def _normalize_str(s: str) -> str:
    if not s: return ""
    s = re.sub(r"[^\w\s]", "", s.lower())
    return " ".join(s.split())

def _signature_paths() -> dict[str, str]:
    """normalized 'artist - title' / filename  ->  relative path, for duplicate detection."""
    sigs: dict[str, str] = {}
    with LIBRARY_LOCK:
        for fd in LIBRARY_INDEX.values():
            for t in fd.get("tracks", []):
                a = (t.get("artist") or "").strip(); ti = (t.get("title") or "").strip()
                base = re.sub(r"\.[^.]+$", "", t.get("name", ""))
                if a and ti:
                    sigs[_normalize_str(f"{a} - {ti}")] = t["path"]
                    sigs[_normalize_str(f"{ti} - {a}")] = t["path"]
                if base: sigs[_normalize_str(base)] = t["path"]
    try:
        for p in MUSIC_ROOT.iterdir():
            if p.is_file() and p.suffix.lower() in AUDIO_EXT:
                sigs.setdefault(_normalize_str(p.stem), rel_of(p))
    except OSError: pass
    return sigs

def _get_existing_signatures() -> set[str]:
    return set(_signature_paths())


# ---------------------------------------------------------------------------
# Library snapshot cache + typo-tolerant local search
# ---------------------------------------------------------------------------
_LIB_CACHE: dict = {"at": 0.0, "tracks": []}
_LIB_CACHE_LOCK = threading.Lock()
_LIB_CACHE_TTL = float(os.environ.get("LIBRARY_CACHE_TTL", "15"))


def _invalidate_library_cache() -> None:
    with _LIB_CACHE_LOCK:
        _LIB_CACHE["at"] = 0.0


def _library_tracks() -> list[dict]:
    """One cached, sorted flat list of the whole library (browse is polled often)."""
    now = time.time()
    with _LIB_CACHE_LOCK:
        if _LIB_CACHE["at"] and now - _LIB_CACHE["at"] < _LIB_CACHE_TTL:
            return _LIB_CACHE["tracks"]
    tracks: list[dict] = []
    with LIBRARY_LOCK:
        for payload in LIBRARY_INDEX.values():
            tracks.extend(payload.get("tracks", []))
    if not tracks:
        files = sorted((p for p in MUSIC_ROOT.rglob("*") if p.is_file() and p.suffix.lower() in AUDIO_EXT),
                       key=lambda p: natural(str(p)))
        tracks = [_track_dict(f) for f in files]
    tracks.sort(key=lambda t: natural((t.get("title") or t.get("name") or "").lower()))
    with _LIB_CACHE_LOCK:
        _LIB_CACHE["tracks"] = tracks
        _LIB_CACHE["at"] = time.time()
    return tracks


def _fuzzy_ratio(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a, b).ratio()


def _query_words(q: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", (q or "").lower()) if w]


def _fuzzy_score(query: str, track: dict) -> float:
    """Typo-tolerant match: every query word must match a track word, literally or fuzzily."""
    hay = _query_words(f"{track.get('title') or ''} {track.get('artist') or ''} {track.get('name') or ''}")
    words = _query_words(query)
    if not words or not hay:
        return 0.0
    total = 0.0
    for w in words:
        best = 0.0
        for h in hay:
            if w == h:
                best = 1.0
                break
            if len(w) >= 3 and (w in h or h in w):
                best = max(best, 0.9)
            elif len(w) >= 4:
                best = max(best, _fuzzy_ratio(w, h))
        if best < 0.72:
            return 0.0
        total += best
    return total / len(words)


def _fuzzy_local_search(query: str, limit: int = 60) -> list[dict]:
    scored = [(_fuzzy_score(query, t), t) for t in _library_tracks()]
    hits = [pair for pair in scored if pair[0] > 0]
    hits.sort(key=lambda pair: (-pair[0], natural((pair[1].get("title") or "").lower())))
    return [t for _s, t in hits[:limit]]


def _correct_query(query: str) -> str:
    """Fix small typos against words the library already knows, e.g. 'blidning' -> 'blinding'.

    Conservative on purpose: a valid song/artist name must never be rewritten. We only
    keep a correction when the original query matches nothing and the corrected version
    actually matches the library. This stops e.g. 'tere liye' -> 'stereo lie'.
    """
    words = _query_words(query)
    if not words:
        return query
    if re.search(r"[^\x00-\x7F]", query):   # never touch non-ASCII (Urdu/Hindi/Punjabi/…) text
        return query
    # A query the library already understands needs no rewrite at all.
    best = 0.0
    for t in _library_tracks():
        best = max(best, _fuzzy_score(query, t))
        if best >= 0.99:
            break
    if best >= 0.9:
        return query
    vocab: set[str] = set()
    for t in _library_tracks()[:6000]:
        vocab.update(_query_words(f"{t.get('title') or ''} {t.get('artist') or ''}"))
    fixed = []
    for w in re.findall(r"[^\s]+", query):
        clean = re.sub(r"[^a-z0-9]", "", w.lower())
        if len(clean) >= 5 and clean not in vocab:
            match = difflib.get_close_matches(clean, vocab, n=1, cutoff=0.9)
            if match and match[0] not in ("there", "their", "these", "where", "which", "about"):
                fixed.append(re.sub(re.escape(clean), match[0], w, flags=re.I))
                continue
        fixed.append(w)
    candidate = " ".join(fixed)
    if candidate.lower() == query.lower():
        return query
    # Only accept the rewrite when it demonstrably finds a library song.
    return candidate if _fuzzy_local_search(candidate, limit=1) else query

# ---------------------------------------------------------------------------
# AI layer
# ---------------------------------------------------------------------------
_ai_lock = threading.Lock()
_cooldowns: dict[tuple, float] = {}
_last_call: dict[str, float] = {}
_MIN_GAP = {"groq": 2.5, "google": 4.5, "openrouter": 3.5}

def _build_slots() -> list[tuple[str, str, str]]:
    slots = []
    for key in GROQ_API_KEYS: slots += [("groq", key, m) for m in GROQ_MODELS]
    for key in GOOGLE_API_KEYS: slots += [("google", key, m) for m in GOOGLE_MODELS]
    for key in OPENROUTER_API_KEYS: slots += [("openrouter", key, m) for m in OPENROUTER_MODELS]
    return slots

def _cool(kind, key, model, seconds, whole_key=False):
    with _ai_lock: _cooldowns[(kind, key, "*" if whole_key else model)] = time.time() + seconds

def _remaining(kind, key, model) -> float:
    now = time.time()
    with _ai_lock:
        a = _cooldowns.get((kind, key, "*"), 0)
        b = _cooldowns.get((kind, key, model), 0)
    return max(0.0, max(a, b) - now)

def _secs_to_utc_midnight() -> float:
    now = dt.datetime.now(dt.timezone.utc)
    nxt = (now + dt.timedelta(days=1)).replace(hour=0, minute=1, second=0, microsecond=0)
    return (nxt - now).total_seconds()

def ai_seconds_until_available() -> float:
    slots = _build_slots()
    if not slots: return float("inf")
    return min(_remaining(*s) for s in slots)

def _pace(kind: str):
    gap = _MIN_GAP.get(kind, 2.0)
    with _ai_lock:
        wait = _last_call.get(kind, 0) + gap - time.time()
        _last_call[kind] = max(time.time(), _last_call.get(kind, 0) + gap)
    if wait > 0: time.sleep(wait)

def _handle_http_error(kind, key, model, resp):
    status = resp.status_code
    body = (resp.text or "")[:300].lower()
    tail = key[-4:]
    if status == 429:
        retry = resp.headers.get("Retry-After")
        daily = any(x in body for x in ("per-day", "per day", "daily", "quota", "free-models-per-day"))
        if daily:
            secs = _secs_to_utc_midnight()
            _cool(kind, key, model, secs, whole_key=True)
            print(f"[AI] {kind} key ...{tail} hit DAILY limit; paused {int(secs/60)} min.")
        else:
            try: secs = max(5.0, float(retry))
            except (TypeError, ValueError): secs = 90.0
            _cool(kind, key, model, secs)
            print(f"[AI] {kind}/{model} rate-limited; paused {int(secs)}s.")
    elif status in (401, 403):
        _cool(kind, key, model, 86400, whole_key=True)
        print(f"[AI] {kind} key ...{tail} rejected ({status}); disabled for 24h. Check the key.")
    elif status == 402:
        _cool(kind, key, model, 3600, whole_key=True)
        print(f"[AI] {kind} key ...{tail} needs credits (402); skipping for 1h.")
    elif status in (400, 404):
        _cool(kind, key, model, 21600)
        print(f"[AI] {kind}/{model} unavailable ({status}); disabled for 6h.")
    else:
        _cool(kind, key, model, 120)
        print(f"[AI] {kind}/{model} error {status}; paused 2 min.")

def _call_slot(kind, key, model, prompt, max_tokens) -> str | None:
    _pace(kind)
    try:
        if kind == "google":
            resp = requests.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                headers={"Content-Type": "application/json", "x-goog-api-key": key},
                json={"contents": [{"parts": [{"text": prompt}]}],
                      "generationConfig": {"temperature": 0.1, "maxOutputTokens": max_tokens}},
                timeout=25)
        else:
            url = ("https://api.groq.com/openai/v1/chat/completions" if kind == "groq"
                   else "https://openrouter.ai/api/v1/chat/completions")
            headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
            if kind == "openrouter":
                headers["HTTP-Referer"] = "http://localhost:8080"
                headers["X-Title"] = "Musify"
            resp = requests.post(url, headers=headers, timeout=25,
                                 json={"model": model, "temperature": 0.1, "max_tokens": max_tokens,
                                       "messages": [{"role": "user", "content": prompt}]})
    except Exception as e:
        _cool(kind, key, model, 120)
        print(f"[AI] {kind}/{model} network error: {e}")
        return None

    if resp.status_code != 200:
        _handle_http_error(kind, key, model, resp)
        return None
    try:
        data = resp.json()
        if kind == "google":
            text = data["candidates"][0]["content"]["parts"][0]["text"]
        else:
            if "error" in data and not data.get("choices"):
                code = (data["error"] or {}).get("code")
                if code == 429:
                    fake = type("R", (), {"status_code": 429, "text": json.dumps(data), "headers": {}})()
                    _handle_http_error(kind, key, model, fake)
                else:
                    _cool(kind, key, model, 300)
                return None
            text = data["choices"][0]["message"]["content"]
        return (text or "").strip() or None
    except Exception as e:
        _cool(kind, key, model, 120)
        print(f"[AI] {kind}/{model} bad response: {e}")
        return None

def _query_ai(prompt: str, max_tokens: int = 600) -> str | None:
    for kind, key, model in _build_slots():
        if _remaining(kind, key, model) > 0: continue
        text = _call_slot(kind, key, model, prompt, max_tokens)
        if text: return text
    return None

def _extract_json(text: str):
    if not text: return None
    text = re.sub(r"```(?:json)?", "", text).strip()
    for pattern in (r"\{.*\}", r"\[.*\]"):
        m = re.search(pattern, text, re.S)
        if m:
            try: return json.loads(m.group(0))
            except Exception: continue
    return None

# ---------------------------------------------------------------------------
# AI sorting (root loose files = "Unsorted"): by genre OR by language
# ---------------------------------------------------------------------------
_sort_cache_lock = threading.Lock()

def _load_sort_cache() -> dict:
    data = {}
    if SORT_CACHE_FILE.exists():
        try: data = json.loads(SORT_CACHE_FILE.read_text("utf-8"))
        except Exception: data = {}
    for k in ("artists", "lang_artists", "failed"): data.setdefault(k, {})
    return data

def _save_sort_cache(cache: dict):
    try: SORT_CACHE_FILE.write_text(json.dumps(cache), "utf-8")
    except Exception as e: print(f"Failed to save sort cache: {e}")

def _clean_folder_name(raw: str | None) -> str | None:
    if not raw: return None
    name = re.sub(r"\(\d+\)", "", raw)
    name = re.sub(r"[^a-zA-Z0-9\s-]", "", name).strip()
    if not name or name.isdigit() or len(name) > 30: return None
    return name.title()

# Language detection: tag -> script -> AI
_ISO_LANG = {
    "eng": "English", "urd": "Urdu", "hin": "Hindi", "pan": "Punjabi", "ara": "Arabic",
    "spa": "Spanish", "fra": "French", "fre": "French", "deu": "German", "ger": "German",
    "por": "Portuguese", "ita": "Italian", "tur": "Turkish", "rus": "Russian",
    "kor": "Korean", "jpn": "Japanese", "zho": "Chinese", "chi": "Chinese", "fas": "Persian",
    "per": "Persian", "ben": "Bengali", "tam": "Tamil", "tel": "Telugu", "pus": "Pashto",
}
_SCRIPT_LANG = [
    (r"[\u0900-\u097F]", "Hindi"), (r"[\u0A00-\u0A7F]", "Punjabi"), (r"[\uAC00-\uD7AF]", "Korean"),
    (r"[\u3040-\u30FF]", "Japanese"), (r"[\u4E00-\u9FFF]", "Chinese"), (r"[\u0400-\u04FF]", "Russian"),
    (r"[\u0E00-\u0E7F]", "Thai"), (r"[\u0980-\u09FF]", "Bengali"), (r"[\u0B80-\u0BFF]", "Tamil"),
    (r"[\u0C00-\u0C7F]", "Telugu"), (r"[\u0370-\u03FF]", "Greek"), (r"[\u0590-\u05FF]", "Hebrew"),
]

def _language_local(meta: dict, fp: Path) -> str | None:
    tag = (meta.get("language") or "").strip().lower()
    if tag:
        name = _ISO_LANG.get(tag[:3]) or (tag.title() if tag.isalpha() and len(tag) > 3 else None)
        if name: return _clean_folder_name(name)
    text = f"{meta.get('title') or ''} {meta.get('artist') or ''} {fp.stem}"
    for pat, name in _SCRIPT_LANG:
        if re.search(pat, text): return name
    return None  # Latin / Arabic script -> ask the AI

def _classify_batch(items: list[tuple[int, str, str]], mode: str = "genre") -> dict[int, str]:
    lines = "\n".join(f"{i}: {a} - {t}" for i, a, t in items)
    if mode == "language":
        prompt = (
            "Identify the main sung language of each song from its title and artist. "
            "Romanized Urdu, Hindi or Punjabi lyrics count as that language; purely instrumental = Instrumental. "
            "Reply with ONLY a JSON object mapping the song number to the language name in English "
            '(e.g. English, Urdu, Hindi, Punjabi, Arabic, Spanish, Korean), like {"0":"English","1":"Urdu"}. '
            "No other text.\n\nSongs:\n" + lines
        )
    else:
        prompt = (
            "Assign each song to ONE broad genre/mood folder name "
            "(e.g. Pop, Rock, Chill, Hip-Hop, Electronic, Jazz, Classical, Country, R&B, Metal, Folk, Bollywood). "
            "Reply with ONLY a JSON object mapping the song number to the folder name, "
            'like {"1":"Pop","2":"Rock"}. No other text.\n\nSongs:\n' + lines
        )
    data = _extract_json(_query_ai(prompt, max_tokens=60 + 12 * len(items)))
    out: dict[int, str] = {}
    if isinstance(data, dict):
        for k, v in data.items():
            try:
                name = _clean_folder_name(str(v))
                if name: out[int(k)] = name
            except (ValueError, TypeError): continue
    return out

def ai_sort_library(force: bool = False, mode: str = "genre"):
    global IS_SORTING
    if IS_SORTING: return False
    IS_SORTING = True
    try:
        loose = [p for p in MUSIC_ROOT.iterdir() if p.is_file() and p.suffix.lower() in AUDIO_EXT]
        if not loose: return False
        mode = "language" if mode == "language" else "genre"
        ckey = "lang_artists" if mode == "language" else "artists"

        with _sort_cache_lock: cache = _load_sort_cache()
        now = time.time()
        plan: dict[Path, str] = {}
        need_ai: list[tuple[Path, str, str, str]] = []

        for fp in loose:
            fkey = f"{mode}:{fp.name}"
            if not force and now - cache["failed"].get(fkey, 0) < AI_RETRY_AFTER: continue
            meta = read_meta(fp)
            title = meta["title"] or fp.stem
            artist = meta["artist"] or ""
            akey = _normalize_str(artist)
            folder = _language_local(meta, fp) if mode == "language" else _clean_folder_name(meta["genre"])
            if not folder and akey: folder = cache[ckey].get(akey)
            if folder: plan[fp] = folder
            else: need_ai.append((fp, artist or "Unknown", title, akey))

        if need_ai and ALL_KEYS:
            print(f"AI Sort ({mode}): {len(plan)} sorted locally, {len(need_ai)} need AI.")
            for start in range(0, len(need_ai), AI_BATCH_SIZE):
                if ai_seconds_until_available() > 0:
                    print("AI Sort: all providers cooling down; stopping early, will retry later.")
                    break
                chunk = need_ai[start:start + AI_BATCH_SIZE]
                result = _classify_batch([(i, a, t) for i, (_, a, t, _) in enumerate(chunk)], mode)
                for i, (fp, _, _, akey) in enumerate(chunk):
                    folder = result.get(i)
                    if folder:
                        plan[fp] = folder
                        if akey: cache[ckey][akey] = folder
                    else:
                        cache["failed"][f"{mode}:{fp.name}"] = now
        elif need_ai:
            print(f"AI Sort: {len(need_ai)} files need AI but no keys are set; leaving them in Unsorted.")
            for fp, _, _, _ in need_ai: cache["failed"][f"{mode}:{fp.name}"] = now

        moved_any = False
        for fp, folder in plan.items():
            try:
                dest_dir = MUSIC_ROOT / folder
                dest_dir.mkdir(exist_ok=True)
                dest = dest_dir / fp.name
                if fp.parent.resolve() != dest_dir.resolve() and not dest.exists():
                    old_rel = rel_of(fp)
                    shutil.move(str(fp), str(dest))
                    features.on_move(old_rel, rel_of(dest))   # keep playlists pointing at the new path
                    print(f"AI Sort: {fp.name} -> {folder}/")
                    moved_any = True
            except Exception as e:
                print(f"AI Sort: could not move {fp.name}: {e}")

        with _sort_cache_lock: _save_sort_cache(cache)
        if moved_any: scan_in_background()
        return moved_any
    finally:
        IS_SORTING = False

def ai_sort_background():
    print(f"Auto-Sorter loop started (every {AI_SORT_INTERVAL // 60} min, or right after new downloads).")
    while True:
        try:
            s = features.lib_settings()["auto_sort"]
            if s.get("enabled", True):
                ai_sort_library(force=False, mode=s.get("mode", "genre"))
        except Exception as e:
            print(f"Auto-Sorter error: {e}")
        _sort_wake.wait(AI_SORT_INTERVAL)
        _sort_wake.clear()

@app.route("/api/ai/sort", methods=["POST"])
def api_ai_sort():
    # Folders and AI organisation were removed — every song lives flat in the music folder.
    return jsonify({"error": "Organising into folders is no longer supported."}), 410

@app.get("/api/ai/status")
def api_ai_status():
    wait = ai_seconds_until_available()
    return jsonify({
        "providers": len(_build_slots()),
        "available_now": wait == 0,
        "next_available_in_seconds": None if wait == float("inf") else int(wait),
    })

# ---------------------------------------------------------------------------
# Library scanner / browse
# ---------------------------------------------------------------------------
def _folder_payload(folder: Path):
    """Return (payload, subfolders) for one folder. Root hides loose files behind a virtual 'Unsorted' folder."""
    rel = rel_of(folder)
    try:
        entries = [p for p in folder.iterdir()
                   if not p.name.startswith(".") and (not p.is_dir() or p.name.lower() not in BLACKLISTED_DIRS)]
    except OSError:
        return None, []
    subs = sorted((p for p in entries if p.is_dir()), key=lambda p: natural(p.name))
    files = sorted((p for p in entries if p.is_file() and p.suffix.lower() in AUDIO_EXT), key=lambda p: natural(p.name))

    tracks = [_track_dict(f) for f in files]
    folder_cover = None
    if _sidecar_cover(folder): folder_cover = "/api/cover?path=" + quote(rel)
    elif tracks: folder_cover = next((t["cover"] for t in tracks if t["cover"]), None)

    folders_data = [{"name": p.name, "path": rel_of(p)} for p in subs]

    return {
        "path": rel, "name": folder.name if rel else "Music",
        "parent": rel_of(folder.parent) if rel else None, "cover": folder_cover,
        "folders": folders_data, "tracks": tracks, "root": str(MUSIC_ROOT),
    }, subs

def scan_library():
    global LIBRARY_INDEX, IS_SCANNING
    IS_SCANNING = True
    print("Scanning library...")
    new_index: dict = {}

    def walk(folder: Path):
        payload, subs = _folder_payload(folder)
        if payload is None: return
        new_index[payload["path"]] = payload
        for sub in subs: walk(sub)

    try:
        walk(MUSIC_ROOT)
        with LIBRARY_LOCK: LIBRARY_INDEX = new_index
        print(f"Scan complete. {len(new_index)} folders.")
    finally:
        IS_SCANNING = False
        _invalidate_library_cache()
        try: features.sync_songs(LIBRARY_INDEX)
        except Exception as exc: print(f"DB: song sync skipped: {exc}")

def scan_in_background():
    """Kick off a rescan and hand back the thread so callers that need the new
    index immediately (e.g. an upload) can wait for it."""
    t = threading.Thread(target=scan_library, daemon=True)
    t.start()
    return t

@app.get("/api/browse")
def api_browse():
    rel = request.args.get("path", "").strip("/")
    if rel.startswith("__playlist__/"):
        return features.browse_playlist(rel)
    if IS_SCANNING and not LIBRARY_INDEX:
        return jsonify({"status": "scanning"}), 202
    # The library is a single flat list of songs — no folders, no "Unsorted".
    tracks = _library_tracks()
    cover = next((t["cover"] for t in tracks if t.get("cover")), None)
    return jsonify({"path": "", "name": "Music", "parent": None, "cover": cover,
                    "folders": [], "tracks": tracks, "root": str(MUSIC_ROOT)})

@app.get("/api/audio")
def api_audio():
    path = resolve(request.args.get("path", ""))
    if not path.is_file() or path.suffix.lower() not in AUDIO_EXT: abort(404)
    mime = "audio/webm" if path.suffix.lower() == ".webm" else None
    return send_file(path, mimetype=mime, conditional=True, max_age=0, download_name=path.name)

@app.get("/api/cover")
def api_cover():
    path = resolve(request.args.get("path", ""))
    if path.is_dir():
        side = _sidecar_cover(path)
        if not side: abort(404)
        data = side.read_bytes()
        mime = MIME_BY_EXT.get(side.suffix.lower(), "image/jpeg")
    elif path.is_file():
        found = cover_bytes(path)
        if not found: abort(404)
        data, mime = found
    else:
        abort(404)
    response = send_file(io.BytesIO(data), mimetype=mime, conditional=True)
    response.headers["Cache-Control"] = "public, max-age=86400"
    return response

# A tiny server-side grace period so someone hammering "next" can't flood the DB/worker pool.
_play_lock = threading.Lock()
_last_play_at: dict[str, float] = {}
_PLAY_MIN_GAP = float(os.environ.get("PLAY_MIN_GAP", "0.25"))

@app.post("/api/play")
def api_play():
    data = request.get_json(silent=True) or {}
    uid = features.current_uid() or "?"
    now = time.time()
    with _play_lock:
        if now - _last_play_at.get(uid, 0) < _PLAY_MIN_GAP:
            return jsonify({"status": "throttled", "play_id": None})
        _last_play_at[uid] = now
    play_id = features.start_play(data)
    features.set_now_playing(data.get("title", ""), data.get("artist", ""))
    # Pull in whatever the listener is predicted to play next, ahead of time.
    features.prefetch_for_user(uid)
    return jsonify({"status": "ok", "play_id": play_id})

@app.get("/")
@app.get("/index.html")
def index():
    page = ROOT_DIR / FRONTEND
    if not page.is_file():
        return "Frontend build not found. Run npm run build before starting the server.", 503
    return send_file(page)

@app.get("/p/<share>")
def shared_playlist_page(share):
    """Public playlist links open the app on that playlist (the SPA reads the path)."""
    page = ROOT_DIR / FRONTEND
    if not page.is_file():
        return "Frontend build not found. Run npm run build before starting the server.", 503
    return send_file(page)

@app.get("/status")
def status_page():
    page = ROOT_DIR / "dist" / "status.html"
    if not page.is_file(): page = ROOT_DIR / "html" / "status.html"
    if not page.is_file(): abort(404)
    return send_file(page)


@app.get("/manifest.webmanifest")
def web_manifest():
    f = ROOT_DIR / "manifest.webmanifest"
    if not f.is_file(): abort(404)
    resp = send_file(f, mimetype="application/manifest+json")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.get("/sw.js")
def service_worker():
    f = ROOT_DIR / "sw.js"
    if not f.is_file(): abort(404)
    resp = send_file(f, mimetype="application/javascript")
    resp.headers["Cache-Control"] = "no-cache"
    resp.headers["Service-Worker-Allowed"] = "/"
    return resp


@app.errorhandler(404)
def not_found(err):
    """A real 404 page for people, JSON for the API."""
    if request.path.startswith("/api/") or request.path in ("/manifest.webmanifest", "/sw.js"):
        return jsonify(error="Not found"), 404
    page = ROOT_DIR / "dist" / "404.html"
    if not page.is_file(): page = ROOT_DIR / "404.html"
    if page.is_file() and request.accept_mimetypes.best != "application/json":
        return send_file(page), 404
    return jsonify(error="Not found"), 404


@app.get("/popout")
def popout_page():
    """Same-origin mini player — reliable window.opener/postMessage, unlike a Blob page."""
    page = ROOT_DIR / "dist" / "popout.html"
    if not page.is_file(): page = ROOT_DIR / "html" / "popout.html"
    if not page.is_file(): abort(404)
    return send_file(page)

@app.post("/api/refresh")
def api_refresh():
    scan_in_background()
    return jsonify({"status": "scanning"})

# ---------------------------------------------------------------------------
# Online search & download
# ---------------------------------------------------------------------------
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
       "Chrome/120.0.0.0 Safari/537.36")

_VIDEO_NOISE = (
    "full album", "full ep", "mixtape", "compilation", "playlist", "mix 20", "1 hour", "hours loop",
    "teaser", "trailer", "reaction", "episode", "podcast", "lyrics", "lyric video", "sub espa",
    "subtitulado", "video oficial", "cover", "nightcore", "slowed", "sped up", "8d audio", "reverb",
)


def _is_artist_channel(entry: dict) -> bool:
    """True when a result is published by the artist themselves: the auto-generated
    "Artist - Topic" channel, a VEVO channel, a verified artist channel whose name
    appears in the title, or an entry that carries an explicit artist field."""
    chan = (entry.get("uploader") or entry.get("channel") or "").strip().lower()
    title = str(entry.get("title") or "").lower()
    if not chan: return False
    if chan.endswith(" - topic"): return True
    if "vevo" in chan: return True
    if entry.get("channel_is_verified") and chan in title: return True
    artist = (entry.get("artist") or "").strip().lower()
    if artist and len(artist) > 2 and (artist in chan or chan in artist or artist in title): return True
    return False


def _candidate(entry: dict) -> dict | None:
    """Normalise one yt-dlp result into a song candidate (ranking happens later)."""
    if not entry or not entry.get("title"): return None
    title = str(entry.get("title") or "").strip()
    low = title.lower()
    if any(n in low for n in _VIDEO_NOISE): return None
    dur = entry.get("duration")
    if dur is not None and (dur < 20 or dur > 900): return None
    if entry.get("live_status") in ("is_live", "is_upcoming"): return None
    thumbs = entry.get("thumbnails", [])
    thumb = thumbs[-1].get("url") if thumbs else entry.get("thumbnail", "")
    url = entry.get("webpage_url") or (
        f"https://www.youtube.com/watch?v={entry.get('id')}" if entry.get("id") else entry.get("url"))
    if not url: return None
    try: views = int(entry.get("view_count") or 0)
    except (TypeError, ValueError): views = 0
    return {"id": entry.get("id"), "title": title, "url": url,
            "thumbnail": thumb, "duration": dur,
            "uploader": entry.get("uploader") or entry.get("channel") or "Unknown",
            "official": _is_artist_channel(entry),
            "verified": bool(entry.get("channel_is_verified")),
            "views": views}


def _learning() -> dict:
    """Search lessons shared across listeners: queries that led to a real song pick.
    This is the closest thing to training a hosted model we can do — it feeds the
    keyword planner concrete examples and boosts songs people actually chose."""
    d = db.kv_get("search_learning", {}) or {}
    if not isinstance(d, dict): d = {}
    pairs = d.get("pairs") if isinstance(d.get("pairs"), list) else []
    d["pairs"] = [p for p in pairs if isinstance(p, list) and len(p) == 2][-150:]
    return d


def _remember(query: str, title: str) -> None:
    """Store a query → song pair after it is actually played/downloaded."""
    q, t = (query or "").strip()[:120], (title or "").strip()[:160]
    if not q or not t: return
    d = _learning()
    pairs = [p for p in d["pairs"] if p[0].lower() != q.lower()]
    pairs.append([q, t])
    d["pairs"] = pairs[-150:]
    try: db.kv_set("search_learning", d)
    except Exception: pass


def _heuristic_plan(query: str) -> dict:
    """Deterministic keyword building — works with no AI at all."""
    q = re.sub(r"\s+", " ", query.strip())
    q = re.sub(r"^(play|find|search|download)\s+", "", q, flags=re.I).strip() or q
    artist, title = "", ""
    parts = re.split(r"\s+[-–—]\s+", q, maxsplit=1)
    if len(parts) == 2:
        artist, title = parts[0].strip(), parts[1].strip()
    else:
        m = re.match(r"^(.+?)\s+by\s+(.+)$", q, flags=re.I)
        if m: title, artist = m.group(1).strip(), m.group(2).strip()
    kws = [q]
    if artist and title: kws.append(f"{artist} {title}")
    kws.append(f"{q} official audio")
    return {"artist": artist, "title": title,
            "keywords": list(dict.fromkeys(kws))[:3], "ai": False}


_search_plan_cache: dict[str, tuple[float, dict]] = {}
_search_cache: dict[str, tuple[float, list]] = {}
_SEARCH_TTL = 900


def _ai_plan(query: str) -> dict:
    """Ask the free-tier AI for artist/title + search keywords; fall back to heuristics."""
    key = query.strip().lower()
    hit = _search_plan_cache.get(key)
    if hit and time.time() - hit[0] < 1800: return hit[1]
    plan = _heuristic_plan(query)
    if ALL_KEYS and ai_seconds_until_available() == 0:
        learned = _learning().get("pairs")[-8:]
        examples = "\n".join(f"- {q}  =>  {t}" for q, t in learned) or "(none yet)"
        prompt = (
            "You turn a listener's music search into precise YouTube search keywords. "
            "Fix typos, split artist and title, and drop filler words. "
            "Reply with ONLY JSON: {\"artist\":\"...\",\"title\":\"...\","
            "\"keywords\":[\"...\",\"...\",\"...\"]}. "
            "Give 3 short keywords that would find the official song/audio: the literal song, "
            "'Artist Title official audio', and one useful variant. No quotes, no extra text. "
            "For a mood/genre query, use 3 realistic single-track searches (not hour-long mixes).\n"
            "Examples of searches that found the right song for other listeners:\n"
            f"{examples}\n"
            f"Query: {query}"
        )
        data = _extract_json(_query_ai(prompt, max_tokens=160))
        if isinstance(data, dict):
            kws = [str(x).strip()[:80] for x in (data.get("keywords") or []) if str(x).strip()][:3]
            if kws:
                plan = {"artist": str(data.get("artist") or plan["artist"])[:60],
                        "title": str(data.get("title") or plan["title"])[:80],
                        "keywords": list(dict.fromkeys(kws + plan["keywords"]))[:4],
                        "ai": True}
    plan["learned"] = [t for _q, t in _learning().get("pairs")[-8:]]
    _search_plan_cache[key] = (time.time(), plan)
    return plan


def _rank_score(item: dict, query: str, plan: dict) -> float:
    """Blend officialness, title/artist match, popularity (views) and duration sanity."""
    title = item["title"].lower()
    score = 0.0
    if item["official"]: score += 100.0
    if item["verified"]: score += 6.0
    tokens = [w for w in re.findall(r"[a-z0-9]+", query.lower()) if len(w) > 2]
    if tokens:
        score += 45.0 * sum(1 for w in tokens if w in title) / len(tokens)
    artist = (plan.get("artist") or "").lower()
    if artist and artist in title: score += 30.0
    ktitle = (plan.get("title") or "").lower()
    if ktitle and ktitle in title: score += 18.0
    views = item.get("views") or 0
    if views > 0: score += min(40.0, math.log10(views + 1) * 6)
    if "official audio" in title: score += 10.0
    elif "official video" in title or "official music video" in title: score += 6.0
    # Variants are only relevant when the listener asked for them.
    qlow = query.lower()
    for word, penalty in (("instrumental", 30.0), ("karaoke", 35.0), ("remix", 18.0), ("live", 12.0)):
        if word in title and word not in qlow: score -= penalty
    # Songs that were actually chosen for similar searches in the past rank higher.
    for picked in plan.get("learned") or []:
        p = picked.lower()
        if p and (p in title or title in p): score += 22.0; break
    dur = item.get("duration") or 0
    if 60 <= dur <= 420: score += 8.0
    return score


def _raw_search(query: str, limit: int) -> list[dict]:
    opts = {"format": "bestaudio/best", "noplaylist": True, "quiet": True, "extract_flat": "in_playlist",
            "nocheckcertificate": True, "ignoreerrors": True, "user_agent": _UA}
    opts.update(_yt_cookies_options())
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(f"ytsearch{max(8, limit)}:{query}", download=False)
    return [e for e in (info or {}).get("entries", []) or [] if e]


def _search_songs(query: str, n: int = 10) -> list[dict]:
    """AI keyword expansion → official-song search → popularity ranking."""
    if not YTDLP_OK: return []
    key = query.strip().lower()
    cached = _search_cache.get(key)
    if cached and time.time() - cached[0] < _SEARCH_TTL:
        return cached[1][:n]

    plan = _ai_plan(query)
    # The literal query is always searched first; then an "official audio" variant and one
    # AI keyword add coverage without letting the model replace what the listener typed.
    extras = [f"{query} official audio"]
    extras += [k for k in plan.get("keywords", [])
               if k.strip().lower() != key and "official audio" not in k.lower()][:1]
    queries = [query] + list(dict.fromkeys(extras))[:2]

    def _one(q: str) -> list[dict]:
        try: return _raw_search(q, n)
        except Exception as e:
            print(f"[search] {q!r} failed: {e}"); return []

    try:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=max(1, len(queries))) as pool:
            batches = list(pool.map(_one, queries))
    except Exception:
        batches = [_one(q) for q in queries]

    seen: set[str] = set()
    candidates: list[dict] = []
    for entries in batches:
        for entry in entries:
            item = _candidate(entry)
            if not item: continue
            sig = item["id"] or (item["title"] + "|" + item["uploader"]).lower()
            if sig in seen: continue
            seen.add(sig); candidates.append(item)

    if not candidates:   # mood/genre queries often only have long mixes — look for single tracks
        for fallback in (query, f"{query} song", f"{query} track"):
            try: candidates = [c for c in (_candidate(e) for e in _raw_search(fallback, n * 2)) if c]
            except Exception as e:
                print(f"[search] fallback {fallback!r} failed: {e}")
            if candidates: break

    # Intent filter: if some candidates contain every meaningful query word, drop the rest.
    tokens = [w for w in re.findall(r"[a-z0-9]+", query.lower()) if len(w) > 2]
    if len(tokens) >= 2:
        tight = [c for c in candidates if all(t in c["title"].lower() for t in tokens)]
        if tight: candidates = tight

    scored = sorted(((_rank_score(c, query, plan), c) for c in candidates), key=lambda x: x[0], reverse=True)
    # Prefer official uploads; only surface community uploads when nothing official exists.
    official = [pair for pair in scored if pair[1]["official"]]
    use = official or scored
    out = [{**c, "score": round(s, 1), "ai": bool(plan.get("ai")), "provider": "youtube"}
           for s, c in use[:n]]
    _search_cache[key] = (time.time(), out)
    return out


# ---------------------------------------------------------------------------
# Multi-source search: YouTube + SoundCloud + Spotify + other catalogues.
# Everything is merged into one ranked list; the UI never names the source.
# ---------------------------------------------------------------------------
_all_search_cache: dict[str, tuple[float, list]] = {}
_ALL_SEARCH_TTL = 600


def _result_artist(item: dict) -> str:
    return str(item.get("artist") or item.get("uploader") or "").replace(" - Topic", "").strip()


def _result_key(item: dict) -> str:
    """Normalise a result so the same song from different catalogues collapses to one row."""
    title = str(item.get("title") or "")
    title = re.sub(r"\s*[\(\[].*?[\)\]]\s*", " ", title)
    title = re.sub(r"\s+(official|lyrics?|audio|video|music video|visuali[sz]er).*$", "", title, flags=re.I)
    artist = _result_artist(item)
    for sep in (" - ", " – ", " — "):
        if sep in title:
            left, _, right = title.partition(sep)
            # 'Artist - Title' on one side is common on SoundCloud/YouTube.
            if artist and (artist.lower() in left.lower() or artist.lower() in right.lower()):
                title = right if artist.lower() in left.lower() else left
            break
    return _normalize_str(f"{artist} {title}") or _normalize_str(title)


def _soundcloud_search(query: str, limit: int = 10) -> list[dict]:
    if not YTDLP_OK:
        return []
    opts = {"format": "bestaudio/best", "noplaylist": True, "quiet": True, "extract_flat": "in_playlist",
            "nocheckcertificate": True, "ignoreerrors": True, "user_agent": _UA}
    opts.update(_yt_cookies_options())
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(f"scsearch{max(8, limit)}:{query}", download=False)
    out: list[dict] = []
    for e in (info or {}).get("entries") or []:
        if not e or not e.get("title"):
            continue
        dur = e.get("duration")
        if dur and (dur < 20 or dur > 900):
            continue
        url = e.get("webpage_url") or e.get("url")
        if not url:
            continue
        thumbs = e.get("thumbnails") or []
        out.append({"id": e.get("id"), "title": str(e.get("title")).strip(), "url": url,
                    "thumbnail": (thumbs[-1].get("url") if thumbs else e.get("thumbnail") or ""),
                    "duration": dur, "uploader": e.get("uploader") or e.get("channel") or "",
                    "official": False, "verified": False,
                    "views": int(e.get("view_count") or 0), "provider": "soundcloud",
                    "score": 0.0, "ai": False})
    return out[:limit]


def _itunes_search(query: str, limit: int = 10) -> list[dict]:
    """Public catalogue search — gives clean titles/artists and artwork without an API key."""
    try:
        r = requests.get("https://itunes.apple.com/search",
                         params={"term": query, "entity": "song", "media": "music", "limit": limit},
                         headers={"User-Agent": _UA}, timeout=10)
        if not r.ok:
            return []
        items = (r.json() or {}).get("results") or []
    except Exception as exc:
        print(f"[search] catalogue lookup failed: {exc}")
        return []
    out = []
    for it in items:
        title = str(it.get("trackName") or "").strip()
        artist = str(it.get("artistName") or "").strip()
        if not title:
            continue
        out.append({"id": it.get("trackId"), "title": title, "artist": artist,
                    "album": it.get("collectionName") or "",
                    "duration": round((it.get("trackTimeMillis") or 0) / 1000) or None,
                    "thumbnail": str(it.get("artworkUrl100") or "").replace("100x100", "300x300"),
                    "url": "", "query": f"{artist} {title}".strip(),
                    "uploader": artist, "official": True, "verified": False, "views": 0,
                    "provider": "catalogue", "score": 0.0, "ai": False})
    return out


def _search_all(query: str, limit: int = 22) -> list[dict]:
    """Query every source in parallel, merge, de-duplicate and rank. Source names stay internal."""
    key = query.strip().lower()
    hit = _all_search_cache.get(key)
    if hit and time.time() - hit[0] < _ALL_SEARCH_TTL:
        return hit[1]

    from concurrent.futures import ThreadPoolExecutor
    jobs = {
        "youtube": (_search_songs, (query, 12)),
        "soundcloud": (_soundcloud_search, (query, 10)),
        "catalogue": (_itunes_search, (query, 10)),
        "spotify": (_spotify_track_results, (query, 8)),
    }
    groups: dict[str, list] = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {name: pool.submit(fn, *args) for name, (fn, args) in jobs.items()}
        for name, fut in futures.items():
            try:
                groups[name] = fut.result() or []
            except Exception as exc:
                print(f"[search] {name} failed: {exc}")
                groups[name] = []

    merged: list[dict] = []
    seen: set[str] = set()
    # Playable results (direct URLs) first so a duplicate row is always actionable.
    for name in ("youtube", "soundcloud", "spotify", "catalogue"):
        for item in groups.get(name, []):
            k = _result_key(item)
            if not k or k in seen:
                continue
            seen.add(k)
            item.setdefault("query", f"{_result_artist(item)} {item.get('title') or ''}".strip())
            merged.append(item)

    def _rank(item: dict):
        return (0 if item.get("downloaded") else 1,
                -(item.get("score") or 0),
                0 if item.get("url") else 1,
                -(item.get("views") or 0))

    merged.sort(key=_rank)
    out = merged[:limit]
    _all_search_cache[key] = (time.time(), out)
    return out


def _existing_path_for_title(title: str, uploader: str = "") -> str | None:
    """Best-effort duplicate check so a song is never downloaded twice."""
    title = str(title or "")
    uploader = str(uploader or "")
    if not title and not uploader:
        return None
    sigmap = _signature_paths()
    base = re.sub(r"\s*[\(\[].*?[\)\]]\s*", " ", title).strip()
    clean = re.sub(r"\s+(official|lyrics?|audio|video|music video).*$", "", base, flags=re.I).strip()
    cands = [_normalize_str(base), _normalize_str(clean), _normalize_str(title)]
    if uploader:
        artist = re.sub(r"\s*-\s*topic$", "", uploader, flags=re.I).strip()
        cands += [_normalize_str(f"{artist} - {clean}"), _normalize_str(f"{clean} - {artist}")]
    return next((sigmap.get(c) for c in cands if c and sigmap.get(c)), None)


def _mark_downloaded(items: list[dict]) -> list[dict]:
    """Flag online results that already exist in the library, so the UI can disable
    downloading them again and point at the local copy instead."""
    for item in items:
        path = _existing_path_for_title(item.get("title") or "", item.get("uploader") or "")
        item["downloaded"] = bool(path)
        item["downloaded_path"] = path
    return items


@app.get("/api/online/search")
def api_online_search():
    query = request.args.get("q", "").strip()
    if not query: return jsonify({"error": "Missing query"}), 400
    if not YTDLP_OK: return jsonify({"error": "yt-dlp is not installed."}), 503
    try:
        corrected = _correct_query(query)
        results = [dict(x) for x in _search_all(corrected)]
        _mark_downloaded(results)
        results.sort(key=lambda x: (0 if x.get("downloaded") else 1,
                                    -(x.get("score") or 0),
                                    0 if x.get("url") else 1,
                                    -(x.get("views") or 0)))
        plan = _search_plan_cache.get(corrected.strip().lower(), (0, {}))[1]
        # Only intentional searches (Enter / chip / recommendation) are stored in history.
        if request.args.get("record", "1") != "0":
            db.log_event(features.current_uid(), "search",
                         {"q": query[:120], "ai": bool(plan.get("ai")), "results": len(results)})
        return jsonify({"results": results, "ai": bool(plan.get("ai")),
                        "corrected": corrected if corrected.lower() != query.lower() else "",
                        "keywords": plan.get("keywords") or [corrected]})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

_dl_lock = threading.Lock()

def _yt_audio_options(outtmpl: str) -> tuple[dict, str | None]:
    ffmpeg_exe = get_ffmpeg_executable()
    opts = {"format": "bestaudio/best", "outtmpl": outtmpl,
            "noplaylist": True, "quiet": True, "nocheckcertificate": True, "user_agent": _UA}
    opts.update(_yt_cookies_options())
    if ffmpeg_exe:
        opts["ffmpeg_location"] = ffmpeg_exe
        opts["postprocessors"] = [
            {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "192"}
        ]
    else:
        opts["format"] = "bestaudio[ext=m4a]/bestaudio[ext=mp3]/bestaudio"
    return opts, ffmpeg_exe

def _yt_cookies_options() -> dict:
    raw = os.environ.get("YTDLP_COOKIES_FILE", "").strip()
    if not raw:
        return {}
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = DATA_ROOT / path
    path = path.resolve()
    if not path.is_file() or not os.access(path, os.R_OK):
        raise RuntimeError("YTDLP_COOKIES_FILE must point to a readable Netscape-format cookies file.")
    return {"cookiefile": str(path)}

def _yt_download_error(exc: Exception) -> str:
    message = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", str(exc)).strip()
    normalized = message.casefold().replace("’", "'")
    if "sign in to confirm" in normalized and "not a bot" in normalized:
        if os.environ.get("YTDLP_COOKIES_FILE", "").strip():
            return "YouTube rejected the configured cookies file. Refresh the local Netscape-format export and try again."
        return ("YouTube requested sign-in verification. Export a Netscape-format cookies file locally and set "
                "YTDLP_COOKIES_FILE to its path. Keep the cookie file private and never share it.")
    return message or type(exc).__name__

def _download_track(url_or_query: str, as_search: bool = False) -> Path | None:
    if not YTDLP_OK: raise RuntimeError("yt-dlp is not installed.")
    opts, ffmpeg_exe = _yt_audio_options(str(MUSIC_ROOT / "%(title)s.%(ext)s"))
    target = f"ytsearch1:{url_or_query}" if as_search else url_or_query
    try:
        with _dl_lock:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(target, download=True)
                entry = (info.get("entries") or [info])[0]
                rd = (entry.get("requested_downloads") or [{}])[0]
                prepared = Path(ydl.prepare_filename(entry))
                fallback = prepared.with_suffix(".mp3") if ffmpeg_exe else prepared
                fp = rd.get("filepath") or str(fallback)
                p = Path(fp).resolve()
    except Exception as exc:
        raise RuntimeError(_yt_download_error(exc)) from exc
    return p if p.is_file() else None


@app.post("/api/online/download")
def api_online_download():
    body = request.get_json(silent=True) or {}
    url = (body.get("url") or "").strip()
    query = (body.get("query") or "").strip()
    if not url and not query: return jsonify({"error": "Missing URL"}), 400
    existing = _existing_path_for_title(body.get("title") or query)
    if existing:
        p = resolve(existing)
        if p.is_file():
            return jsonify({"success": True, "already": True, "message": "Already in your library.",
                            "path": existing, "track": _track_dict(p)})
    try:
        p = _download_track(url or query, as_search=not url)
        if not p:
            features.health_event("download_failed", {"source": "online", "query": query or url,
                                                      "error": "no file produced"}, ok=False)
            return jsonify({"error": "Download failed."}), 500
        scan_in_background()
        return jsonify({"success": True, "message": "Download complete.", "path": rel_of(p), "track": _track_dict(p)})
    except Exception as e:
        features.health_event("download_failed", {"source": "online", "query": query or url,
                                                  "error": str(e)[:200]}, ok=False)
        return jsonify({"error": str(e)}), 500


@app.post("/api/online/play")
def api_online_play():
    """Download a song that isn't in the library yet, then hand the player a streamable URL."""
    body = request.get_json(silent=True) or {}
    url = (body.get("url") or "").strip()
    query = (body.get("query") or "").strip()
    if not url and not query: return jsonify({"error": "Missing URL"}), 400
    existing = _existing_path_for_title(body.get("title") or query)
    if existing:
        p = resolve(existing)
        if p.is_file():
            return jsonify({"success": True, "already": True, "track": _track_dict(p)})
    try:
        p = _download_track(url or query, as_search=not url)
        if not p:
            features.health_event("download_failed", {"source": "online_play", "query": query or url,
                                                      "error": "no file produced"}, ok=False)
            return jsonify({"error": "Download failed."}), 500
        scan_in_background()
        track = _track_dict(p)
        _remember(query or body.get("q") or track.get("title", ""), track.get("title", ""))
        return jsonify({"success": True, "track": track})
    except Exception as e:
        features.health_event("download_failed", {"source": "online_play", "query": query or url,
                                                  "error": str(e)[:200]}, ok=False)
        return jsonify({"error": str(e)}), 500

# ---------------------------------------------------------------------------
# Spotify import  (creates a playlist with the SAME NAME as the Spotify one)
#
# spotdl keeps ONE process-wide SpotifyClient, so building a fresh Spotdl for every
# import raises "A spotify client has already been initialized". This reuses a single
# client, rebuilds it when it goes stale, and falls back to Spotify's public embed page
# plus plain yt-dlp downloads when spotdl cannot be used at all.
# ---------------------------------------------------------------------------
_jobs_lock = threading.Lock()
_jobs: dict[str, dict] = {}

_spotdl_lock = threading.RLock()
_spotdl_client = None
_spotify_job_lock = threading.Lock()      # one import at a time: spotdl is not re-entrant
_SPOTIFY_ID_RE = re.compile(r"spotify\.com/(?:intl-[a-z-]+/)?(playlist|album|track)/([A-Za-z0-9]+)")


def _reset_spotify_singleton() -> None:
    """Clear spotdl's global client so a new one can be created."""
    try:
        from spotdl.utils.spotify import SpotifyClient
        SpotifyClient._instance = None
        SpotifyClient._use_official_api = False
    except Exception:
        pass


def _new_spotdl():
    # simple_tui keeps spotdl off rich's single global live display, so a rebuilt client
    # cannot fail with "Only one live display may be active at once".
    return Spotdl(client_id=SPOTIFY_CLIENT_ID or None, client_secret=SPOTIFY_CLIENT_SECRET or None,
                  no_cache=True, headless=True,
                  downloader_settings={"output": str(MUSIC_ROOT / "{artists} - {title}"),
                                       "format": "mp3", "simple_tui": True,
                                       "scan_for_songs": False})


def _get_spotdl():
    """The one spotdl client for this process, rebuilt if it is stale."""
    global _spotdl_client
    with _spotdl_lock:
        if _spotdl_client is not None:
            return _spotdl_client
        try:
            _spotdl_client = _new_spotdl()
        except Exception as exc:
            if "already been initialized" not in str(exc).lower():
                raise
            _reset_spotify_singleton()
            _spotdl_client = _new_spotdl()
        return _spotdl_client


def _drop_spotdl() -> None:
    """Throw the shared client away so the next import builds a fresh one."""
    global _spotdl_client
    with _spotdl_lock:
        _spotdl_client = None
        _reset_spotify_singleton()


def _spotdl_search(url: str, timeout: int = 60) -> list:
    """spotdl's search is synchronous and can hang on a slow Spotify response, so run it
    on a worker thread and give up in time for the embed fallback to take over."""
    box: dict[str, object] = {}

    def run():
        try:
            box["songs"] = _get_spotdl().search([url]) or []
        except Exception as exc:  # noqa: BLE001 - reported to the caller below
            box["err"] = exc

    th = threading.Thread(target=run, daemon=True)
    th.start()
    th.join(timeout)
    if th.is_alive():
        raise TimeoutError("Spotify did not answer in time")
    if "err" in box:
        raise box["err"]  # type: ignore[misc]
    return box.get("songs") or []  # type: ignore[return-value]


def _spotify_playlist_name(url: str) -> str:
    """Public oEmbed title — spotdl does not always populate Song.list_name."""
    try:
        r = requests.get("https://open.spotify.com/oembed", params={"url": url},
                         headers={"User-Agent": "Musify/2.0"}, timeout=8)
        if r.ok:
            name = str((r.json() or {}).get("title") or "").strip()
            return name[:100]
    except Exception:
        pass
    return ""


def _spotify_embed(url: str) -> tuple[str, list[tuple[str, str]]]:
    """No-library fallback: the public embed page lists the playlist's tracks."""
    m = _SPOTIFY_ID_RE.search(url or "")
    if not m:
        return "", []
    kind, sid = m.group(1), m.group(2)
    try:
        r = requests.get(f"https://open.spotify.com/embed/{kind}/{sid}",
                         headers={"User-Agent": _UA}, timeout=12)
        if not r.ok:
            return "", []
        m2 = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', r.text, re.S)
        if not m2:
            return "", []
        data = json.loads(m2.group(1))
    except Exception as exc:
        print(f"[spotify] embed fallback failed: {exc}")
        return "", []
    ent = (((data.get("props") or {}).get("pageProps") or {}).get("state") or {}).get("data", {}).get("entity") or {}
    name = str(ent.get("name") or ent.get("title") or "").strip()[:100]
    tracks: list[tuple[str, str]] = []
    for item in ent.get("trackList") or ent.get("tracks") or []:
        title = str(item.get("title") or item.get("name") or "").strip()
        if not title:
            continue
        artists = item.get("subtitle") or item.get("artists") or ""
        if isinstance(artists, list):
            artists = ", ".join(str(a.get("name") if isinstance(a, dict) else a) for a in artists)
        artist = " ".join(str(artists).replace("\u00a0", " ").split("·")[0].split())
        tracks.append((title, artist))
    return name, tracks


def _update_job(job_id: str, **kwargs):
    with _jobs_lock:
        job = _jobs.get(job_id)
        if job: job.update(kwargs)


def _spotify_worker(job_id: str, url: str, uid: str):
    got_slot = False
    try:
        if not get_ffmpeg_executable():
            _update_job(job_id, status="error",
                        message="FFmpeg executable not found. Install FFmpeg or set FFMPEG_BINARY/FFMPEG_PATH."); return

        _update_job(job_id, status="running", message="Waiting for the current import…")
        got_slot = _spotify_job_lock.acquire(timeout=900)
        if not got_slot:
            _update_job(job_id, status="error",
                        message="Another import is still running — try again in a moment."); return

        _update_job(job_id, status="running", message="Fetching playlist…")
        playlist_name = _spotify_playlist_name(url)
        songs = None
        for attempt in (1, 2):
            if not SPOTDL_OK:
                break
            try:
                songs = _spotdl_search(url)
                break
            except Exception as exc:
                print(f"[spotify] spotdl search attempt {attempt} failed: {exc}")
                songs = None
                _drop_spotdl()

        items: list[tuple[str, str, object]] = []
        if songs:
            for s in songs:
                artist = (s.artists[0] if getattr(s, "artists", None) else "") or ""
                items.append((str(getattr(s, "name", "") or "").strip(), artist, s))
            playlist_name = (playlist_name
                             or next((getattr(s, "list_name", None) for s in songs
                                      if getattr(s, "list_name", None)), None)
                             or "Spotify import")
        else:
            _update_job(job_id, status="running",
                        message="spotdl unavailable — reading the public playlist page…")
            embed_name, embed_tracks = _spotify_embed(url)
            playlist_name = playlist_name or embed_name or "Spotify import"
            items = [(title, artist, None) for title, artist in embed_tracks]

        items = [i for i in items if i[0]]
        total = len(items)
        if total == 0:
            _update_job(job_id, status="error",
                        message="Could not read that playlist — check the link is public and try again.")
            return

        client = _spotdl_client if songs else None
        sigmap = _signature_paths()
        existing_sigs = set(sigmap)
        paths: list[str] = []
        done = skipped = got = 0

        for title, artist, song in items:
            sig1 = _normalize_str(f"{artist} - {title}" if artist else title)
            sig2 = _normalize_str(f"{title} - {artist}") if artist else ""
            dup_path = sigmap.get(sig1) or (sigmap.get(sig2) if sig2 else None)

            if sig1 in existing_sigs or (sig2 and sig2 in existing_sigs):
                if dup_path: paths.append(dup_path)
                skipped += 1; done += 1
                _update_job(job_id, status="running", done=done, total=total,
                            message=f"Skipped duplicate. {done}/{total}…")
                continue

            path = None
            if song is not None and client is not None:
                try:
                    result = client.download(song)
                    pth = result[1] if isinstance(result, tuple) and len(result) > 1 else None
                    if pth: path = rel_of(Path(pth).resolve())
                except Exception as exc:
                    print(f"[spotify] spotdl could not download {title}: {exc}")
                    if "already been initialized" in str(exc).lower():
                        _drop_spotdl(); client = _spotdl_client

            if not path:
                # Alternative downloader: the same yt-dlp search the app uses everywhere else.
                try:
                    p = _download_track(f"{artist} - {title}" if artist else title, as_search=True)
                    if p: path = rel_of(p)
                except Exception as exc:
                    print(f"[spotify] yt-dlp fallback failed for {title}: {exc}")

            if path:
                paths.append(path); got += 1
                existing_sigs.add(sig1)
                if sig2: existing_sigs.add(sig2)
            done += 1
            _update_job(job_id, status="running", done=done, total=total,
                        message=f"Downloading {done}/{total}…")

        playlist_id = features.add_to_playlist(uid, playlist_name, paths, "spotify")
        _update_job(job_id, status="done", done=done, total=total, playlist=playlist_name,
                    playlist_id=playlist_id,
                    message=(f'Done — {got} added, {skipped} already owned. Playlist "{playlist_name}" is ready.'
                             if got else f'Playlist "{playlist_name}" created, but nothing new could be downloaded.'))
        scan_in_background()
        _sort_wake.set()
    except Exception as exc:
        _update_job(job_id, status="error", message=str(exc) or exc.__class__.__name__)
        features.health_event("job_failed", {"job": job_id, "source": "spotify_import",
                                            "error": str(exc)[:200]}, ok=False)
    finally:
        if got_slot:
            _spotify_job_lock.release()


# ---------------------------------------------------------------------------
# Spotify song search (client-credentials Web API)
# ---------------------------------------------------------------------------
_spotify_token: dict = {"token": "", "exp": 0.0}
_spotify_token_lock = threading.Lock()


def _spotify_access_token() -> str | None:
    if not (SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET):
        return None
    with _spotify_token_lock:
        if _spotify_token["token"] and _spotify_token["exp"] > time.time() + 60:
            return _spotify_token["token"]
        try:
            r = requests.post("https://accounts.spotify.com/api/token",
                              data={"grant_type": "client_credentials"},
                              auth=(SPOTIFY_CLIENT_ID, SPOTIFY_CLIENT_SECRET), timeout=10)
            if not r.ok:
                print(f"[spotify] token request failed: {r.status_code}")
                return None
            d = r.json()
            _spotify_token["token"] = d.get("access_token") or ""
            _spotify_token["exp"] = time.time() + int(d.get("expires_in") or 3600)
            return _spotify_token["token"] or None
        except Exception as exc:
            print(f"[spotify] token error: {exc}")
            return None


def _spotify_track_results(query: str, limit: int = 8) -> list[dict]:
    token = _spotify_access_token()
    if not token:
        return []
    r = requests.get("https://api.spotify.com/v1/search",
                     params={"q": query, "type": "track", "limit": min(20, limit)},
                     headers={"Authorization": f"Bearer {token}"}, timeout=12)
    if r.status_code == 401:
        with _spotify_token_lock:
            _spotify_token["exp"] = 0.0
        token = _spotify_access_token()
        if token:
            r = requests.get("https://api.spotify.com/v1/search",
                             params={"q": query, "type": "track", "limit": min(20, limit)},
                             headers={"Authorization": f"Bearer {token}"}, timeout=12)
    if not r.ok:
        return []
    out = []
    for t in ((r.json().get("tracks") or {}).get("items") or []):
        if not t or not t.get("title") and not t.get("name"):
            continue
        title = str(t.get("name") or "")
        artists = ", ".join(a.get("name", "") for a in (t.get("artists") or []) if a.get("name"))
        images = (t.get("album") or {}).get("images") or []
        existing = _existing_path_for_title(title, artists.split(",")[0] if artists else "")
        out.append({"id": t.get("id"), "title": title, "artist": artists,
                    "album": (t.get("album") or {}).get("name") or "",
                    "duration": round((t.get("duration_ms") or 0) / 1000) or None,
                    "thumbnail": images[-1].get("url") if images else "",
                    "url": "", "query": f"{artists} {title}".strip(),
                    "artist_url": ((t.get("artists") or [{}])[0].get("external_urls") or {}).get("spotify") or "",
                    "downloaded": bool(existing), "downloaded_path": existing})
    return out


@app.get("/api/spotify/search")
def api_spotify_search():
    query = request.args.get("q", "").strip()
    if not query:
        return jsonify({"error": "Missing query"}), 400
    if not (SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET):
        return jsonify({"results": [], "enabled": False})
    try:
        results = _spotify_track_results(query)
        payload = {"results": results, "enabled": True}
        if not results:
            payload["message"] = ("Spotify returned no tracks. The Spotify app owner may need an "
                                  "active Premium subscription for Web API search.")
        return jsonify(payload)
    except Exception as exc:
        return jsonify({"results": [], "enabled": True, "error": str(exc)})


@app.post("/api/spotify/song")
def api_spotify_song():
    """Download one Spotify search hit (via yt-dlp) unless the library already has it."""
    body = request.get_json(silent=True) or {}
    title = str(body.get("title") or "").strip()
    artist = str(body.get("artist") or "").strip()
    if not title: return jsonify({"error": "Missing track"}), 400
    existing = _existing_path_for_title(title, artist.split(",")[0] if artist else "")
    if existing:
        p = resolve(existing)
        if p.is_file():
            return jsonify({"success": True, "already": True, "track": _track_dict(p)})
    if not YTDLP_OK: return jsonify({"error": "yt-dlp is not installed."}), 503
    try:
        p = _download_track(f"{artist} - {title}" if artist else title, as_search=True)
        if not p: return jsonify({"error": "Download failed."}), 500
        scan_in_background()
        track = _track_dict(p)
        _remember(f"{artist} {title}".strip(), track.get("title", ""))
        return jsonify({"success": True, "track": track})
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


@app.post("/api/spotify/download")
def api_spotify_download():
    url = ((request.get_json(silent=True) or {}).get("url") or "").strip()
    if not url or "open.spotify.com" not in url: return jsonify({"error": "Invalid URL"}), 400
    if not YTDLP_OK: return jsonify({"error": "yt-dlp is not installed."}), 503
    job_id = uuid.uuid4().hex
    with _jobs_lock: _jobs[job_id] = {"status": "queued", "done": 0, "total": 0, "message": "Queued…"}
    threading.Thread(target=_spotify_worker, args=(job_id, url, features.current_uid()), daemon=True).start()
    return jsonify({"job_id": job_id})

@app.get("/api/spotify/status")
def api_spotify_status():
    with _jobs_lock:
        job = _jobs.get(request.args.get("job_id", ""))
        if not job: return jsonify({"error": "Unknown job"}), 404
        return jsonify(dict(job))

# ---------------------------------------------------------------------------
# Static images
# ---------------------------------------------------------------------------
@app.route("/<path:filename>")
def serve_static(filename):
    if ".." in filename or filename.startswith("/") or filename.startswith("api/"): abort(404)
    if filename.lower().endswith((".webp", ".png", ".jpg", ".jpeg", ".svg", ".ico", ".css", ".js", ".woff", ".woff2", ".ttf")):
        file_path = ROOT_DIR / filename
        if not file_path.is_file():
            file_path = ROOT_DIR / "dist" / filename
        if file_path.is_file(): return send_file(file_path)
    abort(404)

# ---------------------------------------------------------------------------
# Account, playlist and recommendation routes
# ---------------------------------------------------------------------------
if __package__:
    from . import features  # noqa: E402
else:
    from backend import features  # noqa: E402
features.init(sys.modules[__name__])

if __name__ == "__main__":
    print(f"Music root : {MUSIC_ROOT}")
    migrate_into_music_root()
    scan_in_background()
    print(f"AI keys    : {len(GROQ_API_KEYS)} Groq, {len(GOOGLE_API_KEYS)} Google, {len(OPENROUTER_API_KEYS)} OpenRouter"
          if ALL_KEYS else "! No AI keys set — unsorted files stay in 'Unsorted'.")
    print("Auth       : username/password accounts for saving songs; guest listening is available")
    print(f"FFmpeg     : {get_ffmpeg_executable() or 'not found; keeping downloaded source audio format'}")
    print("Trending   : auto-downloads top music every "
          f"{features.TRENDING_INTERVAL // 3600}h into the library"
          if YTDLP_OK else "Trending   : disabled (needs yt-dlp)")
    print(f"Listening  : http://{HOST}:{PORT}/\n")
    app.run(host=HOST, port=PORT, debug=DEBUG, threaded=True)