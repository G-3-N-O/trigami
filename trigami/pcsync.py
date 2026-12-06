"""PC sync (Trigami Pro): skills, lessons, global Memory notes and a few harmless settings kept the same on a person's Pro PCs
through a folder they already sync (OneDrive, Dropbox or a network share). No server, no account.

This is the public shim. The engine is the private package's `trigami_pro.pcsync`; without it, or without a Pro key that allows
`pc_sync`, every call answers with a plain sentence and changes nothing (never a traceback). Everything that arrives from another PC
waits for the person's OK on this PC, and approvals, safety settings, Braveheart, the license, secrets and the audit log never sync.

API (used by the Settings screen and by `trigami.afterrun` at start and after each run):
  status(home) -> dict     {"pro", "on", "folder", "sync_folder", "pc_id", "last_sync", "last_result", "text"}
  set_folder(home, path)   turn on with a folder ("" turns it off) -> {"ok", "text"}
  sync_now(home)           one sync, never raises -> {"ok", "text", counts...}
  disable(home)            turn off; nothing is deleted -> {"ok", "text"}
The folder and this PC's id live in `<home>/pcsync/state.json` (config.toml refuses unknown keys), so read them through `status`.
"""

from __future__ import annotations

from pathlib import Path

from . import pro_hook

FEATURE = "pc_sync"
PRO_ONLY = "PC sync is a Pro feature. See Settings > About."


def _engine():
    """(engine module, "") when PC sync may run here, else (None, a sentence saying why not)."""
    m = pro_hook.module("pcsync")
    if m is None:
        return None, PRO_ONLY
    try:
        from . import licensing
        if not licensing.allows(FEATURE):
            return None, licensing.why_not(FEATURE) or PRO_ONLY
    except Exception:
        return None, PRO_ONLY
    return m, ""


def _free(why: str, **extra) -> dict:
    return {"ok": False, "pro": False, "on": False, "text": why, **extra}


def status(home) -> dict:
    m, why = _engine()
    if m is None:
        return _free(why, folder="", sync_folder="", pc_id="", last_sync=0.0, last_result={})
    try:
        out = dict(m.status(Path(home)))
        out.setdefault("ok", True)
        return out
    except Exception:
        return {"ok": False, "pro": True, "on": False, "folder": "", "sync_folder": "", "pc_id": "", "last_sync": 0.0,
                "last_result": {}, "text": "PC sync could not read its settings."}


def set_folder(home, path) -> dict:
    m, why = _engine()
    if m is None:
        return _free(why)
    try:
        return m.set_folder(Path(home), path)
    except Exception:
        return {"ok": False, "text": "That folder could not be set up for PC sync."}


def sync_now(home) -> dict:
    """One sync. Cheap and silent when PC sync is off or this is the Free edition. Never raises."""
    m, why = _engine()
    if m is None:
        return _free(why)
    try:
        return m.sync_now(Path(home))
    except Exception:
        return {"ok": False, "text": "PC sync did not finish."}


def disable(home) -> dict:
    m, why = _engine()
    if m is None:
        return _free(why)
    try:
        return m.disable(Path(home))
    except Exception:
        return {"ok": False, "text": "PC sync could not be turned off."}
