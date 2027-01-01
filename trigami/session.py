"""Run setup shared by the CLI and the GUI.

Everything that turns "a model, a folder and the policy files" into something that
can run a task lives here: settings, braveheart, the remote-safety check, the
config-outside-roots check, the hard-deny set, the policy, the toolbox, the audit
log, the executor, the provider, tuning and the agent. The CLI and the GUI server
both call these functions, so neither can silently drop a safety step.

Nothing here makes a network request except `tune_session`, which probes the model
server the way the CLI always did (just before the first model call).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable

from .agent import Agent
from .audit import AuditLog
from .config import (
    ConfigError, RootSpec, Settings, audit_log_path, check_config_outside_roots, ensure_remote_safe,
    load_settings, with_braveheart,
)
from . import growth
from .executor import ConfirmFn, Executor
from .fallback import FALLBACK_FULL_RULE, FALLBACK_STEP_RULE, FallbackEscalator, FallbackProvider, PrivateMode, wrap_provider
from .guard import HardDeny
from .ladder import LadderConfig
from .policy import CONFIRM, Decision, Policy
from .reasoning import resolve as resolve_reasoning
from .providers import make_provider
from .tools import ToolSpec, Toolbox
from .tuning import Tuning, tune

# The internal planning tool is installed by the agent's tracker and can never be removed.
PROTECTED_TOOLS = frozenset({"plan"})


def effective_settings(workspace: Path, home: Path, *, profile: str | None = None,
                       roots: tuple[RootSpec, ...] | None = None, private: bool = False) -> Settings:
    """Policy files (read now, from disk), then this run's overrides. Raises ConfigError."""
    settings = load_settings(workspace, home)
    if profile:
        settings = replace(settings, profile=profile)
    if roots:
        settings = replace(settings, roots=tuple(roots))
    # Re-validate the combination (for example '*' needs trusted-machine).
    checked = Settings.from_dict({**settings.to_dict()}, "policy")
    return replace(checked, remote_hosts=settings.remote_hosts, private_mode=checked.private_mode or private)


def effective_root_paths(settings: Settings, workspace: Path) -> list[str]:
    """Roots the policy will really use (the same default Policy applies)."""
    return [r.path for r in settings.roots] or [str(workspace.resolve())]


@dataclass
class Session:
    entry: object
    settings: Settings
    workspace: Path
    home: Path
    policy: Policy
    toolbox: Toolbox
    audit: AuditLog
    executor: Executor
    provider: object
    tuning: Tuning | None = None
    mcp: object = None  # an McpManager; closed here only when the session created it
    mcp_owned: bool = False
    mcp_warnings: tuple[str, ...] = ()
    remote: object = None  # a RemoteManager (network machines, 1.21); closed here only when the session created it
    remote_owned: bool = False
    remote_warnings: tuple[str, ...] = ()
    ext: object = None  # an ExtensionHost, only when this project has an extension turned on (1.9)
    ext_warnings: tuple[str, ...] = ()
    project_state: object = None  # a projmem.ProjectState (PLAN.md, DECISIONS.md, MAP.md under .trigami/); None: off
    tools_off: tuple[str, ...] = ()  # build 65: the user's tool switches, so tools attached later (skill_propose) honor them like recall
    skills_ok: bool = True  # build 65: False in a session whose answer goes back to a calling agent (MCP worker, job): no skill tools or hints
    computer: str = ""  # build 125: this computer's name when the model is to be told where it works ("": say nothing)

    def close(self) -> None:
        try:
            self.toolbox.close_browser()  # the browse tool's headless browser and its profile folder
        except Exception:
            pass  # the provider and the MCP/remote hosts below must still close
        self.provider.close()
        if self.mcp is not None and self.mcp_owned:
            self.mcp.shutdown()
        if self.remote is not None and self.remote_owned:
            self.remote.shutdown()


class TerminalConfirm:
    """Build 121: the confirm callback of a front end that asks in a terminal. While the question waits, the computer that shares the
    model may give its cards to another one (share/holds.py); the app window does the same through its cards (ui/runner.py). Set
    `provider` once the session is open."""

    def __init__(self, confirm: ConfirmFn) -> None:
        self._confirm = confirm
        self.provider: object = None

    def __call__(self, tool: str, args: dict, reason: str) -> bool:
        tell = getattr(self.provider, "person_waits", None)
        if not callable(tell):
            return self._confirm(tool, args, reason)
        tell(True)
        try:
            return self._confirm(tool, args, reason)
        finally:
            tell(False)


def _install_scope(home) -> str:
    """The saved Install-new-tools-for setting: user = Just me (the default), machine = Everyone. Read each time, so a change applies at once."""
    try:
        from .ui.store import GuiConfig
        return str(GuiConfig(home).advanced().get("install_scope", "user"))
    except Exception:
        return "user"


