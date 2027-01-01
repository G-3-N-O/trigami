"""JSON API handlers (docs/GUI_API.md). Each handler takes (app, req) and returns either
(status, object) for JSON or a Raw for other content. Nothing here talks to a model except
POST /api/models/<name>/test, and only after the user confirmed."""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from urllib.parse import unquote, urlsplit

from ..cli import clean
from ..config import audit_log_path, project_key
from ..providers import ProviderError, make_provider
from ..registry import default_registry_path
from ..tuning import is_hosted, is_local_host
from ..privacy import clean_words
from .broker import ConflictError
from .lock import focus_answer
from .state import check_phrase
from . import chats as _chats
from . import localaccess
from . import projects as _projects
from . import eyes_api as _eyes
from . import models_api as _models
from . import mainmodel as _mainmodel
from .. import pluginlog as _pluginlog
from . import wake_api as _wake_api
from . import sandbox_net_api as _sbxnet
from . import adminhelper_api as _adminhelper
from . import toolfolders_api as _toolfolders
from . import fallback_api as _fallback
from . import usage_api as _usage
from . import mcp_api as _mcp
from .mcp_api import _local_only
from . import memory_api as _memory
from . import phone_api as _phone
from . import ext_api as _extb
from . import notify_api as _notify
from . import console_api as _console
from . import safety_api as _safety
from . import autostart_api as _autostart
from . import extensions_api as _ext
from . import license_api as _license
from . import score_api as _score
from . import setup_api as _setup
from . import remote_api as _remote
from . import wisdom_api as _wisdom
from . import skills_api as _skills
from . import tripwire_api as _tripwire
from . import update_api as _update
from . import share_api as _share
from . import worker_api as _worker
from .store import (
    LEVELS_KEY, ApiError, audit_tail, check_advanced, check_ui, clean_entry, effective_roots, list_folder, policy_view,
    read_raw_registry, save_policy, valid_model_name, write_registry,
)


@dataclass
class Request:
    method: str
    path: str
    query: dict = field(default_factory=dict)
    body: object = None


@dataclass
class Raw:
    status: int
    data: bytes
    ctype: str
    extra: dict = field(default_factory=dict)  # extra response headers (build 65: a skill's zip download)
    stream: object = None                      # build 76: an iterator of the bytes after `data`, sent in chunks (a big download)
    length: int = 0                            # build 76: the whole size (data + stream) for Content-Length when `stream` is set
    close: object = None                       # build 76: called once the response is over (sent, failed or never started): closes the open file behind `stream`


def _body(req: Request) -> dict:
    if not isinstance(req.body, dict):
        raise ApiError(400, "body must be a JSON object")
    return req.body


def _outcomes(app, body=None, *, settings_only=False):
    from .. import outcomes
    from .localaccess import physically_remote
    if physically_remote(app):
        raise ApiError(403, "Review runs on the computer running Trigami.")
    try:
        if body is not None:
            outcomes.change(app.home, body)
            return 200, {"ok": True}
        if settings_only:
            return 200, outcomes.settings(app.home)
        reg, _, _path = app.registry()
        return 200, outcomes.review(app.home, reg.values())
    except ValueError:
        raise ApiError(400, "Check the review selection and refresh.") from None
    except Exception:
        raise ApiError(503, "Local review is unavailable.") from None


def _ext_names(app) -> dict:
    try:
        return {k: v.get("name", "") for k, v in _extb.hub(app).store.browsers().items()}
    except Exception:
        return {}


def _changed(app, section: str) -> None:
    app.bus.publish("settings_changed", {"section": section})


# ---- state and runs ---------------------------------------------------------------------
def get_state(app, req):
    snap = app.snapshot()
    if isinstance(snap, dict):
        if "windows_admin" in snap:
            snap["windows_admin"]["local"] = not localaccess.physically_remote(app)
        # build 74 (item 143): the page's first state call carries this computer's name, so the "not answering" banner can name it
        # before Settings was ever opened.
        try:
            import socket
            snap = dict(snap, computer_name=socket.gethostname()[:60])
        except OSError:
            pass
    return 200, snap


def _use_named_project(app, named) -> None:
    """Make the project a caller named (id or name) the one this run uses. Nothing named: the active project stays.
    Named but not found, not unique, or not usable: an error, so the run never starts in some other project."""
    if named is None:
        return
    if not isinstance(named, str) or not named.strip():
        raise ApiError(400, "project must be the id or name of a project that is set up in Trigami")
    want = named.strip()
    proj = app.projects.get(want)
    if proj is None:
        hits = [p for p in app.projects.all() if str(p.get("name", "")).lower() == want.lower()]
        if len(hits) > 1:
            raise ApiError(400, f"More than one project is named \"{clean(want)[:60]}\". Use its id.")
        proj = hits[0] if hits else None
    if proj is None:
        raise ApiError(404, f"No project named \"{clean(want)[:60]}\". Add it first (POST /api/projects), then run.")
    if proj["id"] != app.projects.active_id():
        app.activate(proj["id"])  # 400 for an unusable folder, 409 while a run is active


def post_compact(app, req):
    return 200, app.runner.request_compact()


def post_run(app, req):
    b = _body(req)
    task = b.get("task")
    if app.runner.answer_checkin(task):  # a job is waiting between milestones: this message answers it (also an empty one)
        return 200, {"checkin": True}
    if not isinstance(task, str) or not task.strip():
        raise ApiError(400, "task must be a non-empty string")
    if task.strip().lower() == "/compact":  # build 61: a command, never a task for the model (also while a run works)
        return 200, app.runner.request_compact()
    if b.get("hint") is True:  # build 61 (9a): a hint to the working run; it does not stop or queue anything
        return 200, app.runner.send_hint(task)
    _models.check_costly(app, b.get("model"), b.get("confirm"))  # a sign-in or backup model for one run: this screen only, with a confirm
    app.runner.wait_if_stopping()  # a canceled run may still be ending: give it a moment before saying 409
    if b.get("queue") is True and (app.run_id is not None or app.pending_resume):  # build 60: wait for the run to end
        if b.get("attachments"):
            raise ApiError(400, "A message with pictures cannot wait in the queue. Send it when the run ends.")
        return 200, {"queued": app.runner.queue_add(task, b.get("model"), origin=_request_origin(app))}
    if app.run_id is not None:
        raise ApiError(409, app.runner.STOPPING_WORDS if app.runner.stopping else "a run is already active")
    _use_named_project(app, b.get("project"))  # a project that was named but cannot be used is an error, never "the active one"
    words = task.strip().split(None, 1)
    if words[0].lower() == "/job":  # "/job <goal>" starts a job (build 27): the goal is the rest of the text
        if len(words) < 2:
            raise ApiError(400, "write the goal after /job, for example: /job build a small note-taking app")
        app.runner.start_job(words[1], b.get("model"))
        return 200, {"job": True}
    from .. import attachments as _att
    pics: list = []
    if b.get("attachments"):
        try:
            pics = _att.clean_paths(app.workspace, b.get("attachments"))
        except _att.AttachmentError as exc:
            raise ApiError(exc.status, exc.message) from None
    _mainmodel.sync_saved(app)  # build 69: the main model is one saved setting shared by every copy
    model = _models.model_for_run(app, b.get("model"))  # the request, else the chat pin, else the project pin
    need = _models.check_run_pictures(app, model, pics) if pics else None
    if need is not None:  # no model can read pictures: a friendly card, nothing starts, the text stays in the box
        return 200, {"ok": False, "needs_vision": need}
    if pics:
        task = task.rstrip() + "".join(f"\n[picture: {p}]" for p in pics)
    context = app.chats.context()  # earlier turns of a chat that was reopened or continued
    prev = app.chats.begin(task)
    try:
        run_id = app.runner.start(task, model, b.get("max_steps"),
                                  b.get("tools_off"), stream=b.get("stream", False), context=context,
                                  attachments=pics, time_limit_s=b.get("time_limit_s"), origin=_request_origin(app),
                                  spec_check=b.get("spec_check"))
    except ApiError:
        app.chats.restore(prev)
        raise
    return 200, {"run": run_id}


def _request_origin(app) -> str:
    """Build 69 (D4): "remote_ui" when this request came from a phone or another browser, "ui" at this computer's own screen."""
    try:
        from . import localaccess
        return "remote_ui" if localaccess.physically_remote(app) else "ui"
    except Exception:  # noqa: BLE001
        return "remote_ui"  # could not tell: not the screen


def start_queued(app, item: dict, origin: str | None = None) -> str:
    """Start one waiting message as an ordinary chat message (the same steps as post_run, without pictures)."""
    task = item["task"]
    origin = origin or item.get("origin") or "remote_ui"  # an item that names no origin is not known to be the screen's
    model = _models.model_for_run(app, item.get("model"))
    context = app.chats.context()
    prev = app.chats.begin(task)
    try:
        return app.runner.start(task, model, None, None, stream=True, context=context, origin=origin)
    except ApiError:
        app.chats.restore(prev)
        raise


def post_queue_edit(app, req):
    b = _body(req)
    app.runner.queue_edit(str(b.get("id") or ""), b.get("task") if isinstance(b.get("task"), str) else "", _request_origin(app))
    return 200, {"ok": True}


def post_queue_remove(app, req):
    app.runner.queue_remove(str(_body(req).get("id") or ""))
    return 200, {"ok": True}


def post_queue_send_now(app, req):
    """Stop and send now: cancel the current run, then start the first waiting message."""
    runner = app.runner
    if not runner.queue_view():
        raise ApiError(409, "nothing is waiting")
    runner.cancel()
    if not runner.wait_idle(runner.CANCEL_WAIT_S):
        runner.force_end()
    runner.wait_idle(runner.START_RETRY_S)
    started = runner.queue_start_next(lambda item: start_queued(app, item))
    return 200, {"ok": True, "started": started}


def post_cancel(app, req):
    app.runner.cancel()
    # Not back until the run thread is really finished (up to 15 s), so the next run does not meet a 409.
    idle = app.runner.wait_idle(app.runner.CANCEL_WAIT_S)
    forced = False
    if not idle:  # the run ignored the cancel (stuck in a call): end it here so Stop always works
        forced = app.runner.force_end()
        idle = app.run_id is None
    return 200, ({"ok": True, "idle": idle, "forced": True} if forced else {"ok": True, "idle": idle})


def get_job(app, req):
    """The job of the active project (from .trigami/JOB.json), or {} when there is none."""
    return 200, app.runner.job_snapshot()


def post_job_start(app, req):
    b = _body(req)
    _models.check_costly(app, b.get("model"), b.get("confirm"))
    return 200, app.runner.start_job(b.get("goal"), b.get("model"), **({"team": b["team"]} if "team" in b else {}))


def get_job_team(app, req):
    return 200, app.runner.team_choices()


def post_job_team_forget(app, req):
    return 200, app.runner.forget_team()


def post_job_stop(app, req):
    return 200, app.runner.stop_job()


def post_job_resume(app, req):
    return 200, app.runner.resume_job()


