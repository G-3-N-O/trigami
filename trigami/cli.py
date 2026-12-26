"""Command line entry point: python -m trigami --model NAME "task"."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

from . import __version__, brand, integrity
from .calibrate import CalibrationFailed, needle_probe, run_calibration
from .config import (
    BRAVEHEART_PHRASE, ConfigError, RootSpec, banner_lines, config_home,
    project_policy_path, save_settings,
)
from .frozen import dispatch_internal, is_frozen
from .registry import RegistryError, find_registry_path, load_registry
from .runlock import RunLock
from .session import TerminalConfirm, effective_root_paths, effective_settings, make_agent, memory_block, open_session, tune_session
from .track import DEFAULT_COMPACT_AT
from .tuning import is_local_host, origin_of, save_calibration, tuning_details, tuning_line, with_calibration, with_recall


def default_workspace() -> Path:
    """The repo's own workspace/ dir when run from a checkout, else ./workspace."""
    if is_frozen():  # packaged: never next to the exe or in whatever folder a shortcut started in
        return Path.home() / "Trigami" / "workspace"
    repo = Path(__file__).resolve().parent.parent
    if (repo / "pyproject.toml").is_file():
        return repo / "workspace"
    return Path.cwd() / "workspace"


_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
MAX_CONFIRM_CHARS = 20_000


def clean(text: object) -> str:
    """Strip control characters (ESC sequences, CR, BEL...) except newline and tab.

    Everything the CLI prints that came from a model, a tool or a server goes
    through this so it cannot rewrite the terminal.
    """
    return _CONTROL_CHARS.sub("", str(text))


def describe_call(tool: str, args: dict) -> str:
    """The exact payload, JSON-escaped so nothing is hidden or can mimic the prompt."""
    if tool == "write_file" and isinstance(args.get("content"), str):
        shown = {k: v for k, v in args.items() if k != "content"}
        return (f"{json.dumps(shown)} content: {len(args['content'])} characters "
                f"({len(args['content'].encode('utf-8', 'replace'))} bytes)")
    return json.dumps(args)


def cli_confirm(tool: str, args: dict, reason: str) -> bool:
    """Interactive confirm. With no terminal to ask, the answer is no."""
    if not sys.stdin or not sys.stdin.isatty():
        print(f"[declined: {clean(tool)} needs confirmation and no terminal is available]", file=sys.stderr)
        return False
    shown = describe_call(tool, args)
    if len(shown) > MAX_CONFIRM_CHARS:
        print(f"[declined: {clean(tool)} call is too large to review ({len(shown)} characters)]", file=sys.stderr)
        return False
    print(f"\nConfirm tool call: {clean(tool)} {shown}\nReason: {clean(reason)}", file=sys.stderr)
    try:
        answer = input("Run it? [y/N] ")
    except (EOFError, KeyboardInterrupt):
        return False
    return answer.strip().lower() in ("y", "yes")


def workspace_problem(workspace: Path) -> str:
    """Reason a folder is too broad to use as the jail, or ''."""
    ws = workspace.resolve()
    if ws == Path(ws.anchor):
        return "a drive or filesystem root"
    try:
        home = Path.home().resolve()
    except (RuntimeError, OSError):
        return ""
    if ws == home or ws in home.parents:
        return "your home directory (or a folder containing it)"
    return ""


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog=brand.PRODUCT_NAME, description=brand.PRODUCT_TAGLINE)
    p.add_argument("task", nargs="?", help="the task for the agent")
    p.add_argument("--model", help="model name from the registry")
    p.add_argument("--models", help="path to models.toml or models.json")
    p.add_argument("--workspace", help="folder the file tools and shell are confined to")
    p.add_argument("--profile", choices=["safe", "trusted-machine"],
                   help="run with this profile instead of the one in the policy files")
    p.add_argument("--root", action="append", metavar="PATH=ro|rw",
                   help="allowed root for this run (repeatable); replaces the roots in the policy files")
    p.add_argument("--braveheart", action="store_true",
                   help="turn every prompt off for this run (asks you to type a confirmation phrase)")
    p.add_argument("--private", action="store_true",
                   help="private mode for this run: a fallback hand-off sends only a short scrubbed question, "
                        "after you approve the exact text")
    p.add_argument("--show-policy", action="store_true", help="print this project's policy file path and effective settings")
    p.add_argument("--init-policy", action="store_true", help="write a default policy file for this project if none exists")
    p.add_argument("--max-steps", "--budget", dest="max_steps", type=int, default=150,
                   help="step budget: stop after N model calls (default 150); --budget is the same setting")
    p.add_argument("--compact-at", type=int, metavar="PERCENT", default=None,
                   help="compact the history when it reaches this percent of the model's context_window "
                        "(default: the registry's compact_at, else 80; needs context_window in the registry)")
    p.add_argument("--reasoning", choices=["low", "medium", "high", "default"], default=None,
                   help="Reasoning level for a model whose registry entry declares `reasoning` "
                        "(default: medium; 'default' sends nothing)")
    p.add_argument("--calibrate", action="store_true",
                   help="measure how reliably the model makes tool calls (native vs text) and remember "
                        "the result for tool_mode = \"auto\"; asks first because it wakes the model")
    p.add_argument("--probe-recall", action="store_true",
                   help="test long-context recall with two long prompts (asks first; slow on big windows)")
    p.add_argument("--show-tuning", action="store_true", help="print the details behind the tuning line")
    p.add_argument("--max-output", type=int, default=8000, help="max characters of tool output kept")
    p.add_argument("--list-models", action="store_true")
    p.add_argument("--quiet", action="store_true", help="hide the activity log")
    p.add_argument("--version", action="store_true")
    p.add_argument("--about", action="store_true", help="print the name, version and build")
    return p