def open_session(
    *,
    entry,
    registry: dict,
    reg_path,
    workspace: Path,
    home: Path,
    settings: Settings,
    confirm: ConfirmFn,
    trust_env: bool = True,
    max_output: int = 8000,
    braveheart: bool = False,
    tools_off: tuple[str, ...] | list[str] = (),
    on_banner: Callable[[Settings], None] | None = None,
    mcp=None,
    reasoning: str | None = None,
    remote=None,
    fallback: bool = True,
    project_name: str = "",
    private_skip: Callable[[], bool] | None = None,
    private_remember: Callable[[], None] | None = None,
    project_state: bool = True,
    broker=None,
    on_look=None,
    recall: bool = True,
    login_context=None,
    desktop=None,
    only: frozenset[str] | None = None,
) -> Session:
    """Apply the safety checks and build the policy, tools, executor and provider.

    `braveheart` must only be True after the typed phrase was seen. Raises ConfigError
    when the settings are unsafe (remote with auto-allow, config inside a root).
    `on_banner` gets the final settings once the checks passed, before anything is built.
    `only` (build 127) is the allowlist of a team job's read-only turns: no other tool runs and no MCP server is started. Extensions
    load only when the turn may run commands.
    """
    from .bhlines import PROTECT_KEYS
    bh_lines = None  # build 84: the Braveheart restriction lines this run starts with (the GUI's broker supplies them through `confirm`)
    try:
        getter = getattr(confirm, "bh_lines", None)
        bh_lines = getter() if callable(getter) else None
    except Exception:
        bh_lines = None
    if braveheart:
        settings = with_braveheart(settings, protect=bh_lines.protect_on() if bh_lines is not None else None)
    ensure_remote_safe(settings)
    # The effective roots: the configured ones, or the workspace itself when none are set.
    check_config_outside_roots(home, effective_root_paths(settings, workspace))
    # Build 125: the machines that are on, frozen for this run, and the one this project is on. Before anything is started, so a run that may
    # not start (its machine is off, for example) leaves nothing behind.
    remote_owned = False
    if remote is None and _remote_configured(home):
        from .remote.manager import RemoteManager
        from .remote.secrets import LazySecrets
        remote, remote_owned = RemoteManager(home, LazySecrets(home)), True
    from . import workplace
    try:
        snap = remote.snapshot() if remote is not None else None
        place = workplace.find(home, workspace, snap.hosts if snap is not None else {}, tools_off)
        if place is not None:  # build 126: and its folder has to be there
            workplace.check_folder(remote, snap.hosts[place.machine], place)
    except BaseException:
        if remote_owned:
            remote.shutdown()
        raise
    if on_banner is not None:
        on_banner(settings)

    hard = HardDeny.build(home, registry_path=reg_path)
    policy = Policy(workspace, settings=settings, hard_deny=hard)
    policy.install_scope = lambda: _install_scope(home)  # build 54: "Just me" refuses machine-wide installers in the shell
    toolbox = Toolbox(
        workspace, trust_env=trust_env,
        secret_env_names=[e.api_key_env for e in registry.values()] + _mcp_env_names(home),
        extra_env_names=settings.shell_env,
        guard=policy.guard,
        pin_source=policy.pinned_addresses,
        allow_methods=settings.web_methods != "deny",
        sandbox=settings.sandbox,
        sandbox_network=settings.sandbox_network == "allow",
        sandbox_home=home,
    )
    toolbox.install_scope = policy.install_scope
    toolbox.bot_bypass = bool(settings.bot_bypass)
    from .fulllog import FullLog
    toolbox.fulllog = FullLog(home, {"workspace": str(workspace)})  # build 54: the optional "Keep full logs" setting
    _attach_pages(entry, home, settings, toolbox, policy, workspace, login_context)
    if "write_file" in tools_off and "edit_file" not in tools_off:
        tools_off = (*tools_off, "edit_file")  # build 81: switching file writes off switches editing off too (and no extension takes the name)
    if "remote_write_file" in tools_off and "remote_edit_file" not in tools_off:
        tools_off = (*tools_off, "remote_edit_file")  # build 125: the same for a file on another machine
    for name in tools_off:
        if name not in PROTECTED_TOOLS:
            toolbox.specs.pop(name, None)  # gone for the model's tool list and for the executor
    if "fetch_url" in tools_off:
        toolbox.specs.pop("web_search", None)  # search reads the web through the same machinery: one switch
    _attach_memory(home, workspace, policy, toolbox, tools_off)
    pstate = _attach_project_state(workspace, toolbox, tools_off) if project_state else None
    # build 127: a turn that can run commands keeps the extensions that hold commands back; `only` keeps their tools out
    ext, ext_warnings = ((None, ()) if only is not None and "shell" not in only
                         else _attach_extensions(home, workspace, policy, toolbox, tools_off))
    _attach_desktop(home, policy, toolbox, tools_off, desktop)  # after the extensions: the reserved name is theirs to lose
    if recall:  # build 72: Microsoft Graph tools, only while signed in, and never in a job or MCP-worker run (their answers may go to a cloud model: the same switch as `recall`)
        _attach_graph(home, policy, toolbox, tools_off)
    mcp_owned = False
    mcp_warnings: tuple[str, ...] = ()
    if only is not None:
        mcp = None
    elif mcp is None and _mcp_configured(home):
        from .mcp import McpManager
        mcp, mcp_owned = McpManager(home, lambda: policy.rootset_paths()), True
    if mcp is not None:
        mcp_warnings = _attach_mcp(mcp, policy, toolbox, tools_off)
    remote_warnings: tuple[str, ...] = ()
    if remote is not None:
        remote_warnings = _attach_remote(remote, policy, toolbox, tools_off, snap, place, _picture_shower(entry, settings, toolbox))
    computer = _told_computer(entry, settings, toolbox)
    audit = AuditLog(audit_log_path(home), {
        "profile": settings.profile, "braveheart": settings.braveheart, "sandbox": settings.sandbox,
        "workspace": str(workspace.resolve()),
        # build 84: which Braveheart restriction lines were OFF when this run started ([] with Braveheart off). A run that has no GUI
        # broker (the CLI, a job, braveheart = true in config.toml) has no ask lines to report: only the protections the policy enforces.
        "braveheart_lines_off": ((list(bh_lines.off_keys()) if bh_lines is not None
                                  else [k for k in PROTECT_KEYS if k not in settings.bh_protect]) if settings.braveheart else []),
    })
    executor = Executor(policy, toolbox, confirm, max_output_chars=max_output, audit=audit)
    executor.place = place
    if only is not None and settings.private_mode:
        only = only - {"web_search", "fetch_url"}  # Private mode: a team's ideas turn reads the project only
    executor.only = only
    _attach_tool_folders(home, workspace, project_name, policy, toolbox, audit, hard)
    if ext is not None:
        ext.bind(executor)
    provider = make_provider(entry, trust_env=trust_env)
    if broker is not None:  # build 46: pictures and model switching
        _attach_broker(broker, entry, toolbox, tools_off, on_look)
        from .modelbroker import BrokeredProvider
        provider = BrokeredProvider(provider, broker, entry)
    if hasattr(provider, "set_reasoning"):
        provider.set_reasoning(resolve_reasoning(entry, reasoning))
    if fallback:  # off for measurements (Rig Score): they must test the model that was asked for
        def fallback_confirm(tool: str, args: dict, reason: str) -> bool:
            executor.last_decision = None  # the card must not show the previous tool call's rule
            if tool == "model_fallback" and args.get("full") is True:
                # Build 74: the full second look carries changed files (up to 8,000 characters): its own locked rule, never auto-answered.
                executor.last_decision = Decision(CONFIRM, reason, locked=True, rule=FALLBACK_FULL_RULE)
            elif tool == "model_fallback" and (args.get("question") is not True or args.get("files")):  # build 75: a question that carries file text is locked too
                # Build 50: a card where the fallback model takes a step, sees the conversation or is asked privately is
                # a locked card (rule fallback.step): Braveheart, "allow all" and a remembered answer never press it.
                # Only a one-question hand-off (nothing else from the chat goes) may be answered by Braveheart.
                executor.last_decision = Decision(CONFIRM, reason, locked=True, rule=FALLBACK_STEP_RULE)
            try:
                return confirm(tool, args, reason)
            finally:
                executor.last_decision = None

        private = None
        if settings.private_mode:
            private = PrivateMode(words=settings.private_words, names=private_names(workspace, project_name),
                                  skip=private_skip or (lambda: False), remember_skip=private_remember)
        provider = wrap_provider(provider, entry, registry, home, fallback_confirm, trust_env=trust_env,
                                 audit=audit, private=private)
        if isinstance(provider, FallbackProvider) and provider.cfg.on_unsure and "ask_for_help" not in tools_off:
            toolbox.specs["ask_for_help"] = _ask_for_help_spec(provider, toolbox)
    session = Session(entry, settings, workspace, home, policy, toolbox, audit, executor, provider,
                      mcp=mcp, mcp_owned=mcp_owned, mcp_warnings=mcp_warnings,
                      remote=remote, remote_owned=remote_owned, remote_warnings=remote_warnings,
                      ext=ext, ext_warnings=ext_warnings, project_state=pstate, skills_ok=bool(recall), tools_off=tuple(tools_off),
                      computer=computer)
    if recall:  # build 64: `recall` (past chats), local model and not Private mode only; never in a session whose answer goes back
        from .memory_db import attach as _attach_recall  # to a calling agent (the MCP worker, a job): that agent may be a cloud model
        _attach_recall(session, tools_off)
        from .memory_pictures import attach_tool as _attach_picture_tool  # build 64: remember_picture, only with a trusted camera
        _attach_picture_tool(session, tools_off)  # (the same switch as recall: not in the MCP worker or a job)
    from .memory_db import memory_use
    used = memory_use(toolbox)  # what this run takes from Memory; the fallback and ask_for_help read it
    if isinstance(provider, FallbackProvider):
        provider.memory_used = used
        toolbox.desktop_provider = provider  # a screen read later in the run is told to it (_mark_provider_desktop_read)
        if getattr(toolbox, "desktop_read", False):
            setattr(provider, "desktop_read", True)
    return session


