"""Which model is the MAIN model (build 69, item 84): the one a task uses unless the chat or the project pins another.

The rule this module keeps: setting up or using a fallback never changes the main model, on any path. A model counts as
"fallback-only" when it is a sign-in program or sign-in account (claude-cli, codex-cli, chatgpt: only the fallback buttons can create
those), or when the fallback setup added it as an API preset (listed under the key `fallback_only` in gui.json).

Why gui.json and not a key in models.toml: the registry loader (registry._parse_entry) refuses unknown keys, so a marker there
would stop 1.12.3 from loading its model list after a rollback. gui.json is read key by key, so 1.12.3 ignores the new keys, and it
is one of the settings files a run cannot write (guard.CONFIG_NAMES), even under Braveheart.

Nothing here talks to a model or runs a program."""

from __future__ import annotations

from urllib.parse import urlsplit

from ..registry import CLI_PROTOCOLS

KEY = "fallback_only"
SIGNIN_PROTOCOLS = (*CLI_PROTOCOLS, "chatgpt")

NO_MAIN_NOTICE = "No main model is chosen yet. Pick one under Models."
SAVED_UNCONFIRMED_NOTICE = ("Your saved main model was {old}, a backup that was never confirmed as your main model on this computer. "
                            "Tasks use your first ordinary model instead. Pick {old} under Models if you meant it.")
ONLY_BACKUPS_NOTICE = ("The only models in your list are backups for the fallback. Add a model under Models, or pick one there "
                       "to use as your main model.")


# ---- the mark (a list of names in gui.json) -----------------------------------------------------------------------------
def marked(config) -> set[str]:
    """Names the fallback setup added (API presets). A damaged or missing value reads as empty."""
    names = config.load().get(KEY)
    return {n for n in names if isinstance(n, str) and 0 < len(n) <= 64} if isinstance(names, list) else set()


def mark_fallback_only(config, name: str) -> None:
    with config._lock:
        cur = marked(config)
        if name not in cur:
            config.set_value(KEY, sorted(cur | {name}))


def unmark(config, name: str) -> None:
    with config._lock:
        cur = marked(config)
        if name in cur:
            config.set_value(KEY, sorted(cur - {name}))


# ---- the rules --------------------------------------------------------------------------------------------------------
def is_signin(entry) -> bool:
    return getattr(entry, "protocol", "") in SIGNIN_PROTOCOLS


def fallback_names(config, reg: dict) -> set[str]:
    """Every entry of `reg` that is fallback-only: a sign-in program or account, or an API preset the fallback setup added."""
    side = marked(config)
    chosen = ""
    try:  # the model set as the fallback counts even when it is an ordinary entry (a bad fallback.json never breaks the list)
        from ..fallback import load_config as _fallback_config
        chosen = _fallback_config(config.path.parent).model or ""
    except Exception:
        pass
    return {n for n, e in reg.items() if is_signin(e) or n in side or n == chosen}


CONFIRMED_KEY = "main_confirmed"


def confirmed(config) -> set[str]:
    """Names the person confirmed as the main model on this computer's own screen. A damaged or missing value reads as empty."""
    names = config.load().get(CONFIRMED_KEY)
    return {n for n in names if isinstance(n, str) and 0 < len(n) <= 64} if isinstance(names, list) else set()


def mark_confirmed(config, name: str) -> None:
    with config._lock:
        cur = confirmed(config)
        if name not in cur:
            config.set_value(CONFIRMED_KEY, sorted(cur | {name}))


def untrusted(config, reg: dict) -> set[str]:
    """Fallback-only entries the person has not confirmed on this computer's screen: never a main model, a pin or a run model
    unless chosen there (the MCP worker server and the saved setting use this)."""
    return fallback_names(config, reg) - confirmed(config)


def first_eligible(config, reg: dict) -> str | None:
    """The first entry that may be the main model without asking: not fallback-only (so never a CLI or sign-in entry)."""
    bad = fallback_names(config, reg)
    return next((n for n in reg if n not in bad), None)


def choose_start(config, reg: dict, saved, explicit: str | None = None) -> tuple[str | None, str]:
    """(main model name or None, a plain notice when there is none). An explicit request (the command line) or the saved choice
    is kept when it is in the list; otherwise the first eligible entry; otherwise none, with a clear message."""
    if isinstance(explicit, str) and explicit in reg:
        return explicit, ""
    if isinstance(saved, str) and saved in reg:
        if saved not in untrusted(config, reg):
            return saved, ""
        notice = SAVED_UNCONFIRMED_NOTICE.format(old=saved)  # a saved sign-in or backup main nobody confirmed here
        name = first_eligible(config, reg)
        return (name, notice) if name else (None, problem_for(reg))
    name = first_eligible(config, reg)
    if name is not None:
        return name, ""
    return None, problem_for(reg)


def problem_for(reg: dict) -> str:
    return ONLY_BACKUPS_NOTICE if reg else NO_MAIN_NOTICE


def host_of(entry) -> str:
    return (urlsplit(getattr(entry, "base_url", "") or "").hostname or "").lower()


