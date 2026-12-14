"""
discord_rpc.py — optional Discord Rich Presence for Musify.

The application ID can be supplied either as DISCORD_CLIENT_ID in .env or from
Musify Settings (stored in the local database). The supervisor keeps retrying,
so starting Discord after Musify still connects.

Nothing breaks when it is not configured — Musify just reports that presence is off.
"""
from __future__ import annotations

import os
import threading
import time

from . import db

STATUS: dict = {"enabled": False, "connected": False, "error": "", "client_id": "", "title": ""}
_lock = threading.Lock()


def configured_id() -> str:
    env = (os.environ.get("DISCORD_CLIENT_ID") or "").strip()
    if env:
        return env
    try:
        return str(db.kv_get("discord_client_id", "") or "").strip()
    except Exception:
        return ""


def set_client_id(client_id: str) -> None:
    client_id = (client_id or "").strip()
    if client_id:
        db.kv_set("discord_client_id", client_id)
    else:
        db.run("DELETE FROM kv WHERE key='discord_client_id'")


def status() -> dict:
    with _lock:
        return dict(STATUS)


def _set(**fields) -> None:
    with _lock:
        STATUS.update(fields)


def start(now_playing) -> bool:
    """Supervisor thread: (re)connects whenever a client id is available."""

    def loop():
        rpc = None
        active = None
        last_title = ""
        last_artist = ""
        while True:
            client_id = configured_id()
            if not client_id:
                if rpc is not None:
                    try: rpc.close()
                    except Exception: pass
                    rpc = None; active = None
                _set(enabled=False, connected=False, client_id="", title="",
                     error="Add a Discord application ID in Settings to turn on Rich Presence.")
                time.sleep(8)
                continue

            if rpc is None or active != client_id:
                if rpc is not None:
                    try: rpc.close()
                    except Exception: pass
                    rpc = None
                try:
                    from pypresence import Presence
                except ImportError:
                    _set(enabled=True, connected=False, client_id=client_id,
                         error="pypresence is not installed. Run: pip install pypresence")
                    time.sleep(20)
                    continue
                try:
                    rpc = Presence(client_id)
                    rpc.connect()
                    active = client_id
                    _set(enabled=True, connected=True, client_id=client_id, error="", title="")
                    print("Discord RPC: connected.")
                except Exception as e:
                    rpc = None
                    _set(enabled=True, connected=False, client_id=client_id,
                         error=f"Could not reach Discord — is the desktop app running? ({e})")
                    time.sleep(10)
                    continue

            try:
                cur = now_playing() or {}
                title = (cur.get("title") or "").strip()
                artist = (cur.get("artist") or "").strip()
                at = float(cur.get("at") or 0)
                fresh = at and (time.time() - at) < 6 * 3600
                if title and fresh:
                    if title != last_title or artist != last_artist:
                        last_title, last_artist = title, artist
                        rpc.update(
                            details=title[:128],
                            state=(f"by {artist}" if artist else "Musify")[:128],
                            start=int(at) if at else int(time.time()),
                            large_text="Musify",
                        )
                        _set(connected=True, error="", title=title)
                elif last_title:
                    last_title = last_artist = ""
                    rpc.clear()
                    _set(title="")
            except Exception as e:
                _set(connected=False, error=f"Presence update failed: {e}")
                try: rpc.close()
                except Exception: pass
                rpc = None; active = None
            time.sleep(3)

    threading.Thread(target=loop, daemon=True).start()
    return True