def login_context_for(app, run_id: str, origin: str, job: bool, is_canceled):
    """Build 69 (S4): () -> vault.Context for one run. The kind (screen, phone, job, schedule, worker, unknown) is fixed now from who
    started the run; the chat id is fixed now too (a chat switched while a card is open must not change the "yes for this chat" key;
    an empty id means no yes is remembered)."""
    from . import vault
    kind = vault.kind_for_run(app, origin, job)
    try:
        rec = app.chats.record
        chat_id = str(rec["id"]) if rec else ""
    except Exception:
        chat_id = ""

    try:  # build 84: whether THIS run is a Braveheart run, fixed when the run's session is created (never the window's later switch)
        bh_run = bool(getattr(app.broker, "braveheart", False))
    except Exception:
        bh_run = False

    def ctx():
        return vault.context_for(app, run_id, chat_id, kind, is_canceled, origin="" if job else origin, bh_run=bh_run)
    return ctx


def desktop_context_for(app, run_id: str, origin: str, job: bool, is_canceled, entry):
    """Build 69 (D3): () -> (desktop.session.Ctx, ask) for one run, or None. The run kind comes from facts the harness holds (the same
    as the saved-login vault: a typed task at this screen is "screen"; a phone, job, schedule or worker run is not). Braveheart is not
    consulted anywhere: the tool is listed only by the signed switch and the kind."""
    from . import vault
    kind = vault.kind_for_run(app, origin, job)
    try:
        rec = app.chats.record
        chat_id = str(rec["id"]) if rec else ""
    except Exception:
        chat_id = ""

    def make():
        from .desktop import tool as dtool
        from .desktop.session import Ctx
        from .eyes import model as eyes_model
        ctx = Ctx(chat_id=chat_id, run_id=run_id, context=kind, is_canceled=is_canceled,
                  model_cloud=lambda: eyes_model.is_cloud(entry), cloud_ok=lambda: bool(getattr(app, "_eyes_cloud_ok", False)))
        return ctx, dtool.screen_asker(app)
    return make


def end_desktop_run(run_id: str, reason: str = "run") -> None:
    """The run ended or was canceled: its desktop-control session ends in the same step (design note R4, D-R1). Never raises."""
    try:
        from .desktop import tool as dtool
        dtool.end_run(run_id, reason)
    except Exception:  # noqa: BLE001
        pass


def desktop_used_in_run(run_id: str) -> bool:
    """True when this run opened a desktop-control session or its control was ended (the stop key, or the run's own end). Never raises."""
    try:
        from . import desktop as pkg
        return pkg.session_for(run_id) is not None or pkg.was_ended(run_id)
    except Exception:  # noqa: BLE001
        return False


