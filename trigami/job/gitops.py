"""Git, for the job loop: the checkpoints a milestone is judged against and rolled back to.

Only the loop uses this; the model's own tools never do. Every call runs `git` with a timeout and no console window,
with the `GIT_*` variables of the environment removed (a stray `GIT_DIR` must not point it at another repository),
and leaves one short `job_git` row in the audit log. Commits carry the identity `Trigami <trigami@localhost>` so
nothing depends on the user's git settings.

The repository is always the project folder's own: if the folder has no `.git` of its own (even when it sits inside
another repository) one is created there, so `reset --hard` and `clean -fd` can never reach files outside the project.
`.trigami/` is added to `.git/info/exclude` first, so the harness's state files are never committed, reset or cleaned.
`clean` is never run with `-x`: ignored files survive a rollback.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from ..projmem import FOLDER, ProjectState

GIT_FALLBACK = r"C:\Program Files\Git\cmd\git.exe"
TIMEOUT_S = 120
BASELINE_MESSAGE = "Trigami job baseline"
GITIGNORE_MARK = "# Added by Trigami for jobs: Python byte-code is not committed"
IDENTITY = ("-c", "user.name=Trigami", "-c", "user.email=trigami@localhost", "-c", "commit.gpgsign=false")
_SHA = re.compile(r"\A[0-9a-f]{7,64}\Z")
SAFE_CONFIG = ("-c", f"core.hooksPath={os.devnull}", "-c", "core.fsmonitor=false",
               # build 36: never step into a nested repository (its own settings could name a filter)
               "-c", "diff.ignoreSubmodules=all", "-c", "submodule.recurse=false", "-c", "status.submoduleSummary=false")
# Settings that make git start a program, or work on files outside the project (core.worktree), during the commands
# Trigami runs (build 36 adds worktree, merge and diff drivers, and checks config.worktree and a .git pointer file).
_RISKY_CONFIG = ("[filter", "[include", "textconv=", "external=", "worktree=", "driver=", "command=",
                 "program=", "editor=", "sshcommand=", "=!")


def risky_git_config(workspace) -> str:
    """Why Trigami must not run git in `workspace` itself, or ''. Project code that ran in the sandbox could have
    planted settings that make git run a program outside it."""
    git = Path(workspace) / ".git"
    if git.is_file() or os.path.islink(git):
        return "the project's .git is a link or a pointer file, not a folder"
    for name in ("config", "config.worktree"):
        try:
            text = (git / name).read_text(encoding="utf-8", errors="replace").lower()
        except OSError:
            continue
        if any(k in re.sub(r"\s+", "", text) for k in _RISKY_CONFIG):
            return f"the project's git settings (.git/{name}) name a program for git to run or a folder outside the project"
    return ""
NO_GIT = ("A job needs git to save checkpoints, and git was not found on this computer. Install Git for Windows "
          "(https://git-scm.com/download/win) and try again.")


class GitError(Exception):
    """A git step failed; the message is plain words."""


def find_git() -> str | None:
    """The git program: the one on PATH, else the usual Git for Windows location, else the MinGit the installer
    bundles (build 38a), else None. A git the computer already has always wins."""
    found = shutil.which("git")
    if found:
        return found
    if os.path.isfile(GIT_FALLBACK):
        return GIT_FALLBACK
    from ..bundled import bundled_path
    return bundled_path("git") or None


def valid_sha(sha: object) -> bool:
    return isinstance(sha, str) and bool(_SHA.match(sha))


class Git:
    def __init__(self, workspace: str | os.PathLike, audit=None, exe: str | None = None, timeout: float = TIMEOUT_S) -> None:
        self.workspace = Path(workspace)
        self.audit = audit
        self.exe = exe or find_git()
        self.timeout = timeout
        if not self.exe:
            raise GitError(NO_GIT)

    # ---- the one place git runs ----------------------------------------------------------------------
    def _env(self) -> dict:
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env["GIT_TERMINAL_PROMPT"] = "0"
        return env

    def _check_repo_config(self) -> None:
        """Refuse to run git when the project's own git settings name a program git would start during a checkpoint
        (filter drivers, diff text converters or external diff, included config files). Trigami's repositories never set
        these; project code that ran in the sandbox could have."""
        why = risky_git_config(self.workspace)
        if why:
            raise GitError(f"{why} (a filter, diff converter, driver, included file or another work folder), so Trigami "
                           "will not run git there. Check that file, then try again.")

    def run(self, *args: str, ok: tuple[int, ...] = (0,)) -> tuple[int, str]:
        """(exit code, stdout). Raises GitError for a code not in `ok`, a timeout or a missing program."""
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        code, out, err = -1, "", ""
        self._check_repo_config()
        try:
            # Project code runs inside the sandbox but can write the project's .git folder; this git runs outside it.
            # So hooks and the file-system monitor are switched off here (a command-line -c wins over the repo's config).
            proc = subprocess.run([self.exe, *SAFE_CONFIG, *args], cwd=str(self.workspace), env=self._env(), capture_output=True,
                                  timeout=self.timeout, creationflags=flags, stdin=subprocess.DEVNULL)
            code = proc.returncode
            out = proc.stdout.decode("utf-8", "replace")
            err = proc.stderr.decode("utf-8", "replace")
        except subprocess.TimeoutExpired:
            self._note(args, "timeout", -1)
            raise GitError(f"git {_verb(args)} took longer than {int(self.timeout)} seconds and was stopped") from None
        except OSError:
            self._note(args, "failed", -1)
            raise GitError("git could not be started") from None
        self._note(args, "ok" if code in ok else "failed", code)
        if code not in ok:
            tail = (err.strip() or out.strip()).splitlines()[-1:] or [""]
            raise GitError(f"git {_verb(args)} failed (exit {code}): {tail[0][:200]}")
        return code, out

    def _note(self, args, decision: str, code: int) -> None:
        if self.audit is None:
            return
        try:
            self.audit.event("job_git", decision=decision, reason=f"git {_verb(args)} exit {code}")
        except Exception:
            pass

    # ---- reading ------------------------------------------------------------------------------------------
    def has_repo(self) -> bool:
        """True when the project folder has a `.git` of its own."""
        return (self.workspace / ".git").exists()

    def head(self) -> str:
        """The current commit, or '' when there is none yet."""
        code, out = self.run("rev-parse", "--verify", "-q", "HEAD", ok=(0, 1))
        return out.strip() if code == 0 else ""

    def dirty(self) -> bool:
        """Uncommitted or untracked files (apart from the excluded `.trigami/`)."""
        _code, out = self.run("status", "--porcelain")
        return bool(out.strip())

    def diff_stat(self, since: str, until: str = "HEAD") -> str:
        """`git diff --stat` between two commits, clipped; '' when it cannot be told."""
        if not valid_sha(since) or not (until == "HEAD" or valid_sha(until)):
            return ""
        try:
            _code, out = self.run("diff", "--stat", "--no-color", since, until)
        except GitError:
            return ""
        return out.strip()[:2000]

    def changed_files(self, since: str, until: str = "HEAD") -> list[str]:
        """File names changed between two commits (at most 200); [] when it cannot be told."""
        if not valid_sha(since) or not (until == "HEAD" or valid_sha(until)):
            return []
        try:
            _code, out = self.run("diff", "--name-only", since, until)
        except GitError:
            return []
        return [ln.strip() for ln in out.splitlines() if ln.strip()][:200]

    # ---- writing --------------------------------------------------------------------------------------------
    def _exclude_state_folder(self) -> None:
        """Add `.trigami/` and `.scratch/` (the model's throwaway folder, build 80) to .git/info/exclude (git's own
        per-repository ignore list, never committed)."""
        _code, out = self.run("rev-parse", "--git-path", "info/exclude")
        path = Path(out.strip())
        if not path.is_absolute():
            path = self.workspace / path
        try:
            existing = path.read_text(encoding="utf-8") if path.exists() else ""
            lines = {line.strip() for line in existing.splitlines()}
            missing = [name for name in (FOLDER, ".scratch") if not lines & {f"{name}/", name, f"/{name}/"}]
            if not missing:
                return
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8", newline="\n") as fh:
                fh.write(("" if not existing or existing.endswith("\n") else "\n") + "".join(f"{name}/\n" for name in missing))
        except OSError:
            raise GitError("git's exclude list could not be updated, so the job was not started") from None

    def _default_gitignore(self) -> None:
        """A project with no `.gitignore` gets one that keeps Python's byte-code out of every milestone commit.
        A `.gitignore` the person (or their tools) wrote is never touched; only one that carries this program's own
        marker line gets the two lines back if they were removed. Best effort: a failure here never stops a job."""
        path = self.workspace / ".gitignore"
        wanted = ("__pycache__/", "*.pyc")
        try:
            if not path.exists():
                path.write_text(GITIGNORE_MARK + "\n" + "\n".join(wanted) + "\n", encoding="utf-8", newline="\n")
                return
            text = path.read_text(encoding="utf-8")
            if text.splitlines()[:1] != [GITIGNORE_MARK]:
                return
            have = {ln.strip() for ln in text.splitlines()}
            missing = [w for w in wanted if w not in have]
            if missing:
                with open(path, "a", encoding="utf-8", newline="\n") as fh:
                    fh.write(("" if text.endswith("\n") else "\n") + "\n".join(missing) + "\n")
        except (OSError, UnicodeError):
            pass

    def prepare(self) -> tuple[str, bool]:
        """Make the folder ready: its own repository, `.trigami/` excluded, and a clean baseline commit.
        Returns (baseline sha, created) where `created` says a repository was made here.

        Work the user has not committed is never lost to a rollback: if the repository has a dirty tree or untracked
        files, or no commit at all, everything is committed first as `Trigami job baseline`."""
        ProjectState(self.workspace).ensure_folder()  # so .trigami/ (with its own .gitignore) exists before the first add
        created = not self.has_repo()
        if created:
            self.run("init", "-q")
        self._exclude_state_folder()
        self._default_gitignore()
        head = self.head()
        if not head or self.dirty():
            self.run("add", "-A")
            self.run(*IDENTITY, "commit", "-q", "--allow-empty", "-m", BASELINE_MESSAGE)
            head = self.head()
        if not head:
            raise GitError("git could not make a first commit")
        return head, created

    def commit_all(self, message: str) -> tuple[str, bool]:
        """Stage everything and commit it. Returns (head sha, whether a new commit was made): a tree with nothing
        to commit is fine and keeps the old head."""
        self.run("add", "-A")
        code, _out = self.run("diff", "--cached", "--quiet", ok=(0, 1))
        if code == 0:
            return self.head(), False
        self.run(*IDENTITY, "commit", "-q", "-m", message[:200] or "Trigami job milestone")
        return self.head(), True

    def rollback(self, sha: str) -> None:
        """Put the project back to `sha`: tracked files reset, new untracked files and folders removed. Ignored files
        (including `.trigami/`) stay."""
        if not valid_sha(sha):
            raise GitError("the job has no checkpoint to go back to")
        self.run("reset", "-q", "--hard", sha)
        self.run("clean", "-q", "-fd")


def _verb(args) -> str:
    """The git command word of an argument list, skipping `-c key=value` pairs."""
    items = list(args)
    i = 0
    while i < len(items) and items[i] == "-c":
        i += 2
    return items[i] if i < len(items) else ""