def post_confirm(app, req):
    b = _body(req)
    cid, approved, choice = b.get("id"), b.get("approved"), b.get("choice")
    if choice is not None and (not isinstance(choice, str) or len(choice) > 40):
        raise ApiError(400, "choice must be a short string")
    if choice is not None and approved is None:
        approved = True  # a choice card is answered by its button alone
    if not isinstance(cid, str) or not isinstance(approved, bool):
        raise ApiError(400, "id must be a string and approved true or false")
    text, skip = b.get("text"), b.get("skip_chat")
    if (text is not None and not isinstance(text, str)) or (skip is not None and not isinstance(skip, bool)):
        raise ApiError(400, "text must be a string and skip_chat true or false")
    remember, allow_all = b.get("remember_rule", False), b.get("allow_all_run", False)
    if not isinstance(remember, bool) or not isinstance(allow_all, bool):
        raise ApiError(400, "remember_rule and allow_all_run must be true or false")
    try:
        with app.broker._lock:
            pend = app.broker._pending.get(cid)
            rule = str(pend.payload.get("rule") or "") if pend is not None else ""
    except Exception:
        rule = "?"  # fail closed: a card whose rule cannot be read is treated as a locked one
    if rule in ("vault.fill", "vault.after", "?"):
        from . import localaccess  # a saved-login card is answered at this computer's own screen (a Telegram answer arrives with by == "phone")
        if localaccess.physically_remote(app):
            raise ApiError(403, "A saved-login question can be answered only on this computer's own screen.")
    by = "user"
    if rule == "desktop.act":  # build 69 (D3): a desktop-control card is answered only at this computer's own screen; `by` is set here, never read from the request
        from . import localaccess
        if localaccess.physically_remote(app):
            raise ApiError(403, "Computer control can be answered only on this computer's own screen. The question stays open there.")
        by = "screen"
    try:
        app.broker.answer(cid, approved, by=by, text=text, skip_chat=skip, remember_rule=remember, allow_all_run=allow_all, choice=choice)
    except ValueError as exc:
        raise ApiError(400, str(exc)) from None
    except ConflictError:
        raise ApiError(409, "that confirmation was already answered") from None
    except KeyError:
        raise ApiError(404, "unknown confirmation id") from None
    return 200, {"ok": True}


def _bh_local(app, name: str) -> None:
    """Build 84: turning Braveheart on, and every change to its restriction lines, is for this computer's own screen only (never a
    device on the home network, whatever the home-trust switch says): including the independent Windows administrator choice."""
    localaccess.require_local(app, name, {})


def put_windows_admin(app, req):
    """The saved preference is independent of Braveheart and never grants an access token."""
    from . import windows_admin
    from .update_api import work_busy
    _bh_local(app, localaccess.strict("braveheart", "windows_admin"))
    return 200, windows_admin.set_standalone(app, _body(req), work_busy=work_busy)


def delete_windows_admin_remembered(app, req):
    """Build 126: take back "Don't ask again on this computer". There is no route that sets it."""
    from . import windows_admin
    return 200, windows_admin.forget_remembered(app)


def post_braveheart(app, req):
    _bh_local(app, localaccess.strict("braveheart", "on"))
    b = _body(req)
    if b.get("confirm") is not True and not check_phrase(b.get("phrase")):
        raise ApiError(400, "braveheart needs confirm: true (the app shows its warning first), so it stays off")
    app.set_braveheart(True)
    return 200, {"ok": True}


def delete_braveheart(app, req):
    app.set_braveheart(False)
    return 200, {"ok": True}


def post_approve_installs(app, req):
    """1.9.2: "Approve installs too", the switch under Braveheart. {"confirm": true} turns it on (only while Braveheart is on);
    DELETE turns it off. Never saved."""
    _bh_local(app, localaccess.strict("braveheart", "lines"))  # build 84: this is now the line "Ask before installing software" turned off
    b = _body(req)
    if b.get("confirm") is not True:
        raise ApiError(400, "approve-installs needs confirm: true (the app shows its warning first), so it stays off")
    if not app.braveheart:
        raise ApiError(409, "Approve installs too works only while Braveheart is on")
    app.set_approve_installs(True)
    return 200, {"ok": True}


def delete_approve_installs(app, req):
    _bh_local(app, localaccess.strict("braveheart", "lines"))
    app.set_approve_installs(False)
    return 200, {"ok": True}


# ---- build 84: Braveheart restriction lines ------------------------------------------------------------------------------------
def get_bh_lines(app, req):
    return 200, app.lines_view()


def put_bh_lines(app, req):
    """{"lines": {key: bool}, "unanswered": "approve"|"refuse", "wait_s": 10..600}. Every part is optional; what is missing stays.
    An unknown key anywhere is a 400 and nothing changes. A wait outside 10..600 seconds is brought into range."""
    from .. import bhlines
    _bh_local(app, localaccess.strict("braveheart", "lines"))
    b = _body(req)
    extra = set(b) - {"lines", "unanswered", "wait_s", "confirm"}
    if extra:
        raise ApiError(400, "unknown field: " + ", ".join(sorted(clean(str(k))[:40] for k in extra)))
    raw = b.get("lines")
    if "lines" in b:
        if not isinstance(raw, dict):
            raise ApiError(400, "lines must be an object of line names and true or false")
        unknown = [k for k in raw if k not in bhlines.KEYS]
        if unknown:
            raise ApiError(400, "unknown line: " + ", ".join(clean(str(k))[:40] for k in unknown))
        if any(not isinstance(v, bool) for v in raw.values()):
            raise ApiError(400, "each line must be true or false")
        if any(k.startswith("protect_") and v is False for k, v in raw.items()) and b.get("confirm") is not True:
            raise ApiError(400, "turning a protection off needs confirm: true")
    if "unanswered" in b and b["unanswered"] not in bhlines.UNANSWERED:
        raise ApiError(400, "unanswered must be \"approve\" or \"refuse\"")
    if "wait_s" in b:
        w = b["wait_s"]
        if isinstance(w, bool) or not isinstance(w, (int, float)) or w != w or w in (float("inf"), float("-inf")):
            raise ApiError(400, "wait_s must be a number of seconds")

    def change(new):
        if "lines" in b:
            for k, v in raw.items():
                new.lines[k] = v
        if "unanswered" in b:
            new.unanswered = b["unanswered"]
        if "wait_s" in b:
            new.wait_s = bhlines.clamp_wait(b["wait_s"])
    app.update_lines(change)  # read-modify-write, the file and the broker under one lock
    return 200, {"ok": True, **app.lines_view()}


def post_bh_allow_all(app, req):
    """"Allow all": every line off, the protections too. The screen shows its warning first, so the request must say confirm: true."""
    from .. import bhlines
    _bh_local(app, localaccess.strict("braveheart", "lines"))
    b = _body(req)
    if set(b) - {"confirm"} or b.get("confirm") is not True:
        raise ApiError(400, "allow all needs confirm: true (the app shows its warning first), so nothing changes")
    app.update_lines(lambda new: setattr(new, "lines", {k: False for k in bhlines.KEYS}))
    return 200, {"ok": True, **app.lines_view()}


def post_bh_defaults(app, req):
    """"Restore the defaults": every ask line off, the three protect lines on. The no-answer setting stays as it is."""
    from .. import bhlines
    _bh_local(app, localaccess.strict("braveheart", "lines"))
    b = _body(req)
    if b:
        raise ApiError(400, "restore defaults takes no fields")
    app.update_lines(lambda new: setattr(new, "lines", dict(bhlines.FRESH_DEFAULTS)))
    return 200, {"ok": True, **app.lines_view()}


def post_focus(app, req):
    try:
        app.focus()
    except Exception:
        pass
    return 200, focus_answer()


def get_about(app, req):
    return 200, app.about()


# ---- models --------------------------------------------------------------------------------
def post_model(app, req):
    """Make a model the MAIN model (the one tasks use). Build 69 (item 84): a fallback-only, sign-in or CLI model, and one whose last
    test failed, becomes main only with `confirm: true` after the person saw the message; without it the answer is
    {needs_confirm: true, message, reasons} and nothing changes."""
    b = _body(req)
    name = b.get("name")
    reg, _err, _path = app.registry()
    if not isinstance(name, str) or name not in reg:
        raise ApiError(400, "unknown model")
    ask = _mainmodel.confirm_info(reg[name], _mainmodel.fallback_names(app.config, reg), _mainmodel.last_test(app, name))
    if ask is not None:
        if b.get("confirm") is not True:
            return 200, {"needs_confirm": True, "name": name, "message": ask["message"], "reasons": ask["reasons"]}
        _local_only(app, "main_model_costly", {"model": name})  # a phone or another device cannot move tasks onto a sign-in or backup model
        _mainmodel.mark_confirmed(app.config, name)  # remembered: only a name confirmed on this screen survives a restart as the main model
    app.model = name
    app._seen_saved_model = name
    app.config.set_value("model", name)
    _changed(app, "model")
    return 200, {"ok": True, "model": name}


def _entry_view(e, app=None) -> dict:
    return {
        "name": e.name, "label": e.label, "base_url": e.base_url, "api_key_env": e.api_key_env, "protocol": e.protocol,
        "tool_mode": e.tool_mode, "model": e.model, "timeout": e.timeout, "max_tokens": e.max_tokens,
        "context_window": e.context_window, "compact_at": e.compact_at, "num_ctx": e.num_ctx, "probe": e.probe,
        "hosted": e.hosted, "engine": e.engine, "constrain": e.constrain, "reasoning": e.reasoning,
        "local": is_local_host(e.base_url) and not is_hosted(e) and not e.pair,
        "pair": e.pair, "terms_ok": e.terms_ok,
        "vision": e.vision, "device": e.device, "pinned": e.pinned, "memory_gb": e.memory_gb, "load_seconds": e.load_seconds,
        "own_hardware": bool(e.own_hardware),
        "own_hardware_ok": bool(e.own_hardware) and (not e.pair or (e.own_hardware_for == e.pair and bool(e.own_hardware_fp) and e.own_hardware_fp == _pair_cert_fp(app, e.pair))),
    }


def _pair_cert_fp(app, pair_id: str) -> str:
    """The pinned certificate fingerprint of a paired host on this computer ('' when there is no such pairing)."""
    try:
        from ..share.store import ClientStore
        rec = ClientStore(app.home, None).host(pair_id)
        return str((rec or {}).get("fingerprint") or "")
    except Exception:
        return ""


def get_models(app, req):
    reg, err, path = app.registry()
    names = app.pair_names()
    entries = [_entry_view(e, app) for e in reg.values()]
    fb = _mainmodel.fallback_names(app.config, reg)
    for v in entries:
        if v["pair"]:
            v["pair_name"] = names.get(v["pair"], "")
        v["fallback_only"] = v["name"] in fb  # build 69 (item 84): the Models page lists these in their own "Fallback" group
        v["group"] = "fallback" if v["fallback_only"] else "main"
        v["is_main"] = v["name"] == app.model
        ask = _mainmodel.confirm_info(reg[v["name"]], fb, _mainmodel.last_test(app, v["name"]))
        v["needs_confirm"] = ask is not None
        v["confirm_message"] = ask["message"] if ask else ""
        t = _mainmodel.last_test(app, v["name"])
        v["last_test"] = ("passed" if t["ok"] else "failed") if t else ""
    out = {"path": str(path) if path else "", "entries": entries, "main": app.model,
           "next_model": _mainmodel.next_run(app, reg), "main_problem": "" if app.model else clean(getattr(app, "main_problem", "")),
           "groups": [{"id": "main", "label": "Models"},
                      {"id": "fallback", "label": "Fallback",
                       "note": "Backups Trigami asks for help when a task is stuck. They are not used for your tasks unless you choose one as your main model."}],
           "key_present": {n: bool(e.api_key()) for n, e in reg.items()}}
    if err:
        out["error"] = err
    return 200, out


