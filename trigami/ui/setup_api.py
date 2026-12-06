"""GUI routes for Model & Engine Setup and My rig (ARCHITECTURE 1.13, 1.15). Phase 1: everything here is
read-only except `register`, which writes one registry entry after an explicit confirm. Nothing downloads,
nothing starts an engine, and no model is contacted (the one exception: `GET /api/setup/detect?running=1`, sent only after the person
agrees, asks Ollama and LM Studio on 127.0.0.1 which models they serve). The fit math lives in trigami.setup.fit (Python only)."""

from __future__ import annotations

from pathlib import Path

from .. import __version__, brand
from ..cli import clean
from ..setup import catalog as _catalog
from ..setup import detect as _detect_mod
from ..setup import fit as _fit
from ..setup import recommend as _rec
from ..setup import register as _register
from ..setup import rig as _rig
from ..setup import scan as _scan
from ..registry import default_registry_path
from .store import ApiError, clean_entry, read_raw_registry, valid_model_name


def _probes(app):
    return getattr(app, "setup_probes", None)


def _detect_home(app) -> Path | None:
    return getattr(app, "setup_detect_home", None)


def _detect(app) -> dict:
    """detect_installs with the injectable pieces tests use (home, environment, program lookup)."""
    import shutil
    return _detect_mod.detect_installs(
        home=_detect_home(app), env=getattr(app, "setup_env", None), which=getattr(app, "setup_which", shutil.which))


def _scan_now(app, rescan: bool = False) -> dict:
    return _scan.get_scan(app.home, rescan=rescan, probes=_probes(app))


def _catalog_now(app) -> dict:
    return _catalog.load_catalog(app.home)


def _ctx(req, default: int = 32768) -> int:
    raw = req.query.get("ctx")
    if raw in (None, ""):
        return default
    try:
        v = int(raw)
    except (TypeError, ValueError):
        raise ApiError(400, "ctx must be a whole number of tokens") from None
    if not 1024 <= v <= 10_000_000:
        raise ApiError(400, "ctx must be between 1024 and 10,000,000")
    return v


def _kv(req) -> str:
    kv = req.query.get("kv") or "f16"
    if kv not in _fit.KV_FACTORS:
        raise ApiError(400, "kv must be one of: " + ", ".join(_fit.KV_FACTORS))
    return kv


def _scan_view(scan: dict) -> dict:
    return {**scan, "lines": _scan.describe(scan)}


def get_rig(app, req):
    reg, err, _path = app.registry()
    entry = reg.get(app.model) if app.model else None
    snap = app.snapshot()
    view = _rig.rig_view(entry=entry, version=__version__, build=brand.BUILD, product=brand.PRODUCT_NAME,
                         profile=snap["profile"], braveheart=snap["braveheart"],
                         labels={"screen": brand.RIG_SCREEN_TITLE, "score": brand.SCORE_NAME,
                                 "score_version": brand.SCORE_VERSION_LABEL})
    view["first_run"] = not reg
    view["registry_error"] = clean(err) if err and not reg else ""
    cached = _scan.load_cached(app.home)
    view["scanned"] = bool(cached)
    return 200, view


def get_scan(app, req):
    return 200, _scan_view(_scan_now(app))


def post_scan(app, req):
    """Scan again. Read-only: asks the operating system and nvidia-smi, starts nothing."""
    return 200, _scan_view(_scan_now(app, rescan=True))


def get_catalog(app, req):
    cat = _catalog_now(app)
    return 200, {"catalog_version": cat.get("catalog_version"), "updated": cat.get("updated"), "notes": cat.get("notes", []),
                 "engines": cat["engines"], "models": cat["models"], "custom_errors": cat.get("custom_errors", []),
                 "measured_notes": cat.get("measured_notes", [])}


def get_fit(app, req):
    """Every catalog model and quant against the cached scan at ?ctx= (live from the slider)."""
    ctx, kv = _ctx(req), _kv(req)
    scan, cat = _scan_now(app), _catalog_now(app)
    return 200, {"ctx": ctx, "kv": kv, "rows": _fit.evaluate_all(cat, scan, ctx, kv_quant=kv),
                 "classes": _fit.CLASS_LABELS}


def get_engines(app, req):
    return 200, _rec.recommend_engines(_scan_now(app), _catalog_now(app))


def get_picks(app, req):
    return 200, _rec.starter_picks(_catalog_now(app), _scan_now(app), _ctx(req))


def get_detect(app, req):
    """Ollama and LM Studio installs and the models already on disk. Folders only: no server is contacted, unless the page
    sends ?running=1 (2.0, S1), which it does only after the person said Yes to "Look for a model already running on this PC?":
    then one short request each to 127.0.0.1:11434 (Ollama) and 127.0.0.1:1234 (LM Studio) adds `running`."""
    found = _detect(app)
    for key in ("ollama", "lmstudio"):  # trim paths the page does not need to show verbatim in a list
        for m in found[key].get("models", []):
            m.pop("path", None)
    if req.query.get("running") == "1":
        found["running"] = _probe_running(app)
    return 200, found


