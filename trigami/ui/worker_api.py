"""GUI routes for "Use Trigami as a worker" (ARCHITECTURE 1.27). The settings window is the only
place (besides `trigami worker`) that writes worker.json. Turning the worker on is a human act from
this computer's own window. Nothing here can change a safety setting."""

from __future__ import annotations

from ..mcpserver import settings as ws
from ..mcpserver.setup_text import snippets
from .mcp_api import _audit, _local_only
from .store import ApiError

EDITABLE = ("enabled", "callers", "approval", "allow_cloud_models", "allow_braveheart", "allow_browse", "browse_extension", "browse_extension_sites", "refuse_when_app_open",
            "max_steps_cap", "max_minutes",
            "default_project", "default_model", "projects")


def get_worker(app, req):
    try:
        cur = ws.load(app.home)
        problem = ""
    except ws.WorkerSettingsError as exc:
        cur, problem = ws.WorkerSettings(), str(exc)
    return 200, {"settings": cur.to_dict(), "problem": problem,
                 "projects": [{"id": p["id"], "name": p["name"]} for p in app.projects.all()],
                 "clients": snippets(), "known_callers": list(ws.DEFAULT_CALLERS)}


def put_worker(app, req, body):
    if not isinstance(body, dict):
        raise ApiError(400, "settings must be an object")
    extra = set(body) - set(EDITABLE) - {"confirmed"}
    if extra:
        raise ApiError(400, f"cannot change {sorted(extra)}")
    patch = {k: body[k] for k in EDITABLE if k in body}
    _local_only(app, "worker", {k: v for k, v in patch.items() if k != "projects"})
    loosens = (patch.get("enabled") is True or patch.get("allow_cloud_models") is True
               or patch.get("allow_braveheart") is True or patch.get("allow_browse") is True or patch.get("browse_extension") is True
               or bool(patch.get("browse_extension_sites"))
               or "*" in (patch.get("callers") or []))
    if loosens and body.get("confirmed") is not True:
        raise ApiError(400, "this change needs confirmed: true")
    try:
        if "browse_extension" in patch:  # build 51: the worker may browse in the person's own browser only with its own key
            from .. import extbridge
            if patch["browse_extension"] is True:
                if not extbridge.worker_key_make(app.home):
                    raise ApiError(409, extbridge.NO_SECRET_STORE)
            elif patch["browse_extension"] is False:
                extbridge.worker_key_delete(app.home)
        new = ws.update(app.home, patch)
    except ws.WorkerSettingsError as exc:
        raise ApiError(400, str(exc)) from None
    except OSError:
        raise ApiError(500, "Trigami could not save the worker settings.") from None
    _audit(app, "worker_settings", {k: (v if k != "projects" else len(v)) for k, v in patch.items()},
           confirmed=body.get("confirmed") is True)
    return 200, {"settings": new.to_dict()}