def put_model(app, req, name):
    if not valid_model_name(name):
        raise ApiError(400, "model names use letters, digits, dot, dash and underscore (up to 64)")
    entry = clean_entry(req.body)
    path = app.registry_path()
    if path is None:
        path = Path(app.models_arg) if app.models_arg else default_registry_path()
    data = read_raw_registry(path)
    prev = data["models"].get(name)
    prev = prev if isinstance(prev, dict) else {}
    # A key (pasted or from the environment) must not be redirected from another machine: setting a key
    # variable, or moving an entry that has one, is this computer's own window only.
    if entry.get("api_key_env") or (prev.get("api_key_env") and any(
            entry.get(k, "") != prev.get(k, "") for k in ("base_url", "protocol", "api_key_env"))):
        _local_only(app, "model_edit", {"model": name})
    # Build 73 review: a saved key (named by `api_key_env`) must not be pointed at a new address by a home device. Required only when
    # the entry uses a key variable and its address, protocol or key variable differs from what was saved (a brand-new entry counts).
    if entry.get("api_key_env") and any(entry.get(k, "") != prev.get(k, "") for k in ("base_url", "protocol", "api_key_env")):
        _local_only(app, "model_key_redirect", {"model": name})
    # build 64: `own_hardware` lets saved reference pictures go to the LAN host this entry names, so it is this computer's own screen
    # only: setting it, or changing the address or protocol of an entry that has it (the editor does not send the flag, so an
    # edit that leaves it out keeps it).
    # build 65: for a paired (shared) model the flag counts only for the pairing it was set for (`own_hardware_for`, the pair id,
    # written here and never accepted from a request body); another pair clears it. Moving a flagged entry to another pair is
    # this computer's screen only too.
    prev_pair = str(prev.get("pair") or "")
    new_pair = str(entry.get("pair") or "")
    explicit = "own_hardware" in entry
    if not explicit and prev.get("own_hardware") is True and new_pair == prev_pair:  # (a held flag stays in the file as it is; nothing blesses it)
        entry["own_hardware"] = True
        for k in ("own_hardware_for", "own_hardware_fp"):
            if prev.get(k):
                entry[k] = prev[k]
    moved = (entry.get("base_url", "") != prev.get("base_url", "") or new_pair != prev_pair
             or (entry.get("protocol") or "openai") != (prev.get("protocol") or "openai"))
    flag_changed = (entry.get("own_hardware") is True) != (prev.get("own_hardware") is True)
    fp_now = _pair_cert_fp(app, new_pair) if new_pair else ""
    prev_host = (urlsplit(prev.get("base_url") or "").hostname or "").lower()
    prev_valid = prev.get("own_hardware") is True and ((bool(prev_pair) and (
        prev.get("own_hardware_for") == prev_pair and bool(prev.get("own_hardware_fp"))
        and prev.get("own_hardware_fp") == _pair_cert_fp(app, prev_pair)))
        or (not prev_pair and bool(prev_host) and str(prev.get("own_hardware_for") or "").lower() == prev_host))  # build 66: bound to its host
    # an explicit "on" for a flag whose binding is missing or stale (a build 64 flag, a re-paired host) re-confirms it: this screen only
    reconfirm = explicit and entry.get("own_hardware") is True and prev.get("own_hardware") is True and not prev_valid
    from_this_screen = False  # build 66 (D2): only a flag change made from this computer's own screen is recorded by the tripwire
    if flag_changed or reconfirm or (moved and (entry.get("own_hardware") is True or prev.get("own_hardware") is True)):
        _local_only(app, "model_edit", {"model": name})
        if entry.get("own_hardware") is True and explicit:  # set or re-confirmed from this computer's screen: bind it to this pairing
            entry["own_hardware_for"] = new_pair or (urlsplit(entry.get("base_url") or "").hostname or "")
            entry["own_hardware_fp"] = fp_now
            from_this_screen = True
        elif entry.get("own_hardware") is not True and prev.get("own_hardware") is True:
            from_this_screen = True  # switched off from this screen: the record goes
        # else: the entry only MOVED (a new address) and the request did not set the flag: it keeps its OLD binding, nothing blesses it,
        # and because the address changed it reads as off until it is set again here
    elif entry.get("own_hardware") is True:
        for k in ("own_hardware_for", "own_hardware_fp"):
            if prev.get(k):
                entry[k] = prev[k]
    if entry.get("own_hardware") is not True:
        entry.pop("own_hardware_for", None)
        entry.pop("own_hardware_fp", None)
    # Accepting the sign-in notice for a Claude Code or Codex model is done only through the local
    # "Add" button (fallback_api); this route can neither set it nor create such a model.
    old = data["models"].get(name)
    old = old if isinstance(old, dict) else {}
    entry.pop("terms_ok", None)
    if entry.get("protocol") in ("claude-cli", "codex-cli"):
        if old.get("protocol") != entry["protocol"] or old.get("terms_ok") is not True:
            raise ApiError(400, "Use the Add buttons under Fallback model: they show the sign-in notice first.")
        entry["terms_ok"] = True
    if entry.get("protocol") == "chatgpt":  # only the sign-in button creates this entry (it needs the account)
        if old.get("protocol") != "chatgpt":
            raise ApiError(400, "Use Continue with ChatGPT under Fallback model to add this model.")
        entry = {**entry, "protocol": "chatgpt"}
        entry.pop("base_url", None)
        entry.pop("api_key_env", None)
    if prev.get("wake_start") and entry.get("base_url") == prev.get("base_url"):
        # The wake fields (build 38a) are written only by the Basalt setup; the editor must not drop them on save.
        entry.update({k: prev[k] for k in ("wake_start", "wake_idle_minutes", "wake_timeout") if k in prev})
    data["models"][name] = entry
    write_registry(path, data)
    app.set_registry_path(path)
    from .. import tripwire  # build 66 (D2): this route is the only way Trigami itself sets or clears the own_hardware claim
    tripwire.use_registry(app.home, path)
    if from_this_screen and entry.get("own_hardware") is True:
        tripwire.bless(app.home, "model", name, tripwire.model_hash({"name": name, **entry}), "1")
    elif from_this_screen and prev.get("own_hardware") is True:
        tripwire.bless(app.home, "model", name, "", None)
    # an edit that only keeps an existing flag records nothing: a flag that was set outside Trigami stays held
    reg_now, _e, _p = app.registry()
    if app.model is None and name in reg_now and name not in _mainmodel.fallback_names(app.config, reg_now):
        app.model = name  # the first ordinary model added to an empty list; never a backup
    _changed(app, "models")
    return 200, {"ok": True}


def _pair_still_used(app, host_id: str, current: dict) -> bool:
    """Does any model list this computer can see still point at that paired host? Looks at the list
    just written, the user-level and working-folder lists, and every project's own list, so removing
    the entry in one place never strands another project's model without its token."""
    def uses(models: dict) -> bool:
        return any(isinstance(v, dict) and v.get("pair") == host_id for v in models.values())

    if uses(current["models"]):
        return True
    folders = [Path(app.home), Path.cwd()]
    try:
        folders += [Path(p["path"]) for p in app.projects.all() if p.get("path")]
    except Exception:
        pass
    seen = set()
    for folder in folders:
        for fname in ("models.toml", "models.json"):
            path = folder / fname
            try:
                key = str(path.resolve())
                if key in seen or not path.is_file():
                    continue
                seen.add(key)
                if uses(read_raw_registry(path)["models"]):
                    return True
            except Exception:
                continue
    return False


def delete_model(app, req, name):
    # Works from the raw file, so a registry that fails to load can still be repaired by deleting
    # the bad entry. The load error (if any remains) is reported, not hidden.
    path = app.registry_path()
    data = read_raw_registry(path)
    if path is None or name not in data["models"]:
        raise ApiError(404, "unknown model")
    gone_pair = (data["models"][name] or {}).get("pair", "") if isinstance(data["models"][name], dict) else ""
    if len(data["models"]) == 1:
        raise ApiError(400, "the registry needs at least one model")
    was_flagged = isinstance(data["models"].get(name), dict) and data["models"][name].get("own_hardware") is True
    data["models"].pop(name, None)
    problem = write_registry(path, data, allow_invalid=True)
    if was_flagged:  # build 66 (D2): the record goes with the model, so a re-added identical entry is not trusted
        from .. import tripwire
        tripwire.bless(app.home, "model", name, "", None)
    if gone_pair and not _pair_still_used(app, gone_pair, data):
        try:  # nothing uses that paired computer any more: forget its pin and token on this computer
            from ..share.client import unpair_host
            unpair_host(gone_pair, app.home)
        except Exception:
            pass
    _mainmodel.unmark(app.config, name)
    app.config.drop_reasoning(name)
    if app.model == name:
        reg, _e, _p = app.registry()
        # Build 69 (item 84): never the first entry of the list; the first one that is not a backup, or none
        app.model = _mainmodel.first_eligible(app.config, reg)
        app._seen_saved_model = app.model
        app.main_problem = "" if app.model else _mainmodel.problem_for(reg)
        app.config.set_value("model", app.model)
    _changed(app, "models")
    out = {"ok": True}
    if problem:
        out["error"] = problem
    return 200, out


_CLI_ACTIONS = {"setup_claude": "Set up Claude"}  # action word -> the button's label


def test_model(app, req, name):
    reg, _err, _path = app.registry()
    entry = reg.get(name)
    if entry is None:
        raise ApiError(404, "unknown model")
    if entry.api_key_env:
        _local_only(app, "model_test", {"model": name})
    confirmed = _body(req).get("confirmed") is True
    if entry.pair:
        if not confirmed:
            return 200, {"needs_confirm": True, "warning": "This sends one very short question to the model on your "
                         "other computer. If its model is asleep, that computer wakes it and uses its compute."}
        from ..share.client import test_connection
        out = test_connection(entry)
        _mainmodel.record_test(app, name, bool(out["ok"]))
        return 200, {"ok": out["ok"], "ms": out.get("ms"), "detail": clean(out["detail"]), "tps": out.get("tps")}
    local = is_local_host(entry.base_url) and not is_hosted(entry)
    var = entry.api_key_env
    host = urlsplit(entry.base_url).hostname or entry.base_url
    sends_key = bool(var) and not local
    if not confirmed:
        if sends_key:
            warning = (f"This will send the value of {clean(var)} to {clean(host)}, a server that is not on this "
                       "machine or network, in one very short request. It may cost money on a paid API. "
                       "Continue only if you trust that server with that key.")
        elif local:
            warning = ("This will wake the model and use its compute. It sends one very short request "
                       "to the server.")
        else:
            warning = ("This sends one very short request to a model that is not on this machine or network, "
                       "so it may cost money on a paid API.")
        return 200, {"needs_confirm": True, "warning": warning}
    provider = make_provider(entry, trust_env=app.trust_env)
    t0 = time.monotonic()
    try:
        provider.chat([{"role": "user", "content": "Reply with the single word OK."}], None)
    except ProviderError as exc:
        _mainmodel.record_test(app, name, False)
        out = {"ok": False, "ms": round((time.monotonic() - t0) * 1000), "detail": clean(exc)[:300]}
        action = getattr(exc, "action", "")  # build 69 (item 83): the screen shows a "Set up Claude" button instead of a path
        if action:
            out["action"] = action
            out["action_label"] = _CLI_ACTIONS.get(action, "")
            out["section"] = "models.fallback"
            out["reason"] = getattr(exc, "kind", "")
        return 200, out
    except Exception as exc:
        _mainmodel.record_test(app, name, False)
        return 200, {"ok": False, "ms": round((time.monotonic() - t0) * 1000), "detail": type(exc).__name__}
    finally:
        provider.close()
    ms = round((time.monotonic() - t0) * 1000)
    _mainmodel.record_test(app, name, True)
    return 200, {"ok": True, "ms": ms, "detail": f"The model replied in {ms} ms."}


# ---- projects and policy ------------------------------------------------------------------------
MAX_INSTRUCTIONS = _projects.MAX_INSTRUCTIONS