def _probe_running(app) -> dict:
    """The served models on this PC; remembered so "Use it" can register a model the folder scan does not list."""
    probe = _detect_mod.probe_running(getattr(app, "setup_http", None))
    app._setup_served = probe
    return probe


def post_plan(app, req, body):
    """What would be downloaded and how to do it yourself. Does not download anything."""
    try:
        plan = _rig.download_plan(_catalog_now(app), _scan_now(app), body)
    except KeyError as exc:
        raise ApiError(400, clean(exc.args[0] if exc.args else "unknown pick")) from None
    return 200, plan


def post_register(app, req, body):
    """Write one registry entry for a pick, after an explicit confirm. The first call (no `confirmed`)
    answers `needs_confirm` with the exact entry. Nothing starts and the model is not contacted."""
    from . import api as _api
    pick = body.get("pick")
    if not isinstance(pick, dict):
        raise ApiError(400, "pick must be an object")
    cat = _catalog_now(app)
    detected = _detect(app) if pick.get("source") in ("ollama", "lmstudio") else None
    if detected is not None and pick.get("running") is True:
        # 2.0 (S1) "Use it": the model was listed by its running server (a custom OLLAMA_MODELS folder, or an LM Studio id that is not
        # a folder name). The names come from this PC's own server, asked when the person agreed; ask again if nothing is remembered.
        served = getattr(app, "_setup_served", None) or _probe_running(app)
        extra = _detect_mod.served_as_detected(served)
        for key in ("ollama", "lmstudio"):
            have = {m["name"] for m in detected.get(key, {}).get("models", [])}
            detected.setdefault(key, {}).setdefault("models", [])
            detected[key]["models"] = list(detected[key]["models"]) + [m for m in extra[key]["models"] if m["name"] not in have]
    try:
        name, entry = _register.build_entry(pick, cat, detected=detected, scan=_scan_now(app))
    except _register.PickError as exc:
        raise ApiError(400, clean(exc)) from None
    if not valid_model_name(name):
        raise ApiError(400, "model names use letters, digits, dot, dash and underscore (up to 64)")
    entry = clean_entry(entry)  # the same checks the model editor applies
    path = app.registry_path() or (Path(app.models_arg) if app.models_arg else default_registry_path())
    exists = name in read_raw_registry(path)["models"] if path.is_file() else False
    replace = body.get("replace") is True
    if body.get("confirmed") is not True:
        return 200, {"needs_confirm": True, "name": name, "entry": entry, "path": str(path), "exists": exists,
                     "warning": (f"This adds a model called {name} to {path.name}. Nothing is downloaded or started, and the "
                                 "model is not contacted. Your earlier models.toml is kept as a .bak next to it."
                                 + (f" A model called {name} already exists and would be replaced." if exists else ""))}
    if exists and not replace:
        raise ApiError(409, f"A model called {name} already exists. Choose Replace, or pick another name.")
    _audit(app, "register", {"name": name, "model": entry.get("model"), "base_url": entry.get("base_url")})
    _api.put_model(app, _api.Request("PUT", "", {}, entry), name)
    return 200, {"ok": True, "name": name, "entry": entry, "path": str(path)}


def _audit(app, what: str, args: dict) -> None:
    from ..audit import AuditLog
    from ..config import audit_log_path
    AuditLog(audit_log_path(app.home)).record(f"setup_{what}", args, verdict="allow", auto_allowed=False, confirmed=True, reason="")


# ---- Basalt one-click setup (build 38a) and the recommended models list ---------------------------------------
import threading as _threading
import time as _time

from ..setup import basalt_setup as _basalt
from ..setup import recommended as _recommended

_CUDA_CACHE: dict = {"at": 0.0, "data": None}


def _basalt_local_only(app) -> None:
    """Downloading 130 GB and writing the model list are this computer's own window only (not a phone)."""
    from . import localaccess  # strict (never the home-network switch)
    localaccess.require_local(app, localaccess.strict("setup", "basalt_install"), {})


def _basalt_deps(app):
    return getattr(app, "basalt_deps", None) or _basalt.Deps()


class _BasaltJob:
    def __init__(self) -> None:
        self.progress = _basalt.Progress()
        self.cancel = _threading.Event()
        self.thread: _threading.Thread | None = None
        self.result: dict | None = None

    def running(self) -> bool:
        return self.thread is not None and self.thread.is_alive()


def _job(app) -> _BasaltJob:
    job = getattr(app, "_basalt_job", None)
    if job is None:
        job = app._basalt_job = _BasaltJob()
    return job


def _cuda_manifest(app, deps):
    """NVIDIA's small JSON list, cached for ten minutes (tests set app.basalt_cuda_manifest)."""
    fixed = getattr(app, "basalt_cuda_manifest", None)
    if fixed is not None:
        return fixed
    if getattr(app, "basalt_no_net", False):
        return None
    if _CUDA_CACHE["data"] is not None and _time.monotonic() - _CUDA_CACHE["at"] < 600:
        return _CUDA_CACHE["data"]
    try:
        import json
        data = json.loads(deps.fetcher().get_text(_basalt.CUDA_REDIST_BASE + _basalt.CUDA_MANIFEST, limit=8 << 20))
    except Exception:
        return None
    _CUDA_CACHE.update(at=_time.monotonic(), data=data)
    return data


