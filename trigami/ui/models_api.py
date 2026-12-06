"""GUI routes for models, pictures, the camera and the Clip key (build 46, docs/GUI_API.md, ARCHITECTURE 1.35)."""

from __future__ import annotations

import base64
import binascii

from .. import abilities, attachments, camera as cam, modelbroker
from ..cli import clean
from ..eyes import config as eyes_config
from ..tuning import is_hosted, is_local_host
from .store import ApiError

MAX_B64 = 17_000_000  # about 12 MB of picture


# ---- the broker on the app -------------------------------------------------------------------------------------

def broker(app) -> modelbroker.ModelBroker:
    b = getattr(app, "model_broker", None)
    if b is None:
        b = modelbroker.ModelBroker(
            app.home, lambda: app.registry()[0], main_name=lambda: app.model or "",
            see_models=lambda: eyes_config.load(app.home).see_models, trust_env=app.trust_env,
            note=lambda text: _note(app, text),
            private=lambda: bool(getattr(app.settings_for(), "private_mode", False)))
        app.model_broker = b
    return b


def _note(app, text: str) -> None:
    try:
        app.bus.publish("agent", {"run": app.run_id or "", "kind": "warning", "data": {"message": clean(text)}})
    except Exception:
        pass


def camera_session(app) -> cam.CameraSession:
    c = getattr(app, "camera", None)
    if c is None:
        c = cam.CameraSession()
        app.camera = c
    return c


def camera_view(app) -> dict:
    c = camera_session(app)
    if c.expire():
        _publish_camera(app)
    return c.view()


def _publish_camera(app) -> None:
    v = camera_session(app).view()
    try:
        app.bus.publish("camera", {"on": v["on"], "source": v["source"]})
    except Exception:
        pass


def _audit(app, kind: str, data: dict) -> None:
    try:
        from ..audit import AuditLog
        from ..config import audit_log_path
        AuditLog(audit_log_path(app.home)).record(kind, data, verdict="allow", auto_allowed=False, confirmed=True)
    except Exception:
        pass


def _local_only(app, what: str) -> None:
    from .mcp_api import _local_only as lo
    lo(app, what, {})


# ---- model state and pins --------------------------------------------------------------------------------------

def _pins(app) -> dict:
    rec = app.chats.record
    proj = app.projects.active() or {}
    return {"chat": (rec or {}).get("pin_model", "") or "", "project": proj.get("model", "") or ""}


def get_state(app, req):
    b = broker(app)
    reg, _err, _path = app.registry()
    main = reg.get(app.model or "")
    pins = _pins(app)
    rows = []
    from . import mainmodel  # build 69 (item 84): the picker never offers a backup (fallback-only) model, except the one in use
    fb = mainmodel.fallback_names(app.config, reg)
    nxt = mainmodel.next_run(app, reg)["name"]
    for st in b.states():
        if st.get("name") in fb and st.get("name") not in (app.model, nxt):
            continue
        st = dict(st)
        st["fallback_only"] = st.get("name") in fb
        st["pinned_chat"] = pins["chat"] == st["name"]
        st["pinned_project"] = pins["project"] == st["name"]
        rows.append(st)
    ventry = b.vision_entry(main) if main is not None else None
    strategy = b.strategy_for(ventry, main) if ventry is not None and main is not None else "side_by_side"
    return 200, {
        "main": app.model, "next_model": mainmodel.next_run(app, reg), "models": rows, "route": b.image_route(main) if main is not None else "none", "pin": pins,
        "vision": {"model": ventry.name if ventry else None, "strategy_now": strategy,
                   "device_warning": b.device_problem(ventry, main) if ventry is not None else ""},
    }


def post_check(app, req, body):
    _local_only(app, "model_check")
    name = body.get("name")
    reg, _e, _p = app.registry()
    if not isinstance(name, str) or name not in reg:
        raise ApiError(400, "unknown model")
    see = eyes_config.load(app.home).see_models
    a = abilities.detect(reg[name], app.home, see, trust_env=app.trust_env, force=True)
    return 200, {"name": name, **a.to_dict()}