def _project_row(app, proj: dict, counts: dict | None = None, *, full: bool = False) -> dict:
    path = proj["path"]
    roots: list[str] = []
    profile = "safe"
    s = app.settings_for(Path(path), own=True) if os.path.isdir(path) else None
    if s is not None:
        roots = [r["path"] for r in effective_roots(s, Path(path))]
        profile = s.profile
    try:
        _eff = _projects.effective_browser_profile(proj, _extb.hub(app))
    except Exception:
        _eff = (proj.get("browser_profile", "own"), False)
    row = {"id": proj["id"], "name": proj["name"], "path": path, "description": proj["description"],
           "key": project_key(path), "roots": roots, "profile": profile, "exists": os.path.isdir(path),
           "active": proj["id"] == app.projects.active_id(),
           "chats": (counts or {}).get(_projects.norm_path(path), 0),
           "needs_you_count": (counts or {}).get(("needs_you", _projects.norm_path(path)), 0),
           "updated": proj["updated"], "browser_profile": proj.get("browser_profile", "own"),
           "browser_profile_effective": _eff[0], "browser_profile_is_default": _eff[1],
           "browser_profile_words": _projects.browser_profile_words(_eff[0], _ext_names(app)) + (" (automatic, because a browser is paired)" if _eff[1] else "")}
    if full:
        own = _projects.norm_path(path)
        row["instructions"] = proj["instructions"]
        row["max_instructions"] = MAX_INSTRUCTIONS
        row.update(machine=proj.get("machine", ""), machine_folder=proj.get("machine_folder", ""), machines=_machine_rows(app, proj.get("machine", "")))
        row["extra_roots"] = [{"path": r["path"], "mode": r["mode"]} for r in
                              (effective_roots(s, Path(path)) if s is not None else [])
                              if r["path"] != "*" and _projects.norm_path(r["path"]) != own]
    return row


def _chat_counts(app) -> dict:
    counts: dict = {}
    for rec in app.chats.store.list():
        if rec["workspace"]:
            key = _projects.norm_path(rec["workspace"])
            counts[key] = counts.get(key, 0) + 1
            if _chats.needs_you(rec) and not _chats.is_working(app, rec):  # build 44 (build 61: not while a run works in it): chats waiting on the person, per project
                counts[("needs_you", key)] = counts.get(("needs_you", key), 0) + 1
    return counts


def _ordered(app) -> list[dict]:
    active = app.projects.active_id()
    return sorted(app.projects.all(), key=lambda p: (p["id"] != active, -p["updated"], p["name"].lower()))


def get_projects(app, req):
    counts = _chat_counts(app)
    return 200, {"current": str(app.workspace), "active": app.projects.active_id(),
                 "projects": [_project_row(app, p, counts) for p in _ordered(app)]}


def _project_or_404(app, pid: str) -> dict:
    proj = app.projects.get(pid)
    if proj is None:
        raise ApiError(404, "unknown project")
    return proj


def _full_row(app, pid: str) -> dict:
    return _project_row(app, _project_or_404(app, pid), _chat_counts(app), full=True)


def _check_dir(app, raw) -> Path:
    p, problem = _projects.check_folder(raw, app.home, app.registry_path())
    if problem:
        raise ApiError(400, problem)
    return p


def post_project_check(app, req):
    p, problem = _projects.check_folder(_body(req).get("path"), app.home, app.registry_path())
    out = {"ok": not problem, "problem": problem}
    if p is not None:
        out["path"] = str(p)
        out["name"] = p.name
    return 200, out


def post_pick_folder(app, req):
    """Ask the app window for its own folder dialog. `native` is false when there is no such window
    (a browser tab): the page then shows its own folder browser. The answer is only a path: the page
    submits it through the same checks as a typed one."""
    try:
        picked = app.pick_folder()
    except Exception:
        return 200, {"native": False, "path": None}
    if picked is False:  # no native dialog in this window
        return 200, {"native": False, "path": None}
    return 200, {"native": True, "path": picked if isinstance(picked, str) and picked else None}


def post_projects(app, req):
    b = _body(req)
    p = _check_dir(app, b.get("path"))
    existing = app.projects.find_path(p)
    if existing:
        raise ApiError(400, f"That folder is already the project \"{existing['name']}\".")
    name = _projects.clean_text_field(b.get("name"), _projects.MAX_NAME, "The project name") or (p.name or "Project")
    desc = _projects.clean_text_field(b.get("description"), _projects.MAX_DESCRIPTION, "The description")
    instr = _projects.clean_text_field(b.get("instructions"), MAX_INSTRUCTIONS, "The project instructions")
    profile = b.get("profile", "safe")
    if profile not in ("safe", "trusted-machine"):
        raise ApiError(400, "The safety level must be safe or trusted-machine.")
    if profile == "trusted-machine" and b.get("confirmed") is not True:
        raise ApiError(400, "the trusted machine level needs confirmed: true")
    proj = app.projects.add(name, str(p), desc, instr)
    from ..config import _read_toml, global_config_path
    try:
        inherit_auto = _read_toml(global_config_path(app.home)).get("remote_allow_auto") is True
    except Exception:
        inherit_auto = False
    if profile != "safe" or inherit_auto:
        settings = policy_view(p, app.home)["settings"]
        settings["profile"] = profile
        if inherit_auto:
            settings["remote_allow_auto"] = True  # the owner opted in for every project on this computer
        save_policy(p, app.home, settings)
    activated = True
    try:
        app.activate(proj["id"])
    except ApiError as exc:
        if exc.status != 409:
            raise
        activated = False  # a run is active: the project is saved, the switch waits
    _changed(app, "project")
    return 200, {"ok": True, "activated": activated, "project": _full_row(app, proj["id"])}


def get_project_one(app, req, pid):
    return 200, _full_row(app, pid)


def put_project_one(app, req, pid):
    b = _body(req)
    before = dict(_project_or_404(app, pid))
    fields: dict = {}
    if "name" in b:
        fields["name"] = _projects.clean_text_field(b["name"], _projects.MAX_NAME, "The project name", required=True)
    if "description" in b:
        fields["description"] = _projects.clean_text_field(b["description"], _projects.MAX_DESCRIPTION, "The description")
    if "instructions" in b:
        fields["instructions"] = _projects.clean_text_field(b["instructions"], MAX_INSTRUCTIONS, "The project instructions")
    if "browser_profile" in b:
        choice = b["browser_profile"]
        if not _projects.valid_browser_profile(choice):
            raise ApiError(400, "browser_profile must be own, edge, chrome or ext:<id of a paired browser>")
        if str(choice).startswith("ext:") and choice[4:] not in _extb.hub(app).store.browsers():
            raise ApiError(400, "that browser is not paired with Trigami (Settings > Connections)")
        if str(choice).startswith("ext:") and before.get("browser_profile", "own") != choice:
            _local_only(app, "project_browser_ext", {"project": pid})  # build 51 (review M4): pointing a project at a signed-in browser is a PC-window act
        if choice != "own" and b.get("confirmed") is not True and _project_or_404(app, pid).get("browser_profile", "own") != choice:
            raise ApiError(400, "using your own browser profile needs confirmed: true (the assistant can then see and act in the "
                                "sites you are signed in to, and a malicious page could try to trick it)")
        fields["browser_profile"] = choice
        fields["browser_profile_set"] = True   # build 52: the person chose it, so the automatic "my browser" default leaves it alone
    if "machine" in b or "machine_folder" in b:
        fields.update(_check_machine(app, b, before))
    new_path = _check_dir(app, b["path"]) if "path" in b else None
    if new_path is not None:
        # change_folder is the step that can still fail (409 during a run, a folder used by another
        # project); do it first so a refusal leaves the text fields untouched.
        app.change_folder(pid, new_path)
        if os.path.normcase(str(Path(before.get("path", "")).resolve())) != os.path.normcase(str(Path(new_path).resolve())):
            _forget_sandbox(app, before)  # the old folder's permission entries (build 37: they stand across idle releases)
    if fields:
        app.projects.update(pid, **fields)
    _changed(app, "project")
    return 200, {"ok": True, "project": _full_row(app, pid)}


def _check_machine(app, b: dict, before: dict) -> dict:
    """Build 125: the two fields that put a project on a network machine. The machine must already be on and may read the folder: saving them
    switches nothing on and allows nothing. The machine itself is not asked. A run that is going keeps what it started with."""
    machine = _projects.clean_text_field(b.get("machine", before.get("machine", "")), 64, "The machine")
    folder = _projects.clean_text_field(b.get("machine_folder", before.get("machine_folder", "")), _projects.MAX_MACHINE_FOLDER, "The folder on the machine")
    if machine:
        from .. import workplace
        why = workplace.problem(app.home, _remote.manager(app).snapshot().hosts, machine, folder)
        if why:
            raise ApiError(400, f"Not saved: {why}.")
    return {"machine": machine, "machine_folder": folder if machine else ""}


def _machine_rows(app, chosen: str) -> list[dict]:
    """The machines a project can be on: the ones that are switched on, and the project's own one also while it is off. Names only."""
    on = set(_remote.manager(app).snapshot().hosts)
    return [{"name": n, "on": n in on} for n in sorted(on | ({chosen} if chosen else set()))]


def delete_project_one(app, req, pid):
    """Forget the project. The folder, its files and the saved chats stay where they are."""
    gone = _project_or_404(app, pid)
    if len(app.projects.all()) <= 1:
        raise ApiError(400, "This is your only project. Add another one first, then remove this one.")
    was_active = app.projects.active_id() == pid
    if was_active and app.run_id is not None:
        raise ApiError(409, "a run is active; wait for it to end before removing the project")
    if was_active:
        # Activate the next project first; remove only when that worked, so the UI and the runs agree.
        last: ApiError | None = None
        for cand in (p for p in app.projects.all() if p["id"] != pid):
            try:
                app.activate(cand["id"])
                last = None
                break
            except ApiError as exc:
                last = exc
        if last is not None:
            raise last
    app.projects.remove(pid)
    _wisdom.purge(app, "project", gone)  # build 61: its lessons go with it
    _forget_sandbox(app, gone)
    _changed(app, "project")
    return 200, {"ok": True, "active": app.projects.active_id()}


def _forget_sandbox(app, proj: dict) -> None:
    """Build 37: the sandbox's permission entries now stand across idle releases (they are slow to put back), so a project
    that is forgotten takes its own away. It can take 15 seconds on a big folder, so it runs in the background."""
    import threading

    def work():
        try:
            from .. import sandbox
            from ..tools import _sandbox_key
            sandbox.revoke(app.home, _sandbox_key(Path(proj["path"]).resolve()))
        except Exception:
            pass
    if os.name == "nt":
        threading.Thread(target=work, name="forget-sandbox", daemon=True).start()


def post_project_activate(app, req, pid):
    app.activate(pid)
    return 200, {"ok": True, "project": _full_row(app, pid)}


def put_project_access(app, req, pid):
    """The safety level and the extra allowed folders of a project (the policy file for its folder).
    The project folder stays read and write; extra folders are added next to it."""
    b = _body(req)
    proj = _project_or_404(app, pid)
    p = Path(proj["path"])
    if not p.is_dir():
        raise ApiError(400, "The project folder is missing. Change the folder first.")
    settings = policy_view(p, app.home)["settings"]
    profile = b.get("profile", settings["profile"])
    if profile not in ("safe", "trusted-machine"):
        raise ApiError(400, "The safety level must be safe or trusted-machine.")
    if profile == "trusted-machine" and settings["profile"] != "trusted-machine" and b.get("confirmed") is not True:
        raise ApiError(400, "the trusted machine level needs confirmed: true")
    own = _projects.norm_path(p)
    if "extra_roots" in b:
        raw = b["extra_roots"]
        if not isinstance(raw, list) or len(raw) > 50:
            raise ApiError(400, "extra_roots must be a list of folders")
        extras, seen = [], {own}
        for item in raw:
            if not isinstance(item, dict) or item.get("mode") not in ("ro", "rw"):
                raise ApiError(400, "Each extra folder needs a path and a mode of ro or rw.")
            rp = _check_dir(app, item.get("path"))
            if _projects.norm_path(rp) in seen:
                continue
            seen.add(_projects.norm_path(rp))
            extras.append({"path": str(rp), "mode": item["mode"]})
    else:
        extras = [r for r in settings["roots"] if r["path"] != "*" and _projects.norm_path(r["path"]) != own]
    star = [r for r in settings["roots"] if r["path"] == "*"] if profile == "trusted-machine" else []
    settings["profile"] = profile
    if "private_mode" in b:
        if not isinstance(b["private_mode"], bool):
            raise ApiError(400, "private_mode must be true or false")
        if b["private_mode"] != settings["private_mode"]:
            app.private_skip = ""  # a new choice starts asking again
        settings["private_mode"] = b["private_mode"]
    if "private_words" in b:
        words = clean_words(b["private_words"])
        if not isinstance(b["private_words"], list) or len(words) != len({w for w in b["private_words"] if isinstance(w, str) and w.strip()}):
            raise ApiError(400, "private_words must be a list of up to 200 words or names, each under 80 characters")
        settings["private_words"] = list(words)
    if "job_checkins" in b:
        if not isinstance(b["job_checkins"], bool):
            raise ApiError(400, "job_checkins must be true or false")
        settings["job_checkins"] = b["job_checkins"]
    if "job_checkin_minutes" in b:
        m = b["job_checkin_minutes"]
        if isinstance(m, bool) or not isinstance(m, int) or not 0 <= m <= 1440:
            raise ApiError(400, "job_checkin_minutes must be a whole number from 0 to 1440")
        settings["job_checkin_minutes"] = m
    # With extras the roots list replaces the default "just the project folder", so write that folder first.
    settings["roots"] = ([{"path": str(p.resolve()), "mode": "rw"}] + extras + star) if (extras or star) else []
    result = save_policy(p, app.home, settings)
    _changed(app, "policy")
    app.publish_banner()
    return 200, {**result, "project": _full_row(app, pid)}