def _effective_settings(args, workspace: Path, home: Path):
    """Policy files, then this run's flags. Raises ConfigError."""
    return effective_settings(
        workspace, home, profile=args.profile,
        roots=tuple(parse_root_flag(r) for r in args.root) if args.root else None,
        private=bool(getattr(args, "private", False)))


def _policy_command(args) -> int:
    workspace = Path(args.workspace) if args.workspace else default_workspace()
    home = config_home()
    path = project_policy_path(workspace, home)
    try:
        if args.init_policy:
            if path.exists():
                print(f"policy file already exists: {path}")
            else:
                from .config import Settings
                save_settings(path, Settings())
                print(f"wrote default policy file: {path}")
        if args.show_policy:
            from .config import dump_toml
            print(f"project policy file: {path}")
            print(dump_toml(_effective_settings(args, workspace, home)))
    except (ConfigError, OSError) as exc:
        print(f"error: {clean(exc)}", file=sys.stderr)
        return 2
    return 0


def _log(kind: str, data: dict) -> None:
    if kind == "model":
        who = f" ({clean(data['model'])[:64]})" if data.get("model") else ""
        print(f"[step {data['step']}] model replied{who}", file=sys.stderr)
    elif kind == "fallback":
        print(f"[fallback] {clean(data['from'])[:64]} -> {clean(data['to'])[:64]}: {clean(data['why'])[:200]}",
              file=sys.stderr)
    elif kind == "tool":
        out = clean(data["output"]).replace("\n", " ").replace("\t", " ")[:120]
        print(f"[tool] {clean(data['name'])[:80]} -> {data['status']}: {out}", file=sys.stderr)
    elif kind == "retry":
        print(f"[retry] {clean(data['reason'])}", file=sys.stderr)
    elif kind == "error":
        print(f"[error] {clean(data['message'])}", file=sys.stderr)
    elif kind == "warning":
        print(f"[warning] {clean(data['message'])}", file=sys.stderr)
    elif kind == "model_waiting":
        print(f"[waiting] {clean(data.get('message', ''))}", file=sys.stderr)
    elif kind == "progress":
        print(f"[plan] {data['done']}/{data['total']} steps done", file=sys.stderr)
    elif kind == "loop":
        print(f"[{clean(data['kind'])}] {data['action']}: {clean(data['reason'])}", file=sys.stderr)
    elif kind == "compaction":
        print(f"[compaction] {data['before']} -> {data['after']} messages ({data['method']})", file=sys.stderr)
    elif kind == "ladder":
        print(f"[stuck] {clean(data['rung'])}: {clean(data.get('status', ''))}", file=sys.stderr)
    elif kind == "tool_mode":
        print(f"[tool mode] {clean(data['from'])} -> {clean(data['to'])} ({clean(data['reason'])})", file=sys.stderr)
    elif kind == "context_pct":
        print(f"[context] {data['pct']}% of {data['window']} tokens", file=sys.stderr)


def tty_ask_ok(question: str) -> bool:
    """Ask a yes/no question. With no terminal to ask, the answer is no."""
    if not sys.stdin or not sys.stdin.isatty():
        print("[declined: this needs your OK and no terminal is available]", file=sys.stderr)
        return False
    print("\n" + question, file=sys.stderr)
    try:
        answer = input("Continue? [y/N] ")
    except (EOFError, KeyboardInterrupt):
        return False
    return answer.strip().lower() in ("y", "yes")