def _vision_view(app) -> dict:
    b = broker(app)
    reg, _e, _p = app.registry()
    main = reg.get(app.model or "")
    s = b.settings()
    cands = []
    for e in reg.values():
        a = b.abilities_of(e)
        if a.vision == "yes" and (main is None or e.name != main.name):
            cands.append({"name": e.name, "sees": a.vision, "device": e.device,
                          "local": is_local_host(e.base_url) and not is_hosted(e) and not e.pair})
    auto = b.vision_entry(main, modelbroker.VisionSettings(**{**s.to_dict(), "model": ""}))  # what Auto would pick
    ventry = b.vision_entry(main) if main is not None else None
    return {"settings": s.to_dict(), "candidates": cands, "auto_choice": auto.name if auto else None,
            "strategy_now": b.strategy_for(ventry, main) if ventry is not None and main is not None else "side_by_side",
            "free_ram_gb": _round(modelbroker.free_ram_gb()),
            "device_warning": b.device_problem(ventry, main) if ventry is not None and main is not None else "",
            "recommended": modelbroker.recommend_vision(modelbroker.total_ram_gb())}


def _round(v):
    return None if v is None else round(v, 1)


def get_vision(app, req):
    return 200, _vision_view(app)


def put_vision(app, req, body):
    _local_only(app, "vision_settings")
    raw = body.get("settings", body)
    try:
        s = modelbroker.check_settings(raw)
    except modelbroker.SettingsError as exc:
        raise ApiError(400, clean(exc)) from None
    reg, _e, _p = app.registry()
    if s.model and s.model not in reg:
        raise ApiError(400, "unknown model")
    if s.device == "gpu" and not s.gpu_ok:
        raise ApiError(400, "A vision model on a graphics card slows your main model by about 40 percent. "
                            "Confirm that you want this, or use the CPU.")
    modelbroker.save_settings(app.home, s)
    b = broker(app)
    b.start_warm()  # "Always loaded" starts keeping it warm; any other mode stops that
    return 200, _vision_view(app)


COSTLY_WORDS = ("{name} is a sign-in or backup model: tasks that use it spend your Claude or ChatGPT plan or your backup "
                "account. Choose it on this computer's own screen and confirm.")


def check_costly(app, name: object, confirm: object, *, exempt_main: bool = True) -> None:
    """Build 69 (review): a model that is fallback-only (a sign-in program or account, or a backup preset) is never used by a pin or
    a single run on a bare request. It needs `confirm: true` AND this computer's own screen (a phone or another device is refused).
    The main model itself is exempt for a run (it was confirmed when it was chosen). Unpinning (empty) is always free."""
    if not isinstance(name, str) or not name:
        return
    try:
        from . import mainmodel
        reg, _e, _p = app.registry()
        if name not in reg or name not in mainmodel.fallback_names(app.config, reg):
            return
    except AttributeError:  # a stand-in app in a test
        return
    if exempt_main and name == getattr(app, "model", None):
        return
    if confirm is not True:
        raise ApiError(400, COSTLY_WORDS.format(name=clean(name)[:60]))
    from .mcp_api import _local_only as lo
    lo(app, "main_model_costly", {"model": name})


PIN_CONFIRMED_KEY = "pin_confirmed"  # build 69 (S1): pin confirmations live apart from main_confirmed, which MCP and schedules trust


def pin_confirmed(config) -> set[str]:
    names = config.load().get(PIN_CONFIRMED_KEY)
    return {n for n in names if isinstance(n, str) and 0 < len(n) <= 64} if isinstance(names, list) else set()


def mark_pin_confirmed(config, name: str) -> None:
    with config._lock:
        cur = pin_confirmed(config)
        if name not in cur:
            config.set_value(PIN_CONFIRMED_KEY, sorted(cur | {name}))


def put_pin(app, req, body):
    scope, model = body.get("scope"), body.get("model", "")
    reg, _e, _p = app.registry()
    if scope not in ("chat", "project") or not isinstance(model, str) or (model and model not in reg):
        raise ApiError(400, "scope must be chat or project, and model a known model name (or empty to unpin)")
    check_costly(app, model, body.get("confirm"), exempt_main=False)
    if model:
        from . import mainmodel
        if model in mainmodel.fallback_names(app.config, reg):
            mark_pin_confirmed(app.config, model)  # confirmed on this screen: only the pin path trusts it (never the main model, MCP or schedules)
    if scope == "project":
        proj = app.projects.active()
        if not proj:
            raise ApiError(409, "there is no active project")
        app.projects.update(proj["id"], model=model)
    else:
        with app.chats._lock:
            if app.chats.record is None:
                from ..history import new_record
                app.chats.record = new_record(app.model or "", str(app.workspace))
            app.chats.record["pin_model"] = model
            rec = app.chats.record
        if rec["turns"]:
            app.chats.store.save(rec)
    return 200, {"ok": True, "pin": _pins(app)}