def mark_desktop_ended(run_id: str) -> None:
    """Control stays ended for a run that carries on a task whose control already ended (an automatic resume). Never raises."""
    try:
        from . import desktop as pkg
        pkg.mark_ended(run_id)
    except Exception:  # noqa: BLE001
        pass


def end_desktop_all(reason: str = "app") -> None:
    """Trigami is closing: every desktop-control session ends. Never raises."""
    try:
        from .desktop import tool as dtool
        dtool.end_all(reason)
    except Exception:  # noqa: BLE001
        pass


def _mark_provider_desktop_read(toolbox) -> None:
    """Build 69 (review round 2): tell the fallback provider that the screen was read, so it refuses every hand-off to a cloud fallback
    (question, minimal assist, fallback, web query, stall hint). Plain attribute, so this works before or after the provider knows it."""
    try:
        p = getattr(toolbox, "desktop_provider", None)
        if p is not None:
            setattr(p, "desktop_read", True)
    except Exception:  # noqa: BLE001
        pass


def _desktop_picture_note(toolbox, ctx, home: Path, picture: str) -> str:
    """Build 72: a desktop-control screenshot reaches a main model that is on this computer and reads pictures. The PNG stays in Trigami's
    own desktop folder (it is deleted when control ends); nothing is copied into the project. The agent gets it as a (note, data URL)
    that rides the next model call only. A cloud model (or any doubt: a failing check counts as cloud), a model that cannot see and an
    unexpected file all keep the old behavior: the text only, with the saved path."""
    default = f"\n[A picture of the window was saved at {picture}.]"
    try:
        if ctx.model_cloud() or not getattr(getattr(toolbox, "browser", None), "can_see", False):
            return default
    except Exception:  # noqa: BLE001  fail closed: cannot tell where the model runs, so it is treated as a cloud model
        return default
    try:
        import base64
        from .browser import MAX_IMAGE_BYTES
        from .executor import DESKTOP_PICTURE_NOTE
        folder = (Path(home) / "desktop").resolve()
        path = Path(picture).resolve()
        if path.parent != folder or not (path.name.startswith("desktop-") and path.suffix.lower() == ".png"):
            return default
        data = path.read_bytes()
        if not data.startswith(b"\x89PNG") or len(data) > MAX_IMAGE_BYTES:
            return default
        toolbox.data_pictures = [(DESKTOP_PICTURE_NOTE, "data:image/png;base64," + base64.b64encode(data).decode("ascii"))]
        return "\n[A picture of the window is attached.]"
    except (OSError, ValueError):
        return default


def _attach_desktop(home: Path, policy: Policy, toolbox: Toolbox, tools_off, desktop) -> None:
    """Build 69 (D3, design note section 16): register the desktop tool as the built-in extension tool `ext-trigami-desktop__desktop`
    only while the signed switch is on, the platform is Windows and the run started at this computer's own screen. Off by default.
    Whatever else holds that reserved name (an extension) is removed first, so only this code can answer to it."""
    name = "ext-trigami-desktop__desktop"
    toolbox.specs.pop(name, None)
    policy._ext.pop(name, None)
    if desktop is None or name in tools_off:
        return
    try:
        from .desktop import tool as dtool
        ctx, ask = desktop()
        if not dtool.tool_listed(home, ctx.context):
            return
        spec = dtool.tool_spec()

        def run(args: dict) -> str:
            text, picture = dtool.run(home, ctx, args, ask)
            if args.get("action") in ("windows", "tree", "screenshot") and (text or picture):
                # Build 69 (D4): what was read from the screen must not leave the computer: the advisor refuses and the hand-off strips the result.
                toolbox.desktop_read = True
                _mark_provider_desktop_read(toolbox)
                try:  # arm the frozen policy's exfiltration guard: after this, a web search, fetch, shell command or tool server asks first
                    policy.ext_read_hosts.add("this computer's screen")
                except Exception:  # noqa: BLE001
                    pass
            return text + (_desktop_picture_note(toolbox, ctx, home, picture) if picture else "")
        params = {**spec["parameters"], "additionalProperties": False, "required": list(spec["parameters"].get("required", []))}
        toolbox.specs[name] = ToolSpec(name=name, description=f"(extension trigami-desktop) {spec['description']}"[:1200], parameters=params, func=run)
        policy.register_extensions({**policy._ext, name: "trigami-desktop"})
    except Exception:  # noqa: BLE001  fail closed: no tool
        toolbox.specs.pop(name, None)
        policy._ext.pop(name, None)


def _attach_graph(home: Path, policy: Policy, toolbox: Toolbox, tools_off) -> None:
    """Build 72 (feature D): offer the Microsoft Graph tools only while the person is signed in, with every permission the settings need.
    Not signed in, or anything wrong: no Graph tool at all (and the policy answers any such name with the unknown-tool deny). The write
    tools are present only when a write folder or full write is set. Nothing here touches the network."""
    for n in _graph_tool_names():
        toolbox.specs.pop(n, None)
    policy._graph = {}
    try:
        from .graph import service as gsvc
        from .graph.tools import GraphTools
        svc = gsvc.get(home)
        ready, cfg = svc.tools_ready()
        if not ready:
            return
        gt = GraphTools(svc, toolbox, policy, cfg)
        specs, kinds = gt.specs()
        on = {n: k for n, k in kinds.items() if n not in tools_off and n not in toolbox.specs}
        def current(fn):
            def run(args, _fn=fn):
                try:   # a lowered setting (or a sign-out) reaches a chat that is already open: the tools stop at once
                    ok, now = svc.tools_ready()
                except Exception:  # noqa: BLE001
                    ok, now = False, None
                if not ok or now != cfg:
                    return "error: your Microsoft 365 settings changed or you signed out. Start a new chat to use them."
                return _fn(args)
            return run
        for n in on:
            toolbox.specs[n] = replace(specs[n], func=current(specs[n].func))
        policy.register_graph(on, describe=gt.describe_target)
        office = getattr(toolbox, "office", None)
        if office is not None and not getattr(office, "graph_registered", False):  # 1.22.0: the Office tools can save into the Microsoft 365 write folder
            from .graph.placewriter import register as register_places
            register_places(office.places, home)
            office.graph_registered = True
    except Exception:  # noqa: BLE001  fail closed: no tools
        for n in _graph_tool_names():
            toolbox.specs.pop(n, None)
        policy._graph = {}


