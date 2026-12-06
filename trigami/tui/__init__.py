"""The terminal view (`trigami tui`). Needs the optional extra: pip install "trigami[tui]".

Importing this package costs nothing: the screen code (Textual) is imported only inside
`main`, after a check that gives a friendly message when the extra is missing.
"""

from __future__ import annotations

import argparse
import sys

MISSING_EXTRA = (
    "The terminal view needs an optional add-on that is not installed.\n"
    'Install it with:  pip install "trigami[tui]"\n'
    "Everything else works without it: use `trigami gui` for the app window, or `trigami --model NAME \"task\"` "
    "for the plain command line."
)


def extra_missing() -> bool:
    """True when Textual (or Rich, which it needs) cannot be imported."""
    try:
        import textual  # noqa: F401
        import rich  # noqa: F401
    except ModuleNotFoundError as exc:
        if (exc.name or "").split(".")[0] in ("textual", "rich"):
            return True
        raise
    return False


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="trigami tui", description="Trigami in the terminal.")
    p.add_argument("--model", help="model name from the registry")
    p.add_argument("--models", help="path to models.toml or models.json")
    p.add_argument("--workspace", help="project folder the file tools and shell are confined to")
    p.add_argument("--braveheart", action="store_true",
                   help="turn every prompt off for this session (asks you to type a confirmation phrase)")
    return p


def main(argv: list[str] | None = None, *, run=None) -> int:
    """Start the terminal view. `run(backend)` is injectable so tests never open a real screen."""
    args = build_parser().parse_args(list(argv or []))
    if extra_missing():
        print(MISSING_EXTRA, file=sys.stderr)
        return 1
    from ..cli import clean, default_workspace, warn_braveheart, workspace_problem
    from ..config import BRAVEHEART_PHRASE, ConfigError
    from .core import Backend

    if run is None and not (sys.stdin and sys.stdin.isatty() and sys.stdout and sys.stdout.isatty()):
        print("The terminal view needs an interactive terminal. Run it from a terminal window.", file=sys.stderr)
        return 1
    from pathlib import Path
    workspace = Path(args.workspace) if args.workspace else default_workspace()
    problem = workspace_problem(workspace)
    if problem:
        print(f"error: refusing to use {problem} as the project folder. Pick a dedicated folder.", file=sys.stderr)
        return 2
    try:
        workspace.mkdir(parents=True, exist_ok=True)
        if args.braveheart and warn_braveheart() != BRAVEHEART_PHRASE:
            print("error: braveheart was not confirmed, so it is NOT on. Nothing was started.", file=sys.stderr)
            return 2
        backend = Backend(models_arg=args.models, model=args.model, workspace=workspace)
        if args.braveheart:
            backend.braveheart(BRAVEHEART_PHRASE)
    except (ConfigError, OSError) as exc:
        print(f"error: {clean(exc)}", file=sys.stderr)
        return 2
    if run is None:
        from .app import run_tui as run
    return run(backend)