def post_project(app, req):
    """The older route (and the terminal view's /folder): use this folder, adding it as a project when new."""
    raw = _body(req).get("path")
    if not isinstance(raw, str) or not raw.strip():
        raise ApiError(400, "path must be a non-empty string")
    if app.run_id is not None:  # early answer; rechecked under the runner lock in activate_folder
        raise ApiError(409, "a run is active; wait for it to end before changing the folder")
    if not Path(raw).is_absolute():
        raise ApiError(400, "path must be absolute")
    p = _check_dir(app, raw)
    app.activate_folder(p)
    _changed(app, "project")
    return 200, {"ok": True, "workspace": str(p)}


# ---- saved chats --------------------------------------------------------------------------------------
def _chat_view(rec: dict, working: bool = False) -> dict:
    return {**_chats.summary_row(rec, working), "workspace": rec["workspace"],
            "turns": [{"task": t["task"], "final": t["final"], "status": t["status"], "steps": t["steps"],
                       "tools": t["tools"], "calls": t.get("calls", t["tools"]), "call_paths": t.get("call_paths", []),  # build 76 (item 167): parallel to calls
                       "files": t.get("files"),  # build 76 (item 142 b): the files this run made (None for older chats)
                       "card": t.get("card"), "model": t.get("model", ""),
                       "run_id": t.get("run_id", ""),  # build 64: the answer's run id (thumbs, Save correction); "" for old chats
                       "timing": t.get("timing")} for t in rec["turns"]],  # build 70: each turn's own timing, so a multi-turn run adds up
            "pin_model": rec.get("pin_model", "")}


def get_chats(app, req):
    pid = req.query.get("project") or app.projects.active_id()
    proj = _project_or_404(app, pid)
    return 200, {"project": pid, "current": app.chats.current_id,
                 "chats": [_chats.summary_row(r, _chats.is_working(app, r)) for r in app.chats.for_folder(proj["path"])]}


def post_chat_new(app, req):
    if app.run_id is not None:
        raise ApiError(409, "a run is active; wait for it to end or cancel it first")
    app.chats.reset()
    return 200, {"ok": True}


def get_chat_one(app, req, sid):
    return 200, _chat_view(app.chats.get(sid))


def post_chat_open(app, req, sid):
    if app.run_id is not None:
        raise ApiError(409, "a run is active; wait for it to end or cancel it first")
    rec = app.chats.get(sid)
    if not rec["workspace"] or _projects.norm_path(rec["workspace"]) != _projects.norm_path(app.workspace):
        raise ApiError(409, "that chat belongs to another project; switch to that project first")
    return 200, _chat_view(app.chats.open(sid))


def post_chat_seen(app, req, sid):
    app.chats.mark_seen(sid)
    _changed(app, "chats")
    return 200, {"ok": True}


def put_chat_one(app, req, sid):
    rec = app.chats.rename(sid, _body(req).get("title"))
    _changed(app, "chats")
    return 200, _chat_view(rec)


def delete_chat_one(app, req, sid):
    app.chats.delete(sid)
    app.runner.queue_clear(sid)
    _changed(app, "chats")
    return 200, {"ok": True}


def _workspace_arg(app, raw) -> Path:
    if raw in (None, ""):
        return app.workspace
    if not isinstance(raw, str):
        raise ApiError(400, "workspace must be a string")
    return Path(raw)


def get_policy(app, req):
    return 200, policy_view(_workspace_arg(app, req.query.get("workspace")), app.home)


def put_policy(app, req):
    b = _body(req)
    if b.get("confirmed") is not True:
        raise ApiError(400, "policy changes need confirmed: true")
    if b.get("workspace") in (None, ""):
        ws = app.workspace
    else:
        ws = _check_dir(app, b.get("workspace"))  # absolute, existing, not a protected folder
    new = b.get("settings")
    if isinstance(new, dict) and bool(new.get("private_mode")) != policy_view(ws, app.home)["settings"]["private_mode"]:
        app.private_skip = ""  # a new choice starts asking again
    result = save_policy(ws, app.home, new)
    _changed(app, "policy")
    app.publish_banner()
    return 200, result


def get_fs(app, req):
    s = app.settings_for()
    if s is None:
        from ..config import Settings
        s = Settings()
    return 200, list_folder(req.query.get("path", ""), app.home, s, app.workspace)


def post_fs_mkdir(app, req):
    """Create one new folder for the folder picker: {"parent": current folder, "name": one component}."""
    from .store import make_folder
    body = _body(req)
    s = app.settings_for()
    if s is None:
        from ..config import Settings
        s = Settings()
    parent, name = body.get("parent"), body.get("name")
    if not isinstance(parent, str) or not isinstance(name, str):
        raise ApiError(400, "parent and name must be strings")
    path = make_folder(parent, name, app.home, s, app.workspace)
    return 200, {"path": path}


# ---- tools, ui, advanced, audit ----------------------------------------------------------------------
def get_tools(app, req):
    return 200, {"tools": app.tools()}


def post_tools(app, req):
    off = _body(req).get("off")
    if not isinstance(off, list) or any(not isinstance(n, str) for n in off):
        raise ApiError(400, "off must be a list of tool names")
    app.check_tool_names(off)
    app.tools_off = set(off)
    _changed(app, "tools")
    return 200, {"ok": True, "tools": app.tools()}


def get_ui(app, req):
    return 200, app.config.ui()


def put_ui(app, req):
    app.config.update("ui", check_ui(_body(req)))
    _changed(app, "ui")
    return 200, app.config.ui()


def get_advanced(app, req):
    return 200, {**app.config.advanced(), "tuning": app.tuning_details()}


def put_advanced(app, req):
    patch = check_advanced(_body(req))
    wanted = [n for n, level in patch.get(LEVELS_KEY, {}).items() if level is not None]
    if wanted and not set(wanted) <= set(app.registry()[0]):
        raise ApiError(404, "unknown model")
    app.config.update("advanced", patch)
    app.broker.timeout_s = app.config.advanced()["confirm_timeout_s"]
    _changed(app, "advanced")
    return 200, {**app.config.advanced(), "tuning": app.tuning_details()}


def get_audit(app, req):
    try:
        limit = int(req.query.get("limit", "50"))
    except ValueError:
        raise ApiError(400, "limit must be a whole number") from None
    return 200, {"entries": audit_tail(audit_log_path(app.home), limit)}


# ---- bundled help ----------------------------------------------------------------------------------------
_SLUG = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")


def _help_files() -> dict[str, object]:
    try:
        root = resources.files("trigami.ui").joinpath("help")
        return {p.name[:-3]: p for p in root.iterdir() if p.name.endswith(".md") and _SLUG.fullmatch(p.name[:-3])}
    except (OSError, FileNotFoundError, ModuleNotFoundError):
        return {}


PROJECT_IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
                       ".webp": "image/webp"}
PROJECT_IMAGE_FOLDER = ".trigami/pages"
MAX_PROJECT_IMAGE = 12_000_000


def get_project_file(app, req):
    """A picture view_page or browse saved, for the Detailed view's thumbnails: GET /api/project-file?path=<project-relative>.
    Only an image (png, jpg, jpeg, gif, webp) directly inside the current project's .trigami/pages/ folder is served.
    The path is judged by where it really leads: it must be that file with no link or `..` on the way. Any other
    request gets the same plain 404."""
    raw = req.query.get("path", "")
    if not isinstance(raw, str) or not raw:
        raise ApiError(400, "path is required")
    from .. import attachments  # build 46: .trigami/attachments as well as .trigami/pages, one strict resolver
    target = attachments.resolve(app.workspace, raw)
    if target is None:
        raise ApiError(404, "not found")
    try:
        data = target.read_bytes()
    except OSError:
        raise ApiError(404, "not found") from None
    return Raw(200, data, PROJECT_IMAGE_TYPES.get(target.suffix.lower(), "image/png"))


def get_help_list(app, req):
    """A JSON array of {slug, title, order}. help/index.json (when present) sets titles and order."""
    files = _help_files()
    listed: list[dict] = []
    try:
        data = json.loads(resources.files("trigami.ui").joinpath("help", "index.json").read_text(encoding="utf-8"))
        listed = [d for d in data if isinstance(d, dict) and d.get("slug") in files] if isinstance(data, list) else []
    except (OSError, ValueError, ModuleNotFoundError):
        listed = []
    seen = {d["slug"] for d in listed}
    for i, slug in enumerate(sorted(files)):
        if slug not in seen:
            title = slug
            for line in files[slug].read_text(encoding="utf-8").splitlines():
                if line.startswith("#"):
                    title = line.lstrip("# ").strip() or slug
                    break
            listed.append({"slug": slug, "title": title, "order": 100 + i})
    return 200, [{"slug": d["slug"], "title": clean(str(d.get("title", d["slug"]))), "order": d.get("order", 100)}
                 for d in listed]


def get_help_page(app, req, slug):
    p = _help_files().get(slug)
    if p is None:
        raise ApiError(404, "no such help page")
    return Raw(200, p.read_bytes(), "text/markdown; charset=utf-8")


# ---- routing table -------------------------------------------------------------------------------------------
def _name(m) -> str:
    return unquote(m.group(1))


ROUTES: list[tuple[str, "re.Pattern[str]", object, bool]] = []  # (method, pattern, handler, takes_name)


def _route(method: str, pattern: str, fn, takes_name: bool = False) -> None:
    ROUTES.append((method, re.compile(pattern), fn, takes_name))


