"""New project with only a name, and the once-only "Start this as its own project?" offer (build 69, item 82 parts 2 and 3).

The owner's direction: one project per app, each pointed at its own folder, like Claude Desktop. No automatic subfolders and no
guessing. So: (2) a project is quick to make, asking only for a name, with the folder made under the default location; (3) a
gentle offer, once per project, when a task in a project that already holds other apps reads like a new app.

Everything here is a plain rule with no model call, so it is testable and never slow."""

from __future__ import annotations

import os
import re
from pathlib import Path

from ..cli import clean
from .projects import MAX_NAME

# ---- the name and the folder -------------------------------------------------------------------
_BAD_NAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_NAMES = frozenset({"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))})


def default_projects_base() -> Path:
    """The folder a "New project" is made in: `Trigami` in the user's own folder (the packaged app's first workspace is already
    `Trigami\\workspace`). TRIGAMI_PROJECTS_BASE overrides it (the tests, and a person who wants another place)."""
    env = os.environ.get("TRIGAMI_PROJECTS_BASE", "").strip()
    return Path(env) if env else Path.home() / "Trigami"


def check_project_name(raw: object) -> tuple[str, str]:
    """(the name, '') or ('', a plain reason it cannot be a folder name). The name is both the project's name and its folder."""
    if not isinstance(raw, str) or not raw.strip():
        return "", "Type a name for the project."
    name = clean(raw).strip()
    if len(name) > MAX_NAME:
        return "", f"Use a shorter name (at most {MAX_NAME} characters)."
    if _BAD_NAME_CHARS.search(name):
        return "", 'Use a name without these characters: \\ / : * ? " < > |'
    if name.endswith((".", " ")) or set(name) <= {"."}:
        return "", "The name cannot end with a dot or a space."
    if name.split(".")[0].strip().lower() in _RESERVED_NAMES:
        return "", "Windows does not allow that name for a folder. Pick another."
    return name, ""


def plan_new_project(name_raw: object, base: Path | None = None) -> dict:
    """Where a new project named `name_raw` would live, and what is in the way. Creates nothing.
    {"name", "path", "exists", "problem"}; `problem` is plain text or ''."""
    name, problem = check_project_name(name_raw)
    base = Path(base) if base is not None else default_projects_base()
    out = {"name": name, "path": str(base / name) if name else "", "exists": False, "problem": problem}
    if problem:
        return out
    folder = base / name
    try:
        out["exists"] = folder.exists()
        if out["exists"] and not folder.is_dir():
            out["problem"] = f'There is a file named "{name}" in {base}. Pick another name.'
    except OSError:
        out["problem"] = "Trigami cannot read that location."
    return out


# ---- the once-only offer ---------------------------------------------------------------------------
APP_MARKERS = ("package.json", "pyproject.toml", "setup.py", "requirements.txt", "index.html", "Cargo.toml", "go.mod",
               "pom.xml", "build.gradle", "main.py", "app.py", "Makefile", "manage.py")
_SKIP_DIRS = frozenset({"node_modules", "venv", ".venv", "__pycache__", "dist", "build", "target", "env"})
_VERBS = r"(?:create|build|make|write|develop|generate|design|code|start|set up|scaffold|program)"
_NOUNS = (r"(?:app|application|website|web site|webapp|web app|site|game|tool|program|api|service|bot|extension|calculator|"
          r"tracker|dashboard|landing page|cli|plugin|library|server|clone|generator|planner|manager|viewer|maker)")
_LEAD = r"(?:(?:please|kindly|can you|could you|would you|i want you to|i need you to|i would like you to|let'?s|now|next|then)[,\s]+)*"
_NEW_APP = re.compile(rf"^\s*{_LEAD}{_VERBS}\s+(?:me\s+)?(?:(?:a|an|the|my|another|one|some)\s+)?(?:new\s+)?"
                      rf"((?:[\w+#.'-]+\s+){{0,4}}?{_NOUNS})\b", re.IGNORECASE)
_CONTINUES = re.compile(r"^\s*(?:please\s+|can you\s+|could you\s+)?(?:fix|debug|update|change|improve|refactor|continue|finish|"
                        r"modify|edit|extend|rename|remove|delete|add\b.*\bto\b|tweak|polish|clean up|test)\b", re.IGNORECASE)
_FILLER = frozenset({"a", "an", "the", "my", "new", "simple", "small", "basic", "cool", "little", "quick", "another", "one", "some"})
MIN_APPS_FOR_OFFER = 2  # a project that holds this many apps (or more) is "a project that already holds other apps"


def app_entries(folder: object) -> list[str]:
    """Names of the app-like things at the top of a project folder: each subfolder that has an app marker file (package.json,
    pyproject.toml, index.html, ...) or holds at least three files of its own, and the folder itself once when it has a marker.
    Hidden and tool folders do not count. Reads the top level and one level below only; never raises."""
    found: list[str] = []
    try:
        root = Path(str(folder))
        if not root.is_dir():
            return []
        entries = sorted(root.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return []
    if any((root / m).is_file() for m in APP_MARKERS):
        found.append(root.name or "this folder")
    for sub in entries[:500]:
        try:
            if not sub.is_dir() or sub.name.startswith(".") or sub.name.lower() in _SKIP_DIRS:
                continue
            if any((sub / m).is_file() for m in APP_MARKERS):
                found.append(sub.name)
            elif sum(1 for f in sub.iterdir() if f.is_file()) >= 3:
                found.append(sub.name)
        except OSError:
            continue
    return found


def reads_like_new_app(task: object, existing: list[str] | tuple = ()) -> str:
    """'' when the task does not read like starting a new app; else a suggested project name made from the task's own words.

    The rule: the task opens with a build verb followed by an app noun ("build a recipe app", "make me a chess game"); a task that
    opens like a change to existing work ("fix ...", "add ... to ...") does not count; a task that names one of the apps already
    in the project is more work on that app and does not count."""
    text = clean(task if isinstance(task, str) else "").strip()
    if not text or len(text) > 2000:
        return ""
    if _CONTINUES.match(text):
        return ""
    m = _NEW_APP.match(text)
    if not m:
        return ""
    low = text.lower()
    for name in existing:
        n = str(name).strip().lower()
        if len(n) >= 3 and re.search(rf"(?<![\w-]){re.escape(n)}(?![\w-])", low):
            return ""
    words = [w for w in re.split(r"\s+", m.group(1)) if w and w.lower() not in _FILLER]
    return " ".join(w[:1].upper() + w[1:] for w in words)[:40].strip(" .'-") or "New app"


def new_app_offer(folder: object, task: object, *, first_message: bool = True) -> dict | None:
    """The offer for this task in this project folder, or None. Needs: the first message of a new chat, a project that already
    holds other apps, and a task that reads like a new one. {"question", "suggested_name"}."""
    if not first_message:
        return None
    apps = app_entries(folder)
    if len(apps) < MIN_APPS_FOR_OFFER:
        return None
    suggested = reads_like_new_app(task, apps)
    if not suggested:
        return None
    return {"question": "Start this as its own project?", "suggested_name": suggested, "apps_here": len(apps)}