BRAVEHEART_WARNING = (
    "\nBRAVEHEART is on for this run. There are no prompts and the OS sandbox is off:\n"
    "commands, file changes and web requests run exactly as you. The protect lines (settings, program files, wipe commands) stay on. Network machines\n"
    "keep their own settings. Everything is still written to the audit log. Turn it off by starting\n"
    "without --braveheart (and without 'braveheart = true' in config.toml).\n"
)


def warn_braveheart() -> str:
    """One plain warning, then done: the flag itself is the consent. Returns the phrase the callers compare."""
    print(BRAVEHEART_WARNING, file=sys.stderr)
    return BRAVEHEART_PHRASE


def parse_root_flag(text: str) -> RootSpec:
    path, sep, mode = text.rpartition("=")
    if not sep or mode not in ("ro", "rw") or not path:
        raise ConfigError(f"--root needs PATH=ro or PATH=rw, got '{text}'")
    return RootSpec(path if path == "*" else str(Path(path).resolve()), mode)


def print_banner(settings, stream=None) -> None:
    lines = banner_lines(settings)
    if not lines:
        return
    stream = stream or sys.stderr
    color = bool(getattr(stream, "isatty", lambda: False)())
    on, off = ("\x1b[1;97;41m", "\x1b[0m") if color else ("", "")
    print(file=stream)
    for line in [brand.banner_title(__version__), *lines]:
        print(f"{on} {line} {off}", file=stream)
    print(file=stream)


def _calibrate(args, entry, provider, toolbox, tuning, home, ask_ok):
    if tuning.hosted:
        print("calibration is for local models; skipped for a hosted API", file=sys.stderr)
        return tuning
    if not ask_ok("Calibration sends about 12 short requests to your model to see how reliably it makes "
                  "tool calls. It wakes the model and uses its compute. Nothing is executed." + _cost_note(entry)):
        print("calibration skipped (not confirmed)", file=sys.stderr)
        return tuning
    try:
        result = run_calibration(provider, toolbox, tuning)
    except CalibrationFailed as exc:
        print(f"calibration failed: {clean(exc)}", file=sys.stderr)
        return tuning
    if tuning.identity_known:  # never save under a guessed identity
        save_calibration(home, tuning.engine, entry.model, tuning.identity, result,
                         origin=origin_of(entry.base_url))
    return with_calibration(tuning, entry, result)


def _cost_note(entry) -> str:
    if is_local_host(entry.base_url) or entry.pair:  # a paired model runs on your own computer
        return ""
    return " This model is not on this machine or network, so it may cost money on a paid API."


def _recall(entry, provider, tuning, ask_ok):
    if not ask_ok(f"The recall probe sends two long prompts (about {tuning.input_budget // 2} and "
                  f"{int(tuning.input_budget * 0.9)} tokens) to your model. This can take minutes on a slow machine." + _cost_note(entry)):
        print("recall probe skipped (not confirmed)", file=sys.stderr)
        return tuning
    return with_recall(tuning, needle_probe(provider, tuning.input_budget), entry)


def _sandbox_network_command(rest: list[str]) -> int:
    from . import sandbox, sandbox_net
    action = rest[0] if rest else "status"
    if action not in ("status", "install", "remove"):
        print("usage: trigami sandbox-network status|install|remove", file=sys.stderr)
        print("  install  set up the Windows network block (one administrator approval)", file=sys.stderr)
        print("  remove   take it away again (also run this before you uninstall Trigami)", file=sys.stderr)
        return 2
    if action != "status":
        if not sandbox_net.IS_WINDOWS:
            print("The network block is set up only on Windows; on Linux the sandbox needs no setup.", file=sys.stderr)
            return 2
        ok, msg = sandbox_net.run_elevated(action)
        sandbox_net.forget_probe()
        if not ok:
            print(f"error: {clean(msg)}", file=sys.stderr)
            return 1
    st = sandbox.network_status("block")
    print(("Network block: ON. " if st["blocked"] else "Network block: off. ") + clean(st["note"]))
    return 0