def _graph_tool_names() -> tuple[str, ...]:
    from .graph.tools import ALL_TOOLS, M365_TOOLS
    return ALL_TOOLS + M365_TOOLS


def _attach_pages(entry, home: Path, settings: Settings, toolbox: Toolbox, policy: Policy | None = None,
                  workspace: Path | str | None = None, login_context=None) -> None:
    """view_page and browse (build 36): the search engine setting, and whether this model can see pictures (the same
    "models able to see images" list Eyes uses). A model that cannot see gets the text description only.
    Build 37: the page cap, the level the policy allows (the tool re-checks it), the policy's view of the open page, and
    the project's browser profile choice (Trigami's own, or the user's own Edge/Chrome; a worker run forces its own)."""
    toolbox.browser.engine = settings.browse_engine
    toolbox.browser.page_cap = settings.browse_page_cap
    toolbox.browser.show_window = bool(getattr(settings, "browse_show_window", False))  # build 77: headed throwaway browser
    from . import licensing
    # Build 69 (S4): the saved-login vault. `login_context` is () -> vault.Context built by the app's runner (kind: screen, phone, job,
    # schedule, worker or unknown, from facts the harness holds). Without it a run is "unknown" and nothing is ever filled.
    toolbox.browser.vault_ctx = login_context
    if settings.browse_level == "full" and licensing.allows("browse_full"):  # Full tools are listed only when the license allows
        toolbox.browser.full_tools = True
        for spec in toolbox.browser.specs():
            if spec.name == "browse":
                toolbox.specs["browse"] = spec
    if policy is not None:
        toolbox.browser.level_fn = policy.browse_level
        policy.browse_probe = toolbox.browser.probe
        policy.ext_read_hosts = toolbox.browser.ext_read_hosts  # build 51: the same set object, filled as pages are read through the extension
    if workspace is not None:
        try:
            from .ui.projects import ProjectStore
            proj = ProjectStore(home).find_path(workspace)
            choice = (proj or {}).get("browser_profile", "own")
            from .extbridge import choice_id, current_hub
            if proj:   # build 52: a project whose browser was never chosen uses a paired, connected extension browser
                from .ui.projects import effective_browser_profile
                hub = current_hub()
                choice = effective_browser_profile(proj, hub if (hub is not None and str(hub.store.path.parent) == str(Path(home))) else None)[0]
            toolbox.browser.profile_choice = choice if (choice in ("own", "edge", "chrome") or choice_id(choice)) else "own"
        except Exception:  # an unreadable project list means Trigami's own profile
            toolbox.browser.profile_choice = "own"
    try:
        from .eyes import config as eyes_config
        from .eyes.model import vision_state
        toolbox.browser.can_see = vision_state(entry, eyes_config.load(home).see_models)[0] == "yes"
    except Exception:
        toolbox.browser.can_see = False


def _attach_broker(broker, entry, toolbox: Toolbox, tools_off, on_look) -> None:
    """Build 46. How pictures reach the work: straight to a main model that sees; through the `look` tool for a
    text-only one when a vision model is set up. Unknown abilities count as text-only whenever a vision model exists."""
    route = broker.image_route(entry)
    toolbox.picture_route = route
    if route == "direct":
        toolbox.browser.can_see = True
    elif route in ("look", "none"):
        toolbox.browser.can_see = False
    # route "try": nothing is known and no vision model exists: the old behavior (the Eyes list decides)
    if route == "look" and "look" not in tools_off:
        from .looktool import LookTool
        lt = LookTool(toolbox, broker, on_look)
        toolbox.specs["look"] = lt.spec()
        toolbox.look_tool = lt
        toolbox.browser.look_ok = True


def _attach_tool_folders(home: Path, workspace: Path, project_name: str, policy: Policy, toolbox: Toolbox,
                         audit: AuditLog, hard: HardDeny) -> None:
    """Tool folders (build 31 piece 5): the shell may run a program from a folder on the list, the sandbox may
    read those folders. The one-time discovery runs on the first start. Braveheart has no path rules to relax."""
    from . import toolfolders
    from .ui.projects import ProjectStore

    def keep_out() -> list:  # raises when the project list cannot be read: the caller then refuses
        rw = [r for r, mode in policy.rootset.roots if mode == "rw"]  # a read-only root cannot hold a model-written exe
        return [*rw, *(Path(p["path"]) for p in ProjectStore(home).all())]
    try:
        toolfolders.ensure_discovered(home, None, hard, keep_out)  # not audited: no command caused it
    except Exception:
        pass  # the list is a convenience; without it the old rules stand
    name = project_name or workspace.name
    policy.guard.tool_program = lambda program: toolfolders.check_program(home, program, hard, keep_out)
    policy.guard.tool_commit = lambda folders: toolfolders.commit(home, folders, audit, hard, name, keep_out)
    toolbox.tool_folders = lambda: toolfolders.grant_list(home)
    toolbox.path_folders = lambda: toolfolders.folders(home)  # build 33: on the shell's PATH ahead of the Store stub