def confirm_info(entry, fb_names: set[str], last_test: dict | None) -> dict | None:
    """None when this entry can become the main model with one click. Otherwise {"message", "reasons"}: what to show before it
    does ("Make claude-code your main model? It is slow ... It did not pass its test.")."""
    reasons: list[str] = []
    parts: list[str] = []
    proto = getattr(entry, "protocol", "")
    if proto == "claude-cli":
        reasons.append("cli")
        parts.append("It is slow (started fresh for each step) and tasks will use your Claude subscription.")
    elif proto == "codex-cli":
        reasons.append("cli")
        parts.append("It is slow (started fresh for each step) and tasks will use your ChatGPT or Codex sign-in.")
    elif proto == "chatgpt":
        reasons.append("signin")
        parts.append("Tasks will use your ChatGPT plan.")
    elif entry.name in fb_names:
        host = host_of(entry) or "another service"
        parts.append(f"It was added as a backup. Tasks would be sent to {host} and may cost money.")
    if entry.name in fb_names:
        reasons.append("fallback_only")
    if last_test is not None and last_test.get("ok") is False:
        reasons.append("test_failed")
        parts.append("It did not pass its test.")
    if not reasons:
        return None
    return {"message": f"Make {getattr(entry, 'label', '') or entry.name} your main model? " + " ".join(parts), "reasons": reasons}


# ---- what the app holds -----------------------------------------------------------------------------------------------
def record_test(app, name: str, ok: bool) -> None:
    """Remember whether the last test of a model passed (in memory: a restart forgets it, so an old failure never blocks)."""
    tests = getattr(app, "model_tests", None)
    if tests is None:
        tests = app.model_tests = {}
    tests[name] = {"ok": bool(ok)}


def last_test(app, name: str) -> dict | None:
    tests = getattr(app, "model_tests", None) or {}
    return tests.get(name)


def sync_saved(app) -> None:
    """The main model is ONE saved setting shared by every copy of Trigami that uses this config home: when another copy saved a
    different choice since this one looked, follow it. A start-up override (--model) stays until a copy saves something new."""
    try:
        saved = app.config.load().get("model")
    except Exception:
        return
    if saved == getattr(app, "_seen_saved_model", saved):
        return
    app._seen_saved_model = saved
    try:
        reg, _e, _p = app.registry()
    except Exception:
        return
    if isinstance(saved, str) and saved in reg and app.model != saved:
        if saved in untrusted(app.config, reg):  # another copy (or a hand-edited file) named a backup: not without a confirm here
            app.main_notice = SAVED_UNCONFIRMED_NOTICE.format(old=saved)
            return
        app.model = saved


def next_run(app, reg: dict) -> dict:
    """The model the NEXT run will use, the way api.post_run picks it: the chat's pin, then the project's pin, then the main model.
    {"name", "source": chat | project | main | none, "fallback_only"}; this is what the model chip shows."""
    pins = {"chat": "", "project": ""}
    try:
        from .models_api import _pins
        pins = _pins(app)
    except Exception:
        pass
    try:
        from .models_api import pin_confirmed
        skip = untrusted(app.config, reg) - pin_confirmed(app.config)  # the same pins model_for_run ignores (build 69 S1: pin confirms are kept apart)
    except Exception:
        skip = untrusted(app.config, reg)
    for src in ("chat", "project"):
        if pins.get(src) and pins[src] in reg and pins[src] not in skip:
            name, source = pins[src], src
            break
    else:
        name, source = (app.model if app.model in reg else None), "main"
    if not name:
        return {"name": "", "source": "none", "fallback_only": False}
    return {"name": name, "source": source, "fallback_only": name in fallback_names(app.config, reg)}


REPAIR_KEY = "main_checked_69"
REPAIR_NOTICE = ("Your main model was {old}, which is your fallback. It is back on {new}. "
                 "Pick {old} under Models if you meant it.")


def repair_saved(config, reg: dict, saved, fallback_model: str) -> tuple[str | None, str]:
    """One time, at the first start of build 69: 1.12.3 could save a sign-in or backup model as the main model without the person
    choosing it (the first entry of the list after a delete, or the palette's "test" step). When the saved main is a sign-in or CLI
    entry, or the very model set as the fallback, put the first ordinary model back. The old value is kept beside it
    (`model_before_69` in gui.json), so a rollback or a mistake loses nothing. Later choices are explicit and never touched.
    Returns (the new main name or None when nothing was repaired, a plain notice)."""
    if not reg:
        return None, ""  # the list did not load: look again at the next start
    with config._lock:
        if config.load().get(REPAIR_KEY):
            return None, ""
        config.set_value(REPAIR_KEY, True)
        entry = reg.get(saved) if isinstance(saved, str) else None
        if entry is None or saved in confirmed(config) or not (is_signin(entry) or saved == fallback_model):  # a choice confirmed on this screen stands
            return None, ""
        config.set_value("model_before_69", saved)
        new = first_eligible(config, reg)
        config.set_value("model", new)
        return new or "", REPAIR_NOTICE.format(old=saved, new=new) if new else NO_MAIN_NOTICE