# build 46: before the generic /api/models/<name> routes, which would otherwise take /vision and /pin
_route("GET", r"/api/models/state", lambda app, req: _models.get_state(app, req))
_route("POST", r"/api/models/check", lambda app, req: _models.post_check(app, req, _body(req)))
_route("GET", r"/api/models/vision", lambda app, req: _models.get_vision(app, req))
_route("PUT", r"/api/models/vision", lambda app, req: _models.put_vision(app, req, _body(req)))
_route("PUT", r"/api/models/pin", lambda app, req: _models.put_pin(app, req, _body(req)))
_route("POST", r"/api/attachments", lambda app, req: _models.post_attachment(app, req, _body(req)))
_route("GET", r"/api/camera", lambda app, req: _models.get_camera(app, req))
_route("POST", r"/api/camera/start", lambda app, req: _models.post_camera_start(app, req, _body(req)))
_route("POST", r"/api/camera/stop", lambda app, req: _models.post_camera_stop(app, req))
_route("POST", r"/api/camera/frame", lambda app, req: _models.post_camera_frame(app, req, _body(req)))
_route("POST", r"/api/camera/save", lambda app, req: _models.post_camera_save(app, req, _body(req)))
_route("GET", r"/api/clip", lambda app, req: _models.get_clip(app, req))
_route("PUT", r"/api/clip", lambda app, req: _models.put_clip(app, req, _body(req)))
_route("POST", r"/api/clip/last", lambda app, req: _models.post_clip_last(app, req, _body(req)))
_route("GET", r"/api/state", get_state)
_route("POST", r"/api/run", post_run)
_route("POST", r"/api/compact", post_compact)
_route("GET", r"/api/model/wake", lambda app, req: _wake_api.get_wake(app, req))  # build 61: wake the model early
_route("POST", r"/api/model/wake", lambda app, req: _wake_api.post_wake(app, req))
_route("POST", r"/api/cancel", post_cancel)
_route("POST", r"/api/queue/edit", post_queue_edit)
_route("POST", r"/api/queue/remove", post_queue_remove)
_route("POST", r"/api/queue/send-now", post_queue_send_now)
_route("GET", r"/api/job", get_job)
_route("POST", r"/api/job/start", post_job_start)
_route("GET", r"/api/job/team", get_job_team)
_route("POST", r"/api/job/team/forget", post_job_team_forget)
_route("POST", r"/api/job/stop", post_job_stop)
_route("POST", r"/api/job/resume", post_job_resume)
_route("POST", r"/api/confirm", post_confirm)
_route("PUT", r"/api/windows-admin", put_windows_admin)
_route("DELETE", r"/api/windows-admin/remembered", delete_windows_admin_remembered)
_route("POST", r"/api/braveheart", post_braveheart)
_route("DELETE", r"/api/braveheart", delete_braveheart)
_route("GET", r"/api/braveheart/lines", get_bh_lines)
_route("PUT", r"/api/braveheart/lines", put_bh_lines)
_route("POST", r"/api/braveheart/lines/allow_all", post_bh_allow_all)
_route("POST", r"/api/braveheart/lines/defaults", post_bh_defaults)
_route("POST", r"/api/braveheart/installs", post_approve_installs)
_route("DELETE", r"/api/braveheart/installs", delete_approve_installs)
_route("POST", r"/api/model", post_model)
_route("GET", r"/api/models", get_models)
_route("PUT", r"/api/models/([^/]+)", put_model, True)
_route("DELETE", r"/api/models/([^/]+)", delete_model, True)
_route("POST", r"/api/models/([^/]+)/test", test_model, True)
_route("GET", r"/api/memory", lambda app, req: _memory.get_memory(app, req))
_route("PUT", r"/api/memory/([^/]+)", lambda app, req, n: _memory.put_memory(app, req, _body(req), n), True)
_route("POST", r"/api/memory/([^/]+)/clear", lambda app, req, n: _memory.post_clear(app, req, _body(req), n), True)
_route("GET", r"/api/share", lambda app, req: _share.get_share(app, req))
_route("PUT", r"/api/share", lambda app, req: _share.put_share(app, req, _body(req)))
_route("POST", r"/api/share/start", lambda app, req: _share.post_share_start(app, req))
_route("POST", r"/api/share/stop", lambda app, req: _share.post_share_stop(app, req))
_route("POST", r"/api/share/code", lambda app, req: _share.post_share_code(app, req))
_route("DELETE", r"/api/share/devices/([^/]+)", lambda app, req, n: _share.delete_device(app, req, n), True)
_route("GET", r"/api/worker", lambda app, req: _worker.get_worker(app, req))
_route("PUT", r"/api/worker", lambda app, req: _worker.put_worker(app, req, _body(req)))
_route("GET", r"/api/mcp", lambda app, req: _mcp.get_mcp(app, req))
_route("PUT", r"/api/mcp/allow", lambda app, req: _mcp.put_allow(app, req, _body(req)))
_route("PUT", r"/api/mcp/servers/([^/]+)", lambda app, req, n: _mcp.put_server(app, req, _body(req), n), True)
_route("DELETE", r"/api/mcp/servers/([^/]+)", lambda app, req, n: _mcp.delete_server(app, req, n), True)
_route("POST", r"/api/mcp/servers/([^/]+)/approve", lambda app, req, n: _mcp.post_approve(app, req, _body(req), n), True)
_route("POST", r"/api/mcp/servers/([^/]+)/enable", lambda app, req, n: _mcp.post_enable(app, req, _body(req), n), True)
_route("POST", r"/api/mcp/servers/([^/]+)/test", lambda app, req, n: _mcp.post_test(app, req, n), True)
_route("PUT", r"/api/mcp/servers/([^/]+)/secret", lambda app, req, n: _mcp.put_secret(app, req, _body(req), n), True)
_route("PUT", r"/api/mcp/servers/([^/]+)/tools", lambda app, req, n: _mcp.put_tools(app, req, _body(req), n), True)
_route("GET", r"/api/mcp/servers/([^/]+)/log", lambda app, req, n: _mcp.get_log(app, req, n), True)
_route("GET", r"/api/mcp/catalog", lambda app, req: _mcp.get_catalog(app, req))
_route("POST", r"/api/mcp/catalog/add", lambda app, req: _mcp.post_catalog_add(app, req, _body(req)))
_route("POST", r"/api/mcp/parse", lambda app, req: _mcp.post_parse(app, req, _body(req)))
_route("POST", r"/api/mcp/import", lambda app, req: _mcp.post_import(app, req, _body(req)))
_route("GET", r"/api/mcp/claude-desktop", lambda app, req: _mcp.get_claude_desktop(app, req))
_route("GET", r"/api/mcp/install-runner", lambda app, req: _mcp.get_install_runner(app, req))
_route("POST", r"/api/mcp/install-runner", lambda app, req: _mcp.post_install_runner(app, req, _body(req)))
_route("GET", r"/api/extensions", lambda app, req: _ext.get_extensions(app, req))
_route("PUT", r"/api/extensions/theme", lambda app, req: _ext.put_theme(app, req, _body(req)))
_route("GET", r"/api/license", lambda app, req: _license.get_license(app, req))
_route("POST", r"/api/license/activate", lambda app, req: _license.post_activate(app, req, _body(req)))
_route("POST", r"/api/license/trial", lambda app, req: _license.post_trial(app, req))
_route("POST", r"/api/license/check", lambda app, req: _license.post_check(app, req))
_route("POST", r"/api/license/deactivate", lambda app, req: _license.post_deactivate(app, req, _body(req)))
_route("GET", r"/api/extensions/([^/]+)/panels/([^/]+)", lambda app, req: _ext.get_panel(app, req, *_ext.path_parts(req, 3, 5)))
_route("POST", r"/api/extensions/([^/]+)/providers/([^/]+)/add", lambda app, req: _ext.post_provider_add(app, req, _body(req), *_ext.path_parts(req, 3, 5)))
_route("DELETE", r"/api/extensions/([^/]+)", lambda app, req, n: _ext.delete_extension(app, req, n), True)
_route("POST", r"/api/extensions/([^/]+)/acknowledge", lambda app, req, n: _ext.post_acknowledge(app, req, _body(req), n), True)
_route("POST", r"/api/extensions/([^/]+)/enable", lambda app, req, n: _ext.post_enable(app, req, _body(req), n), True)
_route("POST", r"/api/sandbox/network", lambda app, req: _sbxnet.post_setup(app, req, _body(req)))
_route("GET", r"/api/adminhelper", lambda app, req: _adminhelper.get_status(app, req))
_route("POST", r"/api/adminhelper/install", lambda app, req: _adminhelper.post_install(app, req, _body(req)))
_route("POST", r"/api/adminhelper/remove", lambda app, req: _adminhelper.post_remove(app, req, _body(req)))
_route("GET", r"/api/tool-folders", lambda app, req: _toolfolders.get_tool_folders(app, req))
_route("POST", r"/api/tool-folders/add", lambda app, req: _toolfolders.post_add(app, req, _body(req)))
_route("POST", r"/api/tool-folders/remove", lambda app, req: _toolfolders.post_remove(app, req, _body(req)))
_route("POST", r"/api/tool-folders/find", lambda app, req: _toolfolders.post_find(app, req))
_route("GET", r"/api/eyes", lambda app, req: _eyes.get_eyes(app, req))
_route("GET", r"/api/eyes/windows", lambda app, req: _eyes.get_windows(app, req))
_route("POST", r"/api/eyes/start", lambda app, req: _eyes.post_start(app, req, _body(req)))
_route("POST", r"/api/eyes/stop", lambda app, req: _eyes.post_stop(app, req))
_route("POST", r"/api/eyes/pause", lambda app, req: _eyes.post_pause(app, req, _body(req)))
_route("PUT", r"/api/eyes/settings", lambda app, req: _eyes.put_settings(app, req, _body(req)))
_route("POST", r"/api/eyes/cloud", lambda app, req: _eyes.post_cloud(app, req, _body(req)))
_route("DELETE", r"/api/eyes/recordings", lambda app, req: _eyes.delete_recordings(app, req))
_route("GET", r"/api/outcomes", lambda app, req: _outcomes(app, settings_only=req.query.get("settings") == "1"))
_route("PUT", r"/api/outcomes", lambda app, req: _outcomes(app, _body(req)))
_route("GET", r"/api/usage", lambda app, req: _usage.get_usage(app, req))
_route("GET", r"/api/usage/projects", lambda app, req: _usage.get_projects(app, req))
_route("GET", r"/api/usage/project", lambda app, req: _usage.get_project(app, req))
_route("GET", r"/api/usage/csv", lambda app, req: _usage.get_csv(app, req))
_route("GET", r"/api/usage/prices", lambda app, req: _usage.get_prices(app, req))
_route("PUT", r"/api/usage/prices", lambda app, req: _usage.put_prices(app, req, _body(req)))
_route("DELETE", r"/api/usage/prices", lambda app, req: _usage.delete_prices(app, req))
_route("GET", r"/api/fallback", lambda app, req: _fallback.get_fallback(app, req))
_route("PUT", r"/api/fallback", lambda app, req: _fallback.put_fallback(app, req, _body(req)))
_route("GET", r"/api/api-spend", lambda app, req: _fallback.get_api_spend(app, req))
_route("PUT", r"/api/api-spend", lambda app, req: _fallback.put_api_spend(app, req, _body(req)))
_route("POST", r"/api/fallback/presets/([^/]+)", lambda app, req, n: _fallback.post_add_preset(app, req, _body(req), n), True)
_route("POST", r"/api/fallback/setup/([^/]+)", lambda app, req, n: _fallback.post_setup(app, req, _body(req), n), True)
_route("PUT", r"/api/fallback/keys/([^/]+)", lambda app, req, n: _fallback.put_key(app, req, _body(req), n), True)
_route("DELETE", r"/api/fallback/keys/([^/]+)", lambda app, req, n: _fallback.delete_key(app, req, n), True)
_route("POST", r"/api/fallback/check/([^/]+)", lambda app, req, n: _fallback.post_check(app, req, n), True)
_route("GET", r"/api/full-log", lambda app, req: _fallback.get_full_log(app, req))
_route("DELETE", r"/api/full-log", lambda app, req: _fallback.delete_full_log(app, req))
_route("POST", r"/api/fallback/claude/start", lambda app, req: _fallback.post_claude_start(app, req, _body(req)))
_route("GET", r"/api/fallback/claude/status", lambda app, req: _fallback.get_claude_status(app, req))
_route("POST", r"/api/fallback/claude/cancel", lambda app, req: _fallback.post_claude_cancel(app, req))
_route("POST", r"/api/fallback/chatgpt/start", lambda app, req: _fallback.post_chatgpt_start(app, req, _body(req)))
_route("GET", r"/api/fallback/chatgpt/status", lambda app, req: _fallback.get_chatgpt_status(app, req))
_route("POST", r"/api/fallback/chatgpt/cancel", lambda app, req: _fallback.post_chatgpt_cancel(app, req))
_route("POST", r"/api/fallback/chatgpt/use", lambda app, req: _fallback.post_chatgpt_use(app, req, _body(req)))
_route("POST", r"/api/fallback/chatgpt/welcomed", lambda app, req: _fallback.post_chatgpt_welcomed(app, req))
_route("POST", r"/api/fallback/chatgpt/signout", lambda app, req: _fallback.post_chatgpt_signout(app, req, _body(req)))
_route("GET", r"/api/fallback/chatgpt/models", lambda app, req: _fallback.get_chatgpt_models(app, req))
_route("POST", r"/api/fallback/chatgpt/model", lambda app, req: _fallback.post_chatgpt_model(app, req, _body(req)))
_route("GET", r"/api/rig", lambda app, req: _setup.get_rig(app, req))
_route("GET", r"/api/setup/scan", lambda app, req: _setup.get_scan(app, req))
_route("POST", r"/api/setup/scan", lambda app, req: _setup.post_scan(app, req))
_route("GET", r"/api/setup/catalog", lambda app, req: _setup.get_catalog(app, req))
_route("GET", r"/api/setup/fit", lambda app, req: _setup.get_fit(app, req))
_route("GET", r"/api/setup/engines", lambda app, req: _setup.get_engines(app, req))
_route("GET", r"/api/setup/picks", lambda app, req: _setup.get_picks(app, req))
_route("GET", r"/api/setup/detect", lambda app, req: _setup.get_detect(app, req))
_route("POST", r"/api/setup/plan", lambda app, req: _setup.post_plan(app, req, _body(req)))
_route("POST", r"/api/setup/register", lambda app, req: _setup.post_register(app, req, _body(req)))
_route("GET", r"/api/setup/recommended", lambda app, req: _setup.get_recommended(app, req))
_route("GET", r"/api/basalt", lambda app, req: _setup.get_basalt(app, req))
_route("POST", r"/api/basalt/start", lambda app, req: _setup.post_basalt_start(app, req, _body(req)))
_route("POST", r"/api/basalt/cancel", lambda app, req: _setup.post_basalt_cancel(app, req))
_route("GET", r"/api/rig/score", lambda app, req: _score.get_info(app, req))
_route("POST", r"/api/rig/score/run", lambda app, req: _score.post_run(app, req, _body(req)))
_route("GET", r"/api/rig/score/status", lambda app, req: _score.get_status(app, req))
_route("POST", r"/api/rig/score/cancel", lambda app, req: _score.post_cancel(app, req))
_route("GET", r"/api/rig/score/history", lambda app, req: _score.get_history(app, req))
_route("GET", r"/api/rig/score/compare", lambda app, req: _score.get_compare(app, req))
_route("GET", r"/api/rig/score/runs/([^/]+)", lambda app, req, n: _score.get_one(app, req, n), True)
_route("DELETE", r"/api/rig/score/runs/([^/]+)", lambda app, req, n: _score.delete_one(app, req, n), True)
_route("GET", r"/api/remote", lambda app, req: _remote.get_remote(app, req))
_route("PUT", r"/api/remote/hosts/([^/]+)", lambda app, req, n: _remote.put_host(app, req, _body(req), n), True)
_route("DELETE", r"/api/remote/hosts/([^/]+)", lambda app, req, n: _remote.delete_host(app, req, n), True)
_route("POST", r"/api/remote/hosts/([^/]+)/test", lambda app, req, n: _remote.post_test(app, req, _body(req), n), True)
_route("POST", r"/api/remote/hosts/([^/]+)/forget", lambda app, req, n: _remote.post_forget(app, req, n), True)
_route("POST", r"/api/remote/hosts/([^/]+)/enable", lambda app, req, n: _remote.post_enable(app, req, _body(req), n), True)
_route("PUT", r"/api/remote/hosts/([^/]+)/password", lambda app, req, n: _remote.put_password(app, req, _body(req), n), True)
_route("GET", r"/api/wisdom", lambda app, req: _wisdom.get_wisdom(app, req))  # build 61, item 11
_route("GET", r"/api/wisdom/export", lambda app, req: _wisdom.get_export(app, req))
_route("POST", r"/api/wisdom/edit", lambda app, req: _wisdom.post_edit(app, req, _body(req)))
_route("POST", r"/api/wisdom/delete", lambda app, req: _wisdom.post_delete(app, req, _body(req)))
_route("POST", r"/api/wisdom/restore", lambda app, req: _wisdom.post_restore(app, req, _body(req)))
_route("POST", r"/api/wisdom/approve", lambda app, req: _wisdom.post_approve(app, req, _body(req)))  # review H1a: this computer's screen only
_route("POST", r"/api/wisdom/remote-approve", lambda app, req: _wisdom.post_remote_setting(app, req, _body(req)))  # build 62: the switch for approving from other devices
_route("POST", r"/api/wisdom/enable", lambda app, req: _wisdom.post_enable(app, req, _body(req)))
_route("POST", r"/api/wisdom/builtin", lambda app, req: _wisdom.post_builtin(app, req, _body(req)))
# build 64 (Wisdom 2): typed lessons, corrections, thumbs, pins, settings, the changes list and packs
_route("POST", r"/api/wisdom/add", lambda app, req: _wisdom.post_add(app, req, _body(req)))
_route("POST", r"/api/wisdom/correction", lambda app, req: _wisdom.post_correction(app, req, _body(req)))
_route("POST", r"/api/wisdom/feedback", lambda app, req: _wisdom.post_feedback(app, req, _body(req)))
_route("POST", r"/api/wisdom/pin", lambda app, req: _wisdom.post_pin(app, req, _body(req)))
_route("GET", r"/api/wisdom/settings", lambda app, req: _wisdom.get_settings(app, req))
_route("POST", r"/api/wisdom/settings", lambda app, req: _wisdom.post_settings(app, req, _body(req)))
_route("GET", r"/api/wisdom/changes", lambda app, req: _wisdom.get_changes(app, req))
_route("POST", r"/api/wisdom/undo", lambda app, req: _wisdom.post_undo(app, req, _body(req)))
_route("POST", r"/api/wisdom/export-pack", lambda app, req: _wisdom.post_export_pack(app, req, _body(req)))
_route("POST", r"/api/wisdom/import-pack", lambda app, req: _wisdom.post_import_pack(app, req, _body(req)))
# build 65 (1.12.0): skills. Writes are for this computer's screen; a text-only skill can be approved from another device with a phone tap.
# build 83 (1.19.0): the update check and one-click update. Install is this computer's own screen only (localaccess.STRICT_ALWAYS "update:install").
_route("GET", r"/api/update", lambda app, req: _update.get_update(app, req))
_route("POST", r"/api/update/check", lambda app, req: _update.post_check(app, req))
_route("PUT", r"/api/update/settings", lambda app, req: _update.put_settings(app, req, _body(req)))
_route("POST", r"/api/update/later", lambda app, req: _update.post_later(app, req, _body(req)))
_route("POST", r"/api/update/skip", lambda app, req: _update.post_skip(app, req, _body(req)))
_route("POST", r"/api/update/install", lambda app, req: _update.post_install(app, req, _body(req)))
_route("POST", r"/api/update/cancel", lambda app, req: _update.post_cancel(app, req))
_route("POST", r"/api/update/dismiss", lambda app, req: _update.post_dismiss(app, req))
_route("GET", r"/api/tripwire", lambda app, req: _tripwire.get_tripwire(app, req))
_route("POST", r"/api/tripwire/approve", lambda app, req: _tripwire.post_approve(app, req, _body(req)))
_route("POST", r"/api/tripwire/delete", lambda app, req: _tripwire.post_delete(app, req, _body(req)))
_route("POST", r"/api/tripwire/trust-restore", lambda app, req: _tripwire.post_trust_restore(app, req, _body(req)))
_route("GET", r"/api/skills", lambda app, req: _skills.get_skills(app, req))
_route("GET", r"/api/skills/changes", lambda app, req: _skills.get_changes(app, req))
# build 66 (1.12.1): the skill draft pass (before the generic /api/skills/<name> route)
_route("GET", r"/api/skills/offers", lambda app, req: _skills.get_offers(app, req))
_route("GET", r"/api/skills/settings", lambda app, req: _skills.get_draft_settings(app, req))
_route("POST", r"/api/skills/settings", lambda app, req: _skills.post_draft_settings(app, req, _body(req)))
_route("POST", r"/api/skills/draft", lambda app, req: _skills.post_draft(app, req, _body(req)))
_route("POST", r"/api/skills/offer/dismiss", lambda app, req: _skills.post_offer_dismiss(app, req, _body(req)))
for _verb in ("add", "edit", "approve", "retire", "delete", "pin", "import", "restore", "undo"):
    _route("POST", rf"/api/skills/{_verb}", (lambda v: lambda app, req: getattr(_skills, "post_" + v)(app, req, _body(req)))(_verb))
