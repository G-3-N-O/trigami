"""Routes for build 69 item 82 (New project, the once-only offer), item 86 (the folder box) and item 85 (Force stop).

Loaded by the plug-in route loader: `ROUTES = [(method, path_regex, handler[, flags])]`. A route without "remote_ok" in its flags
is local-only; "takes_name" passes the first regex group as a third argument. The handlers take `(app, req)` like every other
API handler.

  POST /api/projects/new            {"name", "use_existing"?}  -> a project made from just a name (folder under the default place)
  POST /api/projects/nudge          {"task", "first_message"?, "project"?}  -> the once-only "Start this as its own project?" offer
  POST /api/projects/check-path     {"path"}                   -> check a pasted folder path (quotes, ~, %VAR% and file:// are fine)
  GET  /api/folder-dialog/timing                               -> where the time went the last time the folder dialog was opened
  POST /api/cancel/force                                       -> "Force stop": end what the run started and free the app now
  GET  /api/cancel/status                                      -> {running, stopping, can_force}
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from urllib.parse import unquote

from . import projects as _projects
from .projects_new import default_projects_base, new_app_offer, plan_new_project
from .store import ApiError

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def _body(req) -> dict:
    if not isinstance(req.body, dict):
        raise ApiError(400, "body must be a JSON object")
    return req.body


# ---- New project -------------------------------------------------------------------------------
def post_new_project(app, req):
    """A project from only a name. The folder is made under the default place (`default_projects_base`) and never overwrites
    anything: a folder with that name that already exists is offered ("Use that folder as the project?") and used only when the
    page asks again with use_existing: true."""
    from . import api
    b = _body(req)
    base = default_projects_base()
    plan = plan_new_project(b.get("name"), base)
    if plan["problem"]:
        raise ApiError(400, plan["problem"])
    name, folder = plan["name"], Path(plan["path"])
    taken = app.projects.find_path(str(folder))
    if taken:
        raise ApiError(400, f'There is already a project for that folder ("{taken["name"]}"). Pick another name.')
    created_here = False
    if not plan["exists"]:
        try:
            base.mkdir(parents=True, exist_ok=True)
        except OSError:
            raise ApiError(400, f"Trigami could not make the folder {folder}. Check that the place is not read-only.") from None
        try:
            folder.mkdir()
            created_here = True
        except FileExistsError:
            plan["exists"] = True  # made by someone between the check and now: treat it like any existing folder
        except OSError:
            raise ApiError(400, f"Trigami could not make the folder {folder}. Check that the place is not read-only.") from None
    if plan["exists"] and b.get("use_existing") is not True:
        return 200, {"ok": False, "exists": True, "name": name, "path": str(folder),
                     "message": f'A folder named "{name}" already exists in {base}. Use that folder as the project? '
                                "Nothing in it is changed."}
    try:
        status, out = api.post_projects(app, api.Request("POST", "/api/projects", {}, {"name": name, "path": str(folder)}))
    except ApiError:
        if created_here:
            try:
                folder.rmdir()  # our own empty folder: not left behind by a project that could not be made
            except OSError:
                pass
        raise
    out = dict(out)
    out["created"] = created_here
    out["path"] = str(folder)
    return status, out


# ---- the once-only offer ------------------------------------------------------------------------------
def post_nudge(app, req):
    """Is this task a new app in a project that already holds other apps? At most once per project, ever: the first answer that
    says yes is remembered in projects.json, and every later call for that project says no. A plain rule, no model call.
    Body: {"task", "first_message"?: true, "project"?: id (default: the active project)}."""
    b = _body(req)
    pid = b.get("project") if isinstance(b.get("project"), str) and b.get("project") else app.projects.active_id()
    proj = app.projects.get(pid) if pid else None
    if proj is None:
        raise ApiError(404, "unknown project")
    if proj.get("new_app_offered"):
        return 200, {"offer": False}
    offer = new_app_offer(proj["path"], b.get("task"), first_message=b.get("first_message", True) is not False)
    if offer is None or not app.projects.claim_new_app_offer(pid):
        return 200, {"offer": False}
    return 200, {"offer": True, "project": pid, **offer}


# ---- a pasted folder path -------------------------------------------------------------------------------
def clean_pasted_path(raw: object) -> tuple[str, str]:
    """(a plain path, '') or ('', a plain reason). Takes what people paste: quotes around it, file:/// links, ~ and %VAR%,
    a trailing slash."""
    if not isinstance(raw, str) or not raw.strip():
        return "", "Paste the folder's full path first."
    text = raw.strip()
    if len(text) > 1000 or _CONTROL.search(text):
        return "", "That does not look like a folder path."
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1].strip()
    if text.lower().startswith("file:"):
        text = unquote(re.sub(r"^file:/{2,3}", "", text, flags=re.IGNORECASE))
        if os.name != "nt" and not text.startswith("/"):
            text = "/" + text
    text = os.path.expanduser(os.path.expandvars(text))
    if not text:
        return "", "Paste the folder's full path first."
    if len(text) > 3 and text.endswith(("\\", "/")):
        text = text.rstrip("\\/") or text
    return text, ""


def post_check_path(app, req):
    """Check a folder path the person pasted, with no dialog and no wait on a dead network drive (a disconnected share costs at
    most a second or two and is then reported as not reachable). The same folder checks as a chosen folder, plus whether it is
    already a project."""
    from .launch import _drive_kind, _exists_quickly
    path_s, problem = clean_pasted_path(_body(req).get("path"))
    out = {"ok": False, "problem": problem, "path": "", "name": "", "exists": False, "network": False, "already_project": None}
    if problem:
        return 200, out
    if not Path(path_s).is_absolute():
        out["problem"] = "Use the full path of the folder, starting from a drive letter or a slash."
        return 200, out
    try:
        kind = _drive_kind(path_s)
    except Exception:
        kind = "unknown"
    out["network"] = kind == "network"
    if kind != "local" and not _exists_quickly(path_s, 2.0):
        out["problem"] = ("That folder is on a network drive that did not answer. Check that it is connected, or pick a folder on this computer."
                          if kind == "network" else "That folder does not exist or cannot be reached.")
        return 200, out
    p, why = _projects.check_folder(path_s, app.home, app.registry_path())
    out["exists"] = p is not None or Path(path_s).is_dir()
    if p is None:
        out["problem"] = why if out["exists"] else "That folder does not exist. Check the spelling, or use New project to make one."
        return 200, out
    out.update(ok=True, problem="", path=str(p), name=p.name)
    other = app.projects.find_path(str(p))
    if other:
        out["already_project"] = {"id": other["id"], "name": other["name"]}
    return 200, out


# ---- the folder dialog's timing ---------------------------------------------------------------------------
def get_dialog_timing(app, req):
    """Where the time went the last time "Browse" opened the app window's folder dialog: `prepare_ms` (choosing the start folder, all
    of Trigami's own work) and `dialog_ms` (from asking the operating system for the dialog until the person answered it, so it
    includes the person)."""
    pick = getattr(app, "pick_folder", None)
    timing = getattr(pick, "last_timing", None)
    return 200, {"native": callable(pick) and timing is not None, "timing": dict(timing) if isinstance(timing, dict) else {}}


# ---- Cancel and Force stop -----------------------------------------------------------------------------------
def post_force_stop(app, req):
    """The second press of Cancel. Ends what the run started (a command, a model program), frees the app and says so in the chat."""
    return 200, app.runner.force_stop()


def get_cancel_status(app, req):
    return 200, app.runner.stop_status()


ROUTES = [
    ("POST", r"/api/projects/new", post_new_project, ("remote_ok",)),
    ("POST", r"/api/projects/nudge", post_nudge, ("remote_ok",)),
    ("POST", r"/api/projects/check-path", post_check_path, ("remote_ok",)),
    ("GET", r"/api/folder-dialog/timing", get_dialog_timing, ()),
    ("POST", r"/api/cancel/force", post_force_stop, ("remote_ok",)),
    ("GET", r"/api/cancel/status", get_cancel_status, ("remote_ok",)),
]

__all__ = ["ROUTES"]