def main(argv: list[str] | None = None, *, confirm=cli_confirm, trust_env: bool = True,
         braveheart_prompt=warn_braveheart, ask_ok=tty_ask_ok) -> int:
    if argv is None:
        argv = sys.argv[1:]
    internal = dispatch_internal(argv)  # hidden helper commands of the packaged exe (frozen.py)
    if internal is not None:
        return internal
    if argv and argv[0] == "license":
        # `trigami license status|activate KEY|trial|check|deactivate`: the Pro license (docs/LICENSING.md).
        from .licensing.cli import license_main
        return license_main(list(argv[1:]))
    if argv and argv[0] == "gui":
        # `trigami gui [--host H] [--port N] [--no-window] [--print-url] [--model M] ...`
        from .ui.launch import main as gui_main
        return gui_main(list(argv[1:]))
    if argv and argv[0] == "sandbox-network":
        # `trigami sandbox-network status|install|remove`: the Windows network block of the OS sandbox (1.23).
        return _sandbox_network_command(list(argv[1:]))
    if argv and argv[0] == "serve-mcp":
        # `trigami serve-mcp --caller NAME`: Trigami as a worker for Claude Code, Claude Desktop or Codex.
        from .mcpserver.cli import serve_main
        return serve_main(list(argv[1:]))
    if argv and argv[0] == "worker":
        from .mcpserver.cli import worker_main
        return worker_main(list(argv[1:]))
    if argv and argv[0] == "job":
        # `trigami job start "goal" | status | stop | resume`: a long goal as milestones with git checkpoints (1.31).
        from .job.cli import job_main
        return job_main(list(argv[1:]), confirm=confirm, trust_env=trust_env)
    if argv and argv[0] == "tui":
        # `trigami tui [--model M] [--models PATH] [--workspace DIR] [--braveheart]`. Lazy: the
        # terminal view's libraries load only here, and only when the optional extra is installed.
        from .tui import main as tui_main
        return tui_main(list(argv[1:]))
    if argv and argv[0] == "basalt-setup":
        # `trigami basalt-setup [--dry-run] [--out DIR] [--basalt-dir DIR]`: run Qwen3.8-Flash-Next on this PC with Basalt.
        from .setup.basalt_setup import main as basalt_main
        return basalt_main(list(argv[1:]))
    if argv and argv[0] == "share":
        # `trigami share --model M --bind ADDRESS`: lets paired computers use this PC's local model.
        # Lazy, like gui and tui: the optional `share` extra loads only here.
        try:
            from .share.cli import share_main
        except ImportError:
            print("error: sharing needs the optional extra. Install it with: pip install \"trigami[share]\"",
                  file=sys.stderr)
            return 2
        return share_main(list(argv[1:]))
    if argv and argv[0] == "pair":
        # `trigami pair [HOST]`: use a model that another of your computers shares.
        try:
            from .share.cli import pair_main
        except ImportError:
            print("error: pairing needs the optional extra. Install it with: pip install \"trigami[share]\"",
                  file=sys.stderr)
            return 2
        return pair_main(list(argv[1:]))
    args = build_parser().parse_args(argv)
    if args.version:
        print(brand.version_line(__version__))
        return 0
    if args.about:
        print("\n".join(brand.about_lines(__version__, brand.BUILD)))
        return 0
    if args.show_policy or args.init_policy:
        return _policy_command(args)
    try:
        reg_path = find_registry_path(args.models)
        registry = load_registry(reg_path)
    except RegistryError as exc:
        if args.list_models and not args.models and not os.environ.get("TRIGAMI_MODELS"):
            # A new install has no registry yet; that is a normal state, not an error.
            print("No models yet. Open Trigami (trigami gui) and use \"Find a model for this PC\", or add one in "
                  "Settings > Models.")
            return 0
        print(f"error: {clean(exc)}", file=sys.stderr)
        return 2
    if args.list_models:
        for e in registry.values():
            print(f"{e.name}\t{e.protocol}\t{e.tool_mode}\t{e.base_url}")
        return 0
    if not args.model or not (args.task or args.calibrate):
        print("error: --model NAME and a task are required", file=sys.stderr)
        return 2
    entry = registry.get(args.model)
    if entry is None:
        print(f"error: unknown model '{clean(args.model)}'. Known: {', '.join(registry)}", file=sys.stderr)
        return 2
    if args.compact_at is not None and not 10 <= args.compact_at <= 95:
        print("error: --compact-at must be a percent from 10 to 95", file=sys.stderr)
        return 2
    compact_at = args.compact_at or entry.compact_at or DEFAULT_COMPACT_AT
    workspace = Path(args.workspace) if args.workspace else default_workspace()
    problem = workspace_problem(workspace)
    if problem:
        print(f"error: refusing to use {problem} as the workspace. Pick a dedicated folder.", file=sys.stderr)
        return 2
    workspace.mkdir(parents=True, exist_ok=True)

    home = config_home()
    for line in integrity.check(home):  # a warning only: the program still runs
        print(f"warning: {clean(line)}", file=sys.stderr)
    try:
        settings = _effective_settings(args, workspace, home)
        if args.braveheart:
            # One plain warning; the flag is the consent.
            if braveheart_prompt() != BRAVEHEART_PHRASE:
                print("error: braveheart was not confirmed, so it is NOT on. Nothing was run.", file=sys.stderr)
                return 2
        # Remote-safety and config-outside-roots checks run inside open_session (shared with the GUI);
        # the banner is shown (even with --quiet) as soon as they pass.
        asking = TerminalConfirm(confirm)
        session = open_session(
            entry=entry, registry=registry, reg_path=reg_path, workspace=workspace, home=home,
            settings=settings, confirm=asking, trust_env=trust_env, max_output=args.max_output,
            braveheart=bool(args.braveheart), on_banner=print_banner,
            reasoning=args.reasoning,
        )
        settings, asking.provider = session.settings, session.provider
    except ConfigError as exc:
        print(f"error: {clean(exc)}", file=sys.stderr)
        return 2

    # One task at a time across the app window, the terminal view, the worker server and this command.
    runlock = RunLock(home)
    if not runlock.acquire("the Trigami command line"):
        session.close()
        who = clean(runlock.owner() or "another program")[:80]
        print(f"error: another Trigami task is running (started by {who}). Try again when it finishes.",
              file=sys.stderr)
        return 2
    provider = session.provider
    toolbox = session.toolbox
    try:
        # Probes run here, just before the first model call (never at registry load,
        # --version or --list-models), and never for hosted APIs.
        tuning = tune_session(session, trust_env=trust_env)
        if args.calibrate:
            tuning = _calibrate(args, entry, provider, toolbox, tuning, home, ask_ok)
        if args.probe_recall and not tuning.hosted and tuning.input_budget:
            tuning = _recall(entry, provider, tuning, ask_ok)
            if hasattr(provider, "apply_tuning"):
                provider.apply_tuning(tuning)  # num_predict / max_tokens now match the shrunk budget
        if args.show_tuning:
            for line in tuning_details(tuning):
                print(f"[tuning] {clean(line)}", file=sys.stderr)
        if not args.quiet:
            print(clean(tuning_line(tuning)), file=sys.stderr)
        if not args.task:
            return 0
        agent = make_agent(session, tuning, max_steps=args.max_steps, compact_at=compact_at,
                           on_event=None if args.quiet else _log, memory=memory_block(session, tuning), origin="tui")  # typed by the user in a terminal
        result = agent.run(args.task)
    finally:
        runlock.release()
        session.close()
    print(clean(result.final))
    try:  # build 44: the run card (what you need to do, what was and was not checked)
        from .runcard import build_card, card_text
        text = card_text(build_card(result.status, result.steps, (result.timing or {}).get("wall_secs") or 0,
                                    result.card, result.facts))
        if text and (result.card or result.facts.get("live") or result.facts.get("tests") == "failed"
                     or result.facts.get("checks_not_run")):
            print("\n" + clean(text))
    except Exception:
        pass
    return 0 if result.status == "done" else 1


def entry(argv: list[str] | None = None) -> int:
    """The real program entry (console script, `python -m trigami`, the packaged exe): turns the Pro license gate
    on, then runs `main`. Unit tests call `main` directly and so are never gated."""
    from . import licensing
    mgr = None
    try:
        mgr = licensing.install(config_home())
    except Exception as exc:  # a license problem must never stop the free core from starting...
        licensing.fail_closed(type(exc).__name__)  # ...but it must not unlock Pro either: Pro stays off, the core runs
        print(f"Pro features are off: the license check could not start ({type(exc).__name__}). "
              "The free core works as usual.", file=sys.stderr)
    if mgr is not None and (argv if argv is not None else sys.argv[1:])[:1] in (["gui"], ["tui"]):
        try:
            mgr.start_background()  # re-checks the license every few hours while the window is open; never blocks
        except Exception:
            pass
    if (argv if argv is not None else sys.argv[1:])[:1] == ["gui"]:
        try:  # build 73 (134): the web UI process logs every way it can end to logs/gui.log
            from .ui import exitlog
        except Exception:
            exitlog = None
        if exitlog is not None:
            return exitlog.run(lambda: main(argv), config_home())
    return main(argv)