_route("GET", r"/api/skills/([^/]+)/file", lambda app, req, n: _skills.get_file(app, req, n), True)
_route("GET", r"/api/skills/([^/]+)/export", lambda app, req, n: _skills.get_export(app, req, n), True)
_route("GET", r"/api/skills/([^/]+)", lambda app, req, n: _skills.get_skill(app, req, n), True)
# build 64: Memory notes (the screen's Add box, /remember, pin, edit, delete) and the clean-up buttons; all local-only
_route("POST", r"/api/memory/remember", lambda app, req: _memory.post_remember(app, req, _body(req)))
_route("POST", r"/api/memory/fact", lambda app, req: _memory.add_fact(app, req, _body(req)))
_route("POST", r"/api/memory/fact/([^/]+)/pin", lambda app, req, n: _memory.post_pin(app, req, _body(req), n), True)
_route("POST", r"/api/memory/fact/([^/]+)/edit", lambda app, req, n: _memory.post_fact_edit(app, req, _body(req), n), True)
_route("POST", r"/api/memory/fact/([^/]+)/confirm", lambda app, req, n: _memory.post_fact_confirm(app, req, _body(req), n), True)
_route("POST", r"/api/memory/fact/([^/]+)/delete", lambda app, req, n: _memory.post_fact_delete(app, req, _body(req), n), True)
_route("POST", r"/api/memory/forget-chats", lambda app, req: _memory.post_forget_chats(app, req, _body(req)))
_route("POST", r"/api/memory/forget-everything", lambda app, req: _memory.post_forget_everything(app, req, _body(req)))
# build 64: reference pictures and trusted cameras (all local-only)
_route("GET", r"/api/memory/pictures", lambda app, req: _memory.get_pictures(app, req))
_route("POST", r"/api/memory/picture", lambda app, req: _memory.remember_picture(app, req, _body(req)))
_route("GET", r"/api/memory/picture/([^/]+)/file", lambda app, req, n: _memory.get_picture_file(app, req, n), True)
_route("POST", r"/api/memory/picture/([^/]+)/delete", lambda app, req, n: _memory.post_picture_delete(app, req, _body(req), n), True)
_route("POST", r"/api/memory/picture/([^/]+)/pin", lambda app, req, n: _memory.post_picture_pin(app, req, _body(req), n), True)
_route("POST", r"/api/memory/pictures/forget-name", lambda app, req: _memory.post_picture_forget_name(app, req, _body(req)))
_route("POST", r"/api/memory/camera/add", lambda app, req: _memory.put_camera(app, req, _body(req)))
_route("POST", r"/api/memory/camera/remove", lambda app, req: _memory.post_camera_remove(app, req, _body(req)))
_route("GET", r"/api/remote/settings", lambda app, req: _remote.get_settings(app, req))
_route("PUT", r"/api/remote/settings", lambda app, req: _remote.put_settings(app, req, _body(req)))
_route("POST", r"/api/remote/setup", lambda app, req: _remote.post_setup(app, req, _body(req)))
_route("GET", r"/api/remote/scratch", lambda app, req: _remote.get_scratch(app, req))
_route("POST", r"/api/remote/scratch/remove", lambda app, req: _remote.post_scratch_remove(app, req, _body(req)))
_route("GET", r"/api/pair/hosts", lambda app, req: _share.get_pair_hosts(app, req))
_route("POST", r"/api/pair", lambda app, req: _share.post_pair(app, req, _body(req)))
_route("GET", r"/api/pair/status/([^/]+)", lambda app, req, n: _share.get_pair_status(app, req, n), True)
_route("GET", r"/api/project-file", get_project_file)
_route("GET", r"/api/projects", get_projects)
_route("POST", r"/api/projects", post_projects)
_route("POST", r"/api/projects/check", post_project_check)
_route("POST", r"/api/projects/pick-folder", post_pick_folder)
_route("GET", r"/api/projects/([^/]+)", get_project_one, True)
_route("PUT", r"/api/projects/([^/]+)", put_project_one, True)
_route("DELETE", r"/api/projects/([^/]+)", delete_project_one, True)
_route("POST", r"/api/projects/([^/]+)/activate", post_project_activate, True)
_route("PUT", r"/api/projects/([^/]+)/access", put_project_access, True)
_route("POST", r"/api/project", post_project)
_route("GET", r"/api/chats", get_chats)
_route("POST", r"/api/chats/new", post_chat_new)
_route("GET", r"/api/chats/([^/]+)", get_chat_one, True)
_route("PUT", r"/api/chats/([^/]+)", put_chat_one, True)
_route("DELETE", r"/api/chats/([^/]+)", delete_chat_one, True)
_route("POST", r"/api/chats/([^/]+)/open", post_chat_open, True)
_route("POST", r"/api/chats/([^/]+)/seen", post_chat_seen, True)
_route("GET", r"/api/policy", get_policy)
_route("PUT", r"/api/policy", put_policy)
_route("GET", r"/api/fs", get_fs)
_route("POST", r"/api/fs/mkdir", post_fs_mkdir)
_route("GET", r"/api/tools", get_tools)
_route("POST", r"/api/tools", post_tools)
_route("GET", r"/api/ui", get_ui)
_route("PUT", r"/api/ui", put_ui)
_route("GET", r"/api/advanced", get_advanced)
_route("PUT", r"/api/advanced", put_advanced)
_route("POST", r"/api/focus", post_focus)
_route("GET", r"/api/audit", get_audit)
_route("GET", r"/api/about", get_about)
_route("GET", r"/api/help", get_help_list)
# The older one-segment path also hosts the help ladder's settings and run APIs.
_route("GET", r"/api/help/pages/([^/]+)", get_help_page, True)
_route("GET", r"/api/help/([^/]+)", get_help_page, True)