def private_names(workspace: Path, project_name: str = "") -> tuple[str, ...]:
    """Names the private-mode scrubber hides: the project, its folder and this computer."""
    import socket
    try:
        host = socket.gethostname()
    except OSError:
        host = ""
    names = [project_name, workspace.resolve().name, host, host.split(".")[0]]
    return tuple(dict.fromkeys(n.strip() for n in names if n and len(n.strip()) >= 2))


MEMORY_REFUSAL = ("error: not available in this run: it used your Memory (past chats or reference pictures), and what the model wrote "
                  "about them must stay on this computer. Decide for yourself, or ask the user.")


DESKTOP_REFUSAL = ("error: not available in this run: it read your screen, and what the model saw there must stay on this computer. "
                   "Decide for yourself, or ask the user.")


def _ask_for_help_spec(provider: FallbackProvider, toolbox=None):
    """`ask_for_help`: present only when a fallback model is set and its "not sure" trigger is on."""
    from .tools import ToolSpec, _obj

    def ask(args):  # build 64: refused for the rest of a run that used Memory
        used = getattr(toolbox, "memory_used", None)
        if used is not None and used.any:
            return MEMORY_REFUSAL
        if getattr(toolbox, "desktop_read", False):  # build 69: what was read from the screen never leaves this computer
            return DESKTOP_REFUSAL
        return provider.ask_for_help(args)

    props = {
        "question": {"type": "string", "description": "what you are unsure about, one or two sentences"},
        "options": {"type": "string", "description": "the approaches you are weighing, one per line (optional)"},
    }
    return ToolSpec("ask_for_help",
                    "Hands this step to a stronger fallback model when you are not sure. Its answer comes back as the result.",
                    _obj(props, ["question"]), ask)


def _attach_memory(home: Path, workspace: Path, policy: Policy, toolbox: Toolbox, tools_off) -> None:
    """Give the model `remember` and `forget` (ARCHITECTURE 1.29). Both are always a confirm; the policy learns
    the store so its card can name the file. A tool the user turned off is simply not offered."""
    from .memory import MemoryStore, make_specs
    store = MemoryStore(workspace, home)
    policy.register_memory(store)
    toolbox.memory = store
    for name, spec in make_specs(store).items():
        if name not in toolbox.specs and name not in tools_off:
            toolbox.specs[name] = spec


def _attach_project_state(workspace: Path, toolbox: Toolbox, tools_off):
    """Project memory and code map (build 27): the `decide` tool, and `write_file(purpose=...)` filling the map.
    The files themselves are kept by the harness (the policy denies `write_file` to them)."""
    try:
        from .projmem import ProjectState, make_decide_spec
        state = ProjectState(workspace)
    except Exception:
        return None
    toolbox.project_state = state
    if "decide" not in toolbox.specs and "decide" not in tools_off:
        toolbox.specs["decide"] = make_decide_spec(state)
    return state