def model_for_run(app, requested: object) -> object:
    """Which model a run uses: the request, else the chat pin, else the project pin, else the main model (None)."""
    if isinstance(requested, str) and requested:
        return requested
    try:
        reg, _e, _p = app.registry()
        pins = _pins(app)
    except AttributeError:  # a stand-in app in a test
        return None
    from . import mainmodel
    skip = mainmodel.untrusted(app.config, reg) - pin_confirmed(app.config)  # a stored pin on a backup nobody confirmed here (an older phone pin) is ignored
    for key in ("chat", "project"):
        if pins[key] and pins[key] in reg and pins[key] not in skip:
            return pins[key]
    return None


# ---- pictures --------------------------------------------------------------------------------------------------

def decode_b64(data: object) -> bytes:
    if not isinstance(data, str) or not data:
        raise ApiError(400, "data must be the picture as base64 text")
    if len(data) > MAX_B64:
        raise ApiError(413, "that picture is larger than 12 MB. Shrink it and try again.")
    if data.startswith("data:"):
        data = data.partition(",")[2]
    try:
        return base64.b64decode(data, validate=False)
    except (binascii.Error, ValueError):
        raise ApiError(400, "the picture could not be read") from None


def post_attachment(app, req, body):
    raw = decode_b64(body.get("data"))
    source = body.get("source", "")
    if source not in attachments.SOURCES:
        source = ""
    try:
        out = attachments.save(app.workspace, raw, source)
    except attachments.AttachmentError as exc:
        raise ApiError(exc.status, exc.message) from None
    try:  # build 64: a picture the user attached is the only kind "Remember this picture" accepts (memory_pictures)
        from ..memory_pictures import note_upload
        from . import localaccess  # physical on purpose (build 67, ruling 2): home-network trust never makes a picture a reference
        if not localaccess.physically_remote(app):  # a picture sent from another device is not recorded: it can never become a reference
            note_upload(app.home, app.workspace, out["path"], raw)
    except Exception:
        pass
    return 200, out


def needs_vision_card(app) -> dict:
    return {"message": ("None of your models can read pictures yet. Add a small vision model and Trigami will use it "
                        "whenever you attach a picture. Your text is still in the box."),
            "recommended": modelbroker.recommend_vision(modelbroker.total_ram_gb())}


def check_run_pictures(app, model: object, paths: list) -> dict | None:
    """The friendly card when pictures were attached but nothing could read them; None when the run may go on."""
    if not paths:
        return None
    reg, _e, _p = app.registry()
    name = model if isinstance(model, str) and model in reg else app.model
    entry = reg.get(name or "")
    if entry is None:
        return None
    return needs_vision_card(app) if broker(app).image_route(entry) == "none" else None


# ---- camera ----------------------------------------------------------------------------------------------------

def get_camera(app, req):
    v = camera_view(app)
    b = broker(app)
    vision = b.vision_entry(b.main_entry())
    main = b.main_entry()
    local = False
    # the same pick as the broker's look(): the vision model first, else a main model that sees
    e = vision if vision else (main if main and b.abilities_of(main).sees() and b.settings().mode != "off" else None)
    if e and not is_hosted(e) and (is_local_host(e.base_url) or e.pair):
        local = True
    v["local_model"] = local
    v["message"] = "" if local else ("The camera needs a vision model that runs on this computer. Camera pictures never "
                                     "leave it. Add one under Settings > Models.")
    return 200, v


def post_camera_start(app, req, body):
    source = body.get("source")
    if source == "webcam":
        _local_only(app, "camera_on")  # the webcam is this computer's: only its own window may turn it on
    b = broker(app)
    if not get_camera(app, req)[1]["local_model"]:
        raise ApiError(409, "The camera needs a vision model that runs on this computer. Add one under Settings > Models.")
    try:
        v = camera_session(app).start(source, body.get("mode", "snapshot"), body.get("every_s"))
    except cam.CameraError as exc:
        raise ApiError(exc.status, exc.message) from None
    _audit(app, "camera_on", {"source": source, "mode": v["mode"]})
    _publish_camera(app)
    return 200, v