# ---- Settings > Connections: the Trigami browser extension (build 51). The extension's own calls are /api/ext/*, handled in server.py
_route("GET", r"/api/browsers", lambda app, req: _extb.get_browsers(app, req))
_route("PUT", r"/api/browsers", lambda app, req: _extb.put_browsers(app, req, _body(req)))
_route("POST", r"/api/browsers/pair", lambda app, req: _extb.post_pair(app, req, _body(req)))
_route("GET", r"/api/browsers/status", lambda app, req: _extb.get_status(app, req))
_route("DELETE", r"/api/browsers/pair", lambda app, req: _extb.delete_pair(app, req))
_route("POST", r"/api/browsers/save-extension", lambda app, req: _extb.post_save_extension(app, req))
_route("POST", r"/api/browsers/stop", lambda app, req: _extb.post_stop(app, req))
_route("DELETE", r"/api/browsers/([^/]+)", lambda app, req, n: _extb.delete_browser(app, req, n), True)
# ---- phone approvals (M6): one block --------------------------------------------------------------
_route("GET", r"/api/phone", lambda app, req: _phone.get_phone(app, req))
_route("PUT", r"/api/phone", lambda app, req: _phone.put_phone(app, req, _body(req)))
_route("DELETE", r"/api/phone", lambda app, req: _phone.delete_phone(app, req))
_route("PUT", r"/api/phone/token", lambda app, req: _phone.put_token(app, req, _body(req)))
_route("POST", r"/api/phone/pair", lambda app, req: _phone.post_pair_start(app, req))
_route("POST", r"/api/phone/pair/confirm", lambda app, req: _phone.post_pair_confirm(app, req))
_route("DELETE", r"/api/phone/pair", lambda app, req: _phone.delete_pair(app, req))
_route("POST", r"/api/phone/test", lambda app, req: _phone.post_test(app, req))
# the console on a phone (Settings > Phone and alerts): QR pairing, one block
_route("GET", r"/api/phone/console", lambda app, req: _console.get_console(app, req))
_route("POST", r"/api/phone/console/pair", lambda app, req: _console.post_pair(app, req))
_route("DELETE", r"/api/phone/console/pair", lambda app, req: _console.delete_pair(app, req))
# the switch "Trust devices on my home network" (build 67)
_route("GET", r"/api/safety/home_trust", lambda app, req: _safety.get_home_trust(app, req))
_route("POST", r"/api/safety/home_trust", lambda app, req: _safety.post_home_trust(app, req, _body(req)))
# notifications (build 44): web push devices, settings, tests. /api/notify/* is open to a paired non-Pro remote device.
_route("GET", r"/api/notify/vapid", lambda app, req: _notify.get_vapid(app, req))
_route("GET", r"/api/notify/devices", lambda app, req: _notify.get_devices(app, req))
_route("POST", r"/api/notify/devices", lambda app, req: _notify.post_device(app, req, _body(req)))
_route("DELETE", r"/api/notify/devices/([^/]+)", lambda app, req, did: _notify.delete_device(app, req, did), True)
_route("GET", r"/api/notify/settings", lambda app, req: _notify.get_settings(app, req))
_route("POST", r"/api/notify/settings", lambda app, req: _notify.post_settings(app, req, _body(req)))
_route("POST", r"/api/notify/test/([^/]+)", lambda app, req, ch: _notify.post_test(app, req, ch), True)
_route("GET", r"/api/autostart", lambda app, req: _autostart.get_autostart(app, req))
_route("POST", r"/api/autostart", lambda app, req: _autostart.post_autostart(app, req, _body(req)))


def dispatch(app, req: Request):
    """Run the matching handler. Returns (status, object) or a Raw; raises ApiError."""
    path_known = False
    for method, pattern, fn, takes_name in ROUTES:
        m = pattern.fullmatch(req.path)
        if not m:
            continue
        path_known = True
        if method != req.method:
            continue
        return fn(app, req, _name(m)) if takes_name else fn(app, req)
    if path_known:
        raise ApiError(405, "method not allowed")
    raise ApiError(404, "not found")


# ---- plug-in routes (build 69, package A0) ------------------------------------------------------------------------
# A module listed in PLUGIN_MODULES may sit next to this file and export
#     ROUTES = [(method, path_regex, handler), (method, path_regex, handler, flags), ...]
# `handler(app, req)` (or `handler(app, req, name)` with the flag "takes_name": the first capture group, unquoted) returns what a
# built-in handler returns. `flags` is a tuple or set of words: "remote_ok" and "takes_name". Nothing else is allowed.
# What a plug-in route gets, with no way to switch it off:
#   * the session token and the remote-device Pro gate: both are applied by server.py to every /api/ path before `dispatch`;
#   * "this computer's own screen" (localaccess.require_local, strict name; since build 73 also a trusted home-network device, except
#     what localaccess.STRICT_ALWAYS names, and GET only where localaccess.HOME_READS lists it)
#     unless the route says "remote_ok". A remote_ok route is still token-gated and still behind the Pro gate.
# A module that is not there is skipped silently; one that is broken, or a route that breaks these rules, is skipped and logged.
PLUGIN_MODULES = ("skills_api", "diag_api", "offers_api", "projects_api", "schedule_api", "telegram_api", "undo_api", "voice_api", "vault_api",
                  "projectfiles_api", "runfiles_api", "desktop_api", "graph_api", "office_api", "catalog_api", "shelf_api", "help_api", "sharing_api")
_PLUGIN_FLAGS = frozenset({"remote_ok", "takes_name"})
_PLUGIN_PATH = re.compile(r"/api(?:/(?:[a-z0-9_-]+|\(\[\^/\]\+\)))+")  # literal words and ([^/]+) only: no other regex


def _plugin_handler(modname: str, method: str, path: str, fn, remote_ok: bool):
    """The handler as registered: the local-only check first (unless remote_ok), then the plug-in's own."""
    if remote_ok:
        return fn
    what = f"{method} {path}"

    def guarded(app, req, *name):
        from . import localaccess
        localaccess.require_local(app, localaccess.strict("plugin." + modname, what), {"path": req.path})
        return fn(app, req, *name)
    return guarded


def _plugin_entry(modname: str, entry, table) -> tuple | None:
    if not isinstance(entry, (tuple, list)) or len(entry) not in (3, 4):
        raise ValueError("a route is (method, path, handler) or (method, path, handler, flags)")
    method, path, fn = entry[:3]
    flags = frozenset(entry[3]) if len(entry) == 4 and entry[3] else frozenset()
    if method not in ("GET", "POST", "PUT", "DELETE"):
        raise ValueError(f"method {method!r} is not allowed")
    if not isinstance(path, str) or not _PLUGIN_PATH.fullmatch(path):
        raise ValueError(f"path {path!r}: only /api/ plus lowercase words and ([^/]+) are allowed")
    if not callable(fn):
        raise ValueError("the handler is not callable")
    if not flags <= _PLUGIN_FLAGS:
        raise ValueError(f"unknown flags {sorted(flags - _PLUGIN_FLAGS)}")
    if "takes_name" in flags and "([^/]+)" not in path:
        raise ValueError("takes_name needs a ([^/]+) in the path")
    if path == "/api/events" or path.startswith(("/api/notify/", "/api/ext/")):
        raise ValueError(f"{path} belongs to the server itself (notify, extension and event stream paths are not for plug-ins)")
    sample = path.replace("([^/]+)", "x")
    compiled = re.compile(path)
    literal = "(" not in path
    for m, pat, _f, named in table:
        if m != method:
            continue
        if pat.pattern == path or (not named and pat.fullmatch(sample)):
            raise ValueError(f"{method} {path} is already a route")
        # A plug-in pattern must not swallow a built-in route: it is refused when it fully matches the built-in's literal path or its
        # sample (capture groups as "x"). Only a pure literal path may take a built-in capture group's place (/api/projects/search).
        if literal and "(" in pat.pattern:
            continue
        if compiled.fullmatch(pat.pattern.replace("([^/]+)", "x")):
            raise ValueError(f"{method} {path} would shadow the built-in route {pat.pattern}")
    return method, compiled, _plugin_handler(modname, method, path, fn, "remote_ok" in flags), "takes_name" in flags


def load_plugin_routes(names=PLUGIN_MODULES, table=None, package: str = "trigami.ui") -> int:
    """Register the routes of every plug-in module that exists. They go IN FRONT of the built-in table so a plug-in path such as
    /api/projects/search is not taken by the generic /api/projects/<id> route (an exact built-in path is refused above). Returns the
    number of routes added."""
    import importlib
    table = ROUTES if table is None else table
    added: list = []
    for name in names:
        full = f"{package}.{name}"
        try:
            mod = importlib.import_module(full)
        except ModuleNotFoundError as exc:
            if exc.name == full:
                continue  # not built yet: fine, silently
            _pluginlog.warn(f"plug-in {name} did not load: {type(exc).__name__}")
            continue
        except Exception as exc:  # noqa: BLE001  (a broken plug-in must not stop the app)
            _pluginlog.warn(f"plug-in {name} did not load: {type(exc).__name__}")
            continue
        for entry in list(getattr(mod, "ROUTES", None) or ()):
            try:
                row = _plugin_entry(name, entry, table + added)
            except Exception as exc:  # noqa: BLE001
                _pluginlog.warn(f"plug-in {name}: route skipped: {exc}")
                continue
            added.append(row)
    table[0:0] = added
    return len(added)


load_plugin_routes()
ROUTE_PATHS_FOR_TESTS = [p.pattern for _m, p, _f, _n in ROUTES]