def _basalt_plan(app, body: dict | None = None, light: bool = False) -> dict:
    body = body or {}
    deps = _basalt_deps(app)
    scan = _scan_now(app)
    basalt_dir = str(body.get("basalt_dir") or "").strip() or None
    target = str(body.get("target") or "").strip() or None
    cm = None if light else _cuda_manifest(app, deps)  # opening the screen asks NVIDIA nothing and runs no programs
    return _basalt.make_plan(scan, deps, catalog=_catalog_now(app), target=target, basalt_dir=basalt_dir,
                             cuda_manifest=cm, fetch_manifests=False, light=light)


def get_basalt(app, req):
    """The verdict and plan for this PC, and the progress of a running setup. Reads only."""
    job = _job(app)
    if req.query.get("progress") == "1":  # the cheap poll while a setup runs: no hardware or Python questions
        return 200, {"progress": job.progress.snapshot(), "running": job.running()}
    body = {"basalt_dir": req.query.get("basalt_dir", ""), "target": req.query.get("target", "")}
    plan = _basalt_plan(app, body, light=req.query.get("full") != "1")
    return 200, {"plan": plan, "progress": job.progress.snapshot(), "running": job.running(),
                 "model_name": (job.result or {}).get("name", "")}


_START_LOCK = _threading.Lock()  # a double click must not start two downloads into the same .part file


def post_basalt_start(app, req, body):
    """Start (or resume) the setup. The first call, without `confirmed`, answers needs_confirm with the licenses and
    what will be downloaded; nothing is fetched until the user confirms. The check-and-start runs under a lock, so a
    second request that arrives meanwhile waits and then sees the setup already running."""
    with _START_LOCK:
        return _post_basalt_start(app, req, body)


def _post_basalt_start(app, req, body):
    _basalt_local_only(app)
    job = _job(app)
    if job.running():
        raise ApiError(409, "The setup is already running.")
    plan = _basalt_plan(app, body)
    rp = app.registry_path() or (Path(app.models_arg) if app.models_arg else None)
    if rp is not None and rp.is_file():  # a models file that does not load would fail the last step, after the big download
        from ..registry import RegistryError, load_registry
        try:
            load_registry(rp)
        except RegistryError as exc:
            raise ApiError(400, f"Your models file has a problem, so the setup cannot add the model to it: {clean(exc)}") from None
    if not plan["ok"]:
        raise ApiError(400, plan["verdict"]["headline"] + " " + " ".join(plan["verdict"]["reasons"]))
    if not plan.get("ready"):
        raise ApiError(400, "Not ready yet: " + " ".join(plan["problems"]))
    path = app.registry_path() or (Path(app.models_arg) if app.models_arg else default_registry_path())
    if body.get("confirmed") is not True:
        p = plan["pack"]
        return 200, {"needs_confirm": True, "licenses": plan["licenses"],
                     "warning": (f"This downloads about {p['size'] / 1e9:.0f} GB (the model file) to {plan['target']}, plus NVIDIA's "
                                 "CUDA libraries if they are missing, and sets up a Python environment for Basalt. It runs "
                                 "as you, with no administrator rights. When it finishes it adds a model called "
                                 f"qwen3.8-flash-next-{p['bits']}bit to {path.name}; Basalt itself starts later, when you "
                                 "first use that model, and stops after 10 idle minutes. By continuing you accept the "
                                 "licenses shown. You can cancel and resume; the partly downloaded file is kept."),
                     "plan": plan}
    scan = _scan_now(app)
    deps = _basalt_deps(app)
    job.cancel.clear()
    job.result = None
    job.progress = _basalt.Progress()
    catalog = _catalog_now(app)

    def work() -> None:
        try:
            files = _basalt.run_setup(plan, scan, deps, job.progress, job.cancel, registry_path=path, catalog=catalog)
            job.result = files
            try:
                from . import api as _api
                app.set_registry_path(path)
                if app.model is None:
                    app.model = files["name"]
                _api._changed(app, "models")
                _audit(app, "basalt", {"name": files["name"], "model_file": plan["model_path"]})
            except Exception:
                pass
        except Exception:
            pass  # run_setup already put the plain-words state (canceled or error) in the progress

    job.thread = _threading.Thread(target=work, daemon=True, name="basalt-setup")
    job.thread.start()
    return 200, {"ok": True, "started": True}


def post_basalt_cancel(app, req):
    _basalt_local_only(app)
    job = _job(app)
    job.cancel.set()
    return 200, {"ok": True, "running": job.running()}


def get_recommended(app, req):
    """The recommended models and the tier that matches this PC's video memory."""
    scan = _scan_now(app)
    ok = bool(_basalt.assess(scan, _catalog_now(app))["ok"])
    return 200, _recommended.view(scan, ok)