def post_camera_stop(app, req):
    c = camera_session(app)
    was = c.view()
    v = c.stop()
    if was["on"]:
        _audit(app, "camera_off", {"frames": was["frames"]})
    _publish_camera(app)
    return 200, v


def post_camera_frame(app, req, body):
    c = camera_session(app)
    if c.expire():
        _publish_camera(app)
    if not c.on:
        raise ApiError(409, "The camera is off. Turn it on first.")
    raw = decode_b64(body.get("data"))
    mode = body.get("mode") if body.get("mode") in cam.MODES else c.mode
    q = body.get("question") if isinstance(body.get("question"), str) and body.get("question").strip() else None
    question = (q or (cam.LIVE_Q if mode == "live" else cam.SNAPSHOT_Q))[:2000]
    c.count()
    res = broker(app).look(raw, question, live=(mode == "live"), local_only=True)
    text = res.text
    if res.ok and mode == "live" and text.strip().upper().strip(" .!\"'`*") == "NOTHING":
        text = ""
    if not res.ok and not res.dropped:
        raise ApiError(409, res.text)
    return 200, {"text": text, "model": res.model, "dropped": res.dropped}


def post_camera_save(app, req, body):
    if not camera_session(app).on:
        raise ApiError(409, "The camera is off. Turn it on, then save the picture you are looking at.")
    raw = decode_b64(body.get("data"))
    try:
        out = attachments.save(app.workspace, raw, "camera")
    except attachments.AttachmentError as exc:
        raise ApiError(exc.status, exc.message) from None
    return 200, out


# ---- Clip key --------------------------------------------------------------------------------------------------

def clip_service(app):
    svc = getattr(app, "clip_service", None)
    if svc is None:
        from ..clip.service import ClipHooks, ClipService
        svc = ClipService(ClipHooks(deliver=lambda png, q: deliver_clip(app, png, q), home=app.home,
                                    notify=lambda text: _note(app, text)))
        app.clip_service = svc
    return svc


def deliver_clip(app, png: bytes, question: str) -> None:
    """A clipped picture and its question go to the current chat as a new message with the picture attached."""
    try:
        saved = attachments.save(app.workspace, png, "clip")
    except attachments.AttachmentError as exc:
        _note(app, exc.message)
        return
    task = (question.strip() or "Please look at this picture.") + f"\n[picture: {saved['path']}]"
    busy_note = "Trigami is busy with a task. The picture was saved in the project as " + saved["path"] + "."
    if app.run_id is not None:
        _note(app, busy_note)
        return
    # Build 51: the chat is changed INSIDE the runner's start lock, after it has checked that no run is going. A run the user
    # starts at the same moment either wins (this one is refused and only noted) or comes second (and is refused by start).
    box: dict = {}

    def begin() -> str:
        context = app.chats.context()
        box["prev"] = app.chats.begin(task)
        return context

    try:
        route = check_run_pictures(app, model_for_run(app, None), [saved["path"]])
        if route is not None:
            _note(app, route["message"])
            return
        app.runner.start(task, model_for_run(app, None), None, None, stream=False, attachments=[saved["path"]], pre_start=begin, origin="ui")  # the Clip key is this computer's own
    except ApiError as exc:
        if "prev" in box:
            app.chats.restore(box["prev"])
            _note(app, exc.message)
        else:  # refused before the chat was touched: a run was already going
            _note(app, busy_note if exc.status == 409 else exc.message)
    else:
        try:
            app.bus.publish("chat", {"changed": True})
        except Exception:
            pass


def get_clip(app, req):
    return 200, clip_service(app).status()


def put_clip(app, req, body):
    _local_only(app, "clip_settings")
    svc = clip_service(app)
    try:
        svc.configure(enabled=body.get("enabled"), hotkey=body.get("hotkey"))
    except ValueError as exc:
        raise ApiError(400, clean(exc)) from None
    return 200, svc.status()


def post_clip_last(app, req, body):
    _local_only(app, "clip_last")
    q = body.get("question") if isinstance(body.get("question"), str) else None
    return 200, clip_service(app).send_last_clipboard(q)


def shutdown(app) -> None:
    c = getattr(app, "camera", None)
    if c is not None:
        c.stop()
    svc = getattr(app, "clip_service", None)
    if svc is not None:
        svc.stop()
    b = getattr(app, "model_broker", None)
    if b is not None:
        b.close()
