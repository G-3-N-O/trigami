"""Routes for build 69 package A11: asking for help before giving up. A plug-in module (loaded by the route loader in api.py).

  GET /api/help/run?run=<id> every time this run looked in Wisdom, searched the web or asked the fallback model (or skipped a step, with the
                             reason): {run, rows: [{when, kind, why, asked, said, outcome, next_step_ok}], line, tried, counts}.
                             Read only, short scrubbed lines only; `remote_ok` (a phone may read it, still token-gated and behind the Pro gate).
  GET /api/help/settings     {settings: {no_progress_minutes, second_look, web_search_when_stuck, finish_check, finish_check_steps,
                             second_look_full}, defaults, limits, fallback_set_up, fallback_name} (this computer's own screen only)
  PUT /api/help/settings     any of the six settings; answers like the GET (this computer's own screen only)

The settings live in <home>/run_tuning.json, not in fallback.json (a key fallback.json does not know would read as "fallback off" after a
rollback to 1.12.3). The Settings screen shows: a number box "Ask for help when nothing moves for ... minutes", a switch "Search the web by
myself when stuck" (on), and a switch "Second look by the fallback model before I say done" (off; it sends the fallback a short summary).
Build 74 adds: `finish_check` (on: each stated requirement is matched to evidence before "done"), `finish_check_steps` (15; limits 5 to 60: the
most model calls the one fix round may use) and `second_look_full` (off: the fallback gets the request, the requirement list and the
changed files' diff, scrubbed, up to 8,000 characters; it replaces the short second look for that run).
"""

from __future__ import annotations

import re

from .. import helplog
from .. import run_tuning as T
from .store import ApiError

_RUN = re.compile(r"[A-Za-z0-9_-]{1,64}")


def get_help(app, req):
    run = str((getattr(req, "query", None) or {}).get("run", "") or "")
    if not _RUN.fullmatch(run):
        raise ApiError(400, "run must be a run id")
    name = _fallback_name(app)
    rs = helplog.rows(app.home, run)
    return 200, {"run": run, "rows": rs, "line": helplog.card_line(rs, name), "tried": helplog.tried_lines(rs, name), "counts": helplog.counts(rs)}


def _fallback_name(app) -> str:
    try:
        from ..fallback import load_config
        return load_config(app.home).model
    except Exception:
        return ""


def _view(app) -> dict:
    cfg = T.load(app.home)
    return {"settings": cfg.to_dict(), "defaults": T.RunTuning().to_dict(),
            "limits": {"no_progress_minutes": [T.MIN_NO_PROGRESS_SECONDS / 60, T.MAX_NO_PROGRESS_SECONDS / 60],
                       "finish_check_steps": [T.MIN_FINISH_CHECK_STEPS, T.MAX_FINISH_CHECK_STEPS]},
            "fallback_set_up": bool(_fallback_name(app)), "fallback_name": _fallback_name(app)}


def get_settings(app, req):
    return 200, _view(app)


def put_settings(app, req):
    body = req.body if isinstance(req.body, dict) else {}
    try:
        cfg = T.RunTuning.from_dict({**T.load(app.home).to_dict(), **body})
        T.save(app.home, cfg)
    except ValueError as exc:
        raise ApiError(400, str(exc)) from None
    except OSError:
        raise ApiError(500, "Could not save the setting.")
    try:
        app.bus.publish("settings_changed", {"section": "help"})
    except Exception:
        pass
    return 200, _view(app)


ROUTES = [
    ("GET", r"/api/help/run", get_help, ("remote_ok",)),
    ("GET", r"/api/help/settings", get_settings),
    ("PUT", r"/api/help/settings", put_settings),
]