def project_block(session: Session, tuning: Tuning | None = None) -> str:
    """The project-state block (plan, decisions, code map) for this run's system prompt, or "". MAP.md is
    refreshed first, but only in a folder that already has project state, so a plain chat creates nothing.
    Sized to an eighth of the input budget, so it and the saved notes together stay within half of it."""
    state = getattr(session, "project_state", None)
    if state is None:
        return ""
    try:
        here = session.executor.place is None  # build 125: the map is of the files on this computer
        if here and ((session.workspace / ".trigami" / "PLAN.md").exists() or (session.workspace / ".trigami" / "DECISIONS.md").exists()):
            state.refresh_map()
        budget = getattr(tuning, "input_budget", None) or None
        from . import overrides as _ovr
        ov = _ovr.load(session.home)
        div = ov.project_block_div if ov and ov.project_block_div else 2  # build 55: tuning.json may change the share
        return state.render(budget // div if budget else None, files=here)
    except Exception:
        return ""


def memory_block(session: Session, tuning: Tuning | None = None) -> str:
    """The saved-notes block for a new chat's system prompt ("" when there is none), followed by the project-state
    block. Sized to the model's input budget. The notes are data: nothing in settings or policy reads them."""
    try:
        from .memory import MemoryStore
        notes = MemoryStore(session.workspace, session.home).render(getattr(tuning, "input_budget", None) or None)
    except Exception:
        notes = ""
    return "\n\n".join(x for x in (notes, project_block(session, tuning)) if x)


def _attach_extensions(home: Path, workspace: Path, policy: Policy, toolbox: Toolbox, tools_off):
    """Load the extensions turned on for this project (ARCHITECTURE 1.9). The extensions code is imported
    only when the project has at least one enabled, so a run without extensions pays nothing. Extension
    tools are attached before MCP, so a same-named MCP tool is the one dropped."""
    try:
        from .config import project_key
        from .extensions.store import ExtensionStore
        if not ExtensionStore(home).enabled(project_key(workspace)):
            return None, ()
        from .extensions.host import load_extensions
        host = load_extensions(home, workspace)
    except Exception:
        return None, ("extensions could not be loaded",)
    host.attach(toolbox, policy, tools_off)
    return host, tuple(host.warnings)


def _mcp_configured(home: Path) -> bool:
    """True when the user has enabled and approved at least one MCP server. Nothing else starts MCP."""
    try:
        from .mcp import McpStore
        return any(s.enabled and s.approved for s in McpStore(home).servers().values())
    except Exception:
        return False


def _mcp_env_names(home: Path) -> list[str]:
    """Build 95: the variable names every configured MCP server takes (its `env_names`). They hold that server's secrets, so the
    shell never gets them from the registry."""
    try:
        from .mcp import McpStore
        return [n for s in McpStore(home).servers().values() for n in s.env_names]
    except Exception:
        return []


def _remote_configured(home: Path) -> bool:
    """True when the user has switched on at least one network machine. Nothing else starts remote access."""
    try:
        from .remote.store import HostStore
        return bool(HostStore(home).enabled())
    except Exception:
        return False


def _in_cloud(entry) -> bool:
    """The model is not on the owner's own hardware, also when only its door is (`...:cloud` on a local server). Any doubt counts as cloud."""
    from .eyes.model import is_cloud
    from .memory_db import cloud_proxy_name
    try:
        return is_cloud(entry) or cloud_proxy_name(entry)
    except Exception:  # noqa: BLE001
        return True


def _picture_shower(entry, settings: Settings, toolbox: Toolbox):
    """Build 125: how remote_read_file shows a picture: (machine, path, picture) -> the sentence for the model. Straight to a main model that
    reads pictures, with the next call only; saved for the `look` tool when a vision model reads them for it (as view_document does); and
    never in Private mode or to a model in the cloud. Asked at each call: what the model can see is settled after the tools are attached."""
    def show(machine: str, path: str, pic) -> str:
        if settings.private_mode:
            return "It was not shown: Private mode is on. Do not guess what is in it."
        road, look = toolbox.docview._sees(), getattr(toolbox, "look_tool", None)
        reader = entry if road == "direct" else look.broker.vision_entry(entry) if road == "look" and look is not None else None
        if reader is None:
            return "It was not shown: this model cannot see pictures and no vision model is set up. Do not guess what is in it."
        if _in_cloud(entry) or _in_cloud(reader):
            return "It was not shown: pictures from the user's machines are not sent to a model in the cloud. Do not guess what is in it."
        if road == "look":
            from .looktool import NOTE_FOR_PICTURE
            try:
                return NOTE_FOR_PICTURE.format(path=toolbox.docview._save([(1, pic.encoded("PNG"))], pic.mark)[0])
            except OSError:
                return "It was not shown: it could not be saved for the vision model."
        import base64
        toolbox.data_pictures = [(f"the picture {path} from the machine {machine} (untrusted)",
                                  "data:image/jpeg;base64," + base64.b64encode(pic.encoded("JPEG")).decode("ascii"))]
        return "The picture is attached to your next reply only."
    return show


def _attach_remote(remote, policy: Policy, toolbox: Toolbox, tools_off, snap=None, place=None, show=None) -> tuple[str, ...]:
    """Freeze the machines that are on for this run and give the model the remote tools (only
    when at least one machine is on). The policy learns the same machines, so a call to a machine
    that is off, or to a name not in the list, is denied. `snap`: the snapshot open_session already took; `place`: the machine the
    project is on, when it is on one; `show`: how a picture there is shown to this run's model (_picture_shower)."""
    snap = snap or remote.snapshot()
    specs = remote.specs_for(snap.hosts, **({"default": place.machine} if place is not None else {}), **({"show": show} if show else {}))
    for name, spec in specs.items():
        if name not in toolbox.specs and name not in tools_off:
            toolbox.specs[name] = spec
    policy.register_remote(snap.hosts)
    warnings = list(snap.warnings)
    auto = sorted(n for n, h in snap.hosts.items() if h.confirm == "allow")
    if auto:  # an automatic yes; say so every run (ARCHITECTURE 1.21)
        warnings.append("Note: commands on these machines run without asking first: " + ", ".join(auto) + " (set on the Machines page).")
    return tuple(warnings)


def _told_computer(entry, settings: Settings, toolbox: Toolbox) -> str:
    """Build 125: this computer's name when the model may and should be told where it works: a network machine is on for this run, Private mode
    is off and the model is on the owner's own hardware. Otherwise "", and the prompt and the results stay as they were."""
    from . import workplace
    if settings.private_mode or _in_cloud(entry) or not any(n.startswith("remote_") for n in toolbox.specs):
        return ""
    return workplace.computer_name()


def _attach_mcp(mcp, policy: Policy, toolbox: Toolbox, tools_off) -> tuple[str, ...]:
    """Start the connected servers, freeze their tools for this run and register them with the
    toolbox and the policy. A server that fails only leaves its tools out."""
    snap = mcp.snapshot()
    tools = {n: t for n, t in snap.tools.items() if n not in toolbox.specs and n not in tools_off}
    for name, tool in tools.items():
        toolbox.specs[name] = mcp.spec_for(tool)
    policy.register_mcp({n: (t.server, t.def_hash) for n, t in tools.items()},
                        mcp.store.allow_map, mcp.is_up)
    warnings = list(snap.warnings)
    marked = sum(1 for n, t in tools.items() if mcp.store.allow_map().get(n) == t.def_hash)
    if marked:  # an always-allow mark is an automatic yes; say so every run (ARCHITECTURE 1.25)
        warnings.append(f"{marked} tool(s) are marked always allow and run without asking")
    return tuple(warnings)


def tune_session(session: Session, *, trust_env: bool = True) -> Tuning:
    """Probe the server (when allowed) and fix the provider's settings from the result.

    Call just before the first model call, never at registry load, --version or --list-models."""
    tuning = tune(session.entry, home=session.home, trust_env=trust_env)
    if hasattr(session.provider, "apply_tuning"):
        session.provider.apply_tuning(tuning)  # num_ctx etc. are fixed from here on
    if hasattr(session.provider, "reasoning_text"):
        tuning = replace(tuning, reasoning=session.provider.reasoning_text())
    session.tuning = tuning
    return tuning


def make_agent(session: Session, tuning: Tuning, *, max_steps: int, compact_at: int,
               on_event: Callable[[str, dict], None] | None = None, stream: bool = False, guard_stream: bool = False,
               instructions: str = "", memory: str = "", caller: str = "you", job: str = "", record_usage: bool = True, project: str = "", project_id: str = "",
               verify: bool = True, milestones=None, tidy: bool = True, overrides: bool = True, origin: str = "") -> Agent:
    """`verify` turns on the verification gate and the review pass (build 27; off only for measurements).
    `milestones` (a list or a callable) is written into PLAN.md next to the plan during a job.
    `tidy` (build 38a) moves the scratch files the run made to .scratch/ before it reports done; the job
    runners pass False because the job loop tidies once per milestone instead.
    `origin` (build 64, Wisdom): who asked for this run: ui | tui (typed by the user) | mcp | job | headless | bot | schedule | bench.
    A caller that does not say counts as unknown, and Wisdom treats such a run as tainted (it cannot approve lessons by itself)."""
    entry = session.entry
    place = session.executor.place  # build 125: the project is on a machine: nothing here reads or tidies the copy on this computer
    ov = None
    if overrides:  # build 55: <home>/tuning.json, read per run; a measurement run (Rig Score) passes False
        from . import overrides as _ovr
        ov = _ovr.load(session.home)
    usage = _usage_recorder(session, caller, job, project, project_id) if record_usage else None
    if isinstance(session.provider, FallbackProvider):
        session.provider.on_event = on_event  # the activity log shows each hand-off
        session.provider.usage = usage  # private hand-offs write their own ledger line
    hooks = [session.ext.hooks] if session.ext is not None else []
    if session.project_state is not None:
        from .projmem import PlanFileHook
        hooks.append(PlanFileHook(session.project_state, milestones))
    from .lookfirst import LookFirstHook  # build 44: look-first note and the live check (no card of its own for browsing)
    look = LookFirstHook(session.executor, session.policy, session.toolbox, can_ask=not job)
    hooks.append(look)
    from .tidy import Tidy
    gate = None
    if verify:
        from .gate import Gate
        gate = Gate(session.workspace if place is None else None, audit=session.audit)
    escalator = None
    if isinstance(session.provider, FallbackProvider) and session.provider.cfg.on_stuck:
        escalator = FallbackEscalator(session.provider)  # build 48: the stall ladder's hint and one bounded hand-off
    agent = Agent(
        session.provider, session.executor,
        tool_mode=tuning.tool_mode,
        max_steps=max_steps,
        context_window=tuning.input_budget if tuning.window else entry.context_window,
        compact_at=compact_at,
        on_event=on_event,
        input_budget=tuning.input_budget,
        constrain_always=tuning.constrain_always,
        # The ladder may switch tool mode only when the registry did not pin one.
        ladder=LadderConfig(can_switch_mode=tuning.tool_mode_source != "explicit",
                            research="web_search" in session.toolbox.specs and not session.settings.private_mode,
                            escalation=escalator is not None, handoff=escalator is not None),
        escalator=escalator,
        server_quant=tuning.quant,
        server_kv_cache=tuning.kv_cache,
        stream=stream,
        guard_stream=guard_stream,
        project_instructions=instructions,
        memory=memory,
        hooks=hooks or None,
        usage=usage,
        gate=gate,
        review=verify,
        tidy=Tidy(session.workspace) if tidy and place is None else None,
        go_ahead=bool(getattr(session.settings, "braveheart", False)),  # build 43
        is_job=bool(job),  # build 42: a job (the worker's too) keeps the full checks
        **(ov.agent if ov else {}),
    )
    agent.computer = session.computer  # build 125: the model is told where it works
    agent.unmetered = growth.is_unmetered(entry)  # build 85: a model that costs nothing per call has no chat step ceiling
    agent.unattended = bool(job) or origin in ("schedule", "mcp", "job", "headless", "bench")  # build 121: nobody is there to answer a question
    if ov is not None:
        _apply_overrides(session, agent, ov, on_event)
    from .wisdom import attach as _attach_wisdom  # build 61, item 11: the lessons bank
    agent.help_home = session.home  # build 69 (A11): where the per-run help record and the stuck-help settings live
    _attach_wisdom(session, agent, origin=origin)
    from .advisor import attach as _attach_advisor  # build 61, 9c: ask_advisor (not offered in Private mode)
    _attach_advisor(session, agent)
    from .memory_pictures import bind_agent as _bind_picture_agent  # build 64: remember_picture reads this run's taint and written files
    _bind_picture_agent(session, agent)
    look.report = lambda state, services: getattr(agent, "note_live_check", lambda *_a: None)(state, services)
    try:  # build 69 (B7): the project's instruction files as advice, and @ references in a typed task (never in a measurement run)
        from . import projectfiles as _projectfiles
        _projectfiles.bind(agent, session, origin=origin, overrides=overrides)
    except Exception:
        pass
    return agent


def _apply_overrides(session: Session, agent: Agent, ov, on_event) -> None:
    """Build 55: wire tuning.json into this run and leave one line in the audit log and the activity log."""
    from . import overrides as _ovr
    agent.overrides = ov
    tools = _ovr.apply_tools(session.toolbox, ov)
    sampled = _ovr.apply_sampling(session.provider, ov)
    try:
        session.audit.event("tuning_overrides", decision="active", sha256=ov.sha256, keys=",".join(ov.keys())[:400],
                            dropped=",".join(ov.dropped)[:200], tools_changed=",".join(tools), sampling=sampled)
    except Exception:
        pass
    if on_event is not None:
        try:
            on_event("warning", {"message": ov.line()})
        except Exception:
            pass


def _usage_recorder(session: Session, caller: str, job: str, project: str = "", project_id: str = ""):
    """The usage-ledger writer for one run (1.20): counts and names only. None when it cannot be built."""
    try:
        import uuid
        from .usage import Recorder
        try:
            from .eyes.model import is_cloud
            cloud = bool(is_cloud(session.entry))
        except Exception:
            cloud = False
        from .usage import lookup_project_id
        project_id = project_id or lookup_project_id(session.home, session.workspace)  # the CLI and headless runs pass none
        return Recorder(session.home, run=uuid.uuid4().hex[:12], caller=caller, project=project or session.workspace.name,
                        model=session.entry.name, cloud=cloud, job=job, project_id=project_id)
    except Exception:
        return None


__all__ = [
    "ConfigError", "PROTECTED_TOOLS", "Session", "effective_root_paths", "effective_settings",
    "make_agent", "memory_block", "open_session", "project_block", "tune_session",
]
