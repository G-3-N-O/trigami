"""`trigami serve-mcp` (the server a client launches) and `trigami worker ...` (the owner's switches)."""

from __future__ import annotations

import argparse
import re
import sys

from ..config import config_home

_LABEL = re.compile(r"[a-z0-9][a-z0-9._-]{0,39}")


def serve_main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="trigami serve-mcp", description=(
        "Run Trigami as a worker for another AI tool, over MCP on stdin and stdout. "
        "A client such as Claude Code starts this; you do not run it by hand."))
    p.add_argument("--caller", default="unknown", help="a label for the client, such as claude-code (written to the audit log)")
    p.add_argument("--models", help="path to models.toml (never taken from the current folder)")
    args = p.parse_args(argv)
    if not _LABEL.fullmatch(args.caller):
        print("error: --caller must be lowercase letters, digits, dots or dashes (at most 40)", file=sys.stderr)
        return 2
    from .server import run_stdio
    return run_stdio(config_home(), caller=args.caller, models_arg=args.models)


def _owner_present(what: str) -> bool:
    """Turning the worker on, or serving a new caller, is the owner's decision: it needs a person at a
    terminal. A program with its own shell (including a caller) has no terminal and is refused."""
    if not sys.stdin or not sys.stdin.isatty():
        print(f"error: {what} needs you at a terminal. Run this command yourself, or use the Trigami app "
              "(Settings > Connections).", file=sys.stderr)
        return False
    try:
        return input(f"{what}. Type yes to continue: ").strip().lower() == "yes"
    except (EOFError, KeyboardInterrupt):
        return False


def worker_main(argv: list[str]) -> int:
    from . import settings as ws
    from .setup_text import snippets
    p = argparse.ArgumentParser(prog="trigami worker", description="Switches for using Trigami as a worker.")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="show the worker settings")
    sub.add_parser("enable", help="allow listed callers to hand tasks to Trigami")
    sub.add_parser("disable", help="stop serving tasks (the default)")
    a = sub.add_parser("allow", help="serve this caller label (claude-code, claude-desktop, codex, or *)")
    a.add_argument("name")
    d = sub.add_parser("deny", help="stop serving this caller label")
    d.add_argument("name")
    s = sub.add_parser("setup", help="print ready-to-paste setup for each client")
    s.add_argument("--models", default="")
    args = p.parse_args(argv)
    home = config_home()
    try:
        cur = ws.load(home)
        if args.cmd in ("enable", "allow") and not _owner_present(
                "Allow other AI tools to run tasks on your local model" if args.cmd == "enable"
                else f"Serve the caller '{args.name}'"):
            return 2
        if args.cmd == "enable":
            cur = ws.update(home, {"enabled": True})
        elif args.cmd == "disable":
            cur = ws.update(home, {"enabled": False})
        elif args.cmd == "allow":
            cur = ws.update(home, {"callers": [*cur.callers, args.name]})
        elif args.cmd == "deny":
            cur = ws.update(home, {"callers": [c for c in cur.callers if c != args.name]})
        elif args.cmd == "setup":
            for item in snippets(args.models).values():
                print(f"== {item['title']} ==")
                if item.get("command_line"):
                    print(item["command_line"])
                print(f"File: {item['file_name']}\n{item['file_text']}\n")
            return 0
    except ws.WorkerSettingsError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"error: could not save: {exc}", file=sys.stderr)
        return 2
    print(f"worker: {'ON' if cur.enabled else 'off'}")
    print("callers served: " + (", ".join(cur.callers) or "none"))
    print(f"when a step needs approval: {cur.approval}")
    print(f"cloud models allowed: {'yes' if cur.allow_cloud_models else 'no'}")
    return 0
