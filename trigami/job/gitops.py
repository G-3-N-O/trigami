"""Git, for the job loop: the checkpoints a milestone is judged against and rolled back to.

Only the loop uses this; the model's own tools never do. Every call runs `git` with a timeout and no console window,
with the `GIT_*` variables of the environment removed (a stray `GIT_DIR` must not point it at another repository) and the
project's own repository named, and leaves one short `job_git` row in the audit log. Commits carry the identity `Trigami <trigami@localhost>` so
nothing depends on the user's git settings.

The repository is always the project folder's own: if the folder has no `.git` of its own (even when it sits inside
another repository) one is created there, so `reset --hard` and `clean -fd` can never reach files outside the project.
Every call but `init` also names that repository: a command in the sandbox that removed `.git/HEAD` must not make git look
upward and find a parent repository (build 127).
Git reads a junction as an ordinary folder, so a link that leads outside the project is excluded before every commit and
rollback, and a job is refused when git already tracks something behind one (`guard_links`).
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
MAX_LINK_PATHS = 1000  # more paths that lead outside than this and the job does not run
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
    if git.is_file() or os.path.islink(git) or os.path.isjunction(git):
        return "the project's .git is a link or a pointer file, not a folder"
    if os.path.lexists(git / "commondir"):  # makes git take its settings, and its files' history, from another folder
        return "the project's .git folder has a commondir file that points git somewhere else"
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


def leads_outside(root, path) -> bool:
    """True when `path`, followed through every link and junction, is not inside `root`."""
    base = os.path.normcase(os.path.realpath(root))
    real = os.path.normcase(os.path.realpath(path))
    return real != base and not real.startswith(base.rstrip(os.sep) + os.sep)


def _listed(path: Path) -> bool:
    """True while `path` is still in its folder. "Not found" is also what listing a folder whose path is too long says."""
    try:
        with os.scandir(path.parent) as entries:
            return any(e.name == path.name for e in entries)
    except FileNotFoundError:
        return False
    except OSError:
        return True


def _unreadable(path: str) -> bool:
    """A link that cannot be read (a path too long for this program) may lead anywhere."""
    try:
        os.readlink(path)
    except OSError:
        return True
    return False


def outside_links(root, unlisted: list | None = None) -> list[str]:
    """The paths at which git would find a link or junction that leads out of `root`, as git writes paths. Every folder is walked
    (an empty `.git` folder does not make git skip one, and a rollback writes tracked files inside a nested repository too), only
    `.git` itself is not. Git reads a junction as a folder, so an outside link that a junction inside the project leads to is listed
    at that path as well. `unlisted` gets the folders that could not be read (and the other paths to them): nobody can say what
    is in those."""
    home = os.path.realpath(root)

    def key(rel: str) -> str:
        return "" if rel in ("", ".") else os.path.normcase(rel).replace("\\", "/")

    out, closed, through, todo = [], [], {}, [""]  # through: a folder -> the junctions inside the project that lead to it
    while todo:
        rel = todo.pop()
        try:
            with os.scandir(Path(root) / rel) as entries:
                found = list(entries)
        except OSError as exc:  # held by another program, listing is denied, or the path is too long
            if isinstance(exc, FileNotFoundError) and rel and not _listed(Path(root) / rel):
                continue  # it was removed meanwhile
            closed.append(rel)
            continue
        for e in found:
            if e.name.lower() == ".git":
                continue
            name = f"{rel}/{e.name}" if rel else e.name
            junction = e.is_junction()
            if junction or e.is_symlink():
                if _unreadable(e.path) or leads_outside(root, e.path):
                    out.append(name)
                elif junction:
                    through.setdefault(key(os.path.relpath(os.path.realpath(e.path), home)), []).append(name)
            elif e.is_dir(follow_symlinks=False):
                todo.append(name)

    def reached(paths: list[str]) -> list[str]:
        """`paths`, and every other path to them that a junction inside the project gives."""
        seen = set(paths)
        more = [(path, frozenset()) for path in paths]
        while more:
            path, used = more.pop()
            parts = path.split("/")
            for i in range(len(parts) + 1):  # the path and each folder above it that a junction leads to
                folder = key("/".join(parts[:i]))
                for j in through.get(folder, ()):
                    if j in used:
                        continue
                    # a junction to a folder above itself goes round for ever: it is left out whole
                    alias = j if not folder or key(j).startswith(folder + "/") else "/".join([j, *parts[i:]])
                    if alias not in seen:
                        if len(seen) >= MAX_LINK_PATHS:
                            raise GitError("the project has too many links that lead outside it to check. Remove some, then try again.")
                        seen.add(alias)
                        more.append((alias, used | {j}))
        return sorted(seen)

    if unlisted is not None:
        unlisted[:] = reached(closed)
    return reached(out)


NOT_OWN_REPO = ("git no longer reads the project's own .git folder as a repository (a file in it, such as HEAD, may be missing "
                "or damaged), so Trigami will not run git there. Restore that folder, then try again.")


class Git:
    def __init__(self, workspace: str | os.PathLike, audit=None, exe: str | None = None, timeout: float = TIMEOUT_S) -> None:
        self.workspace = Path(workspace)
        self.audit = audit
        self.exe = exe or find_git()
        self.timeout = timeout
        if not self.exe:
            raise GitError(NO_GIT)
        self.say = None  # the loop's way to tell the person, once, about a link that is left out
        self._found = False  # git's own search has landed on this repository once (_check_found)

    # ---- the one place git runs ----------------------------------------------------------------------
    def _env(self, named: bool = True) -> dict:
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env["GIT_TERMINAL_PROMPT"] = "0"
        if named:  # this repository or none: git does not go looking for another
            env["GIT_DIR"] = os.path.abspath(self.workspace / ".git")
            env["GIT_WORK_TREE"] = os.path.abspath(self.workspace)
        return env

    def _check_repo_config(self) -> None:
        """Refuse to run git when the project's own git settings name a program git would start during a checkpoint
        (filter drivers, diff text converters or external diff, included config files). Trigami's repositories never set
        these; project code that ran in the sandbox could have."""
        why = risky_git_config(self.workspace)
        if why:
            raise GitError(f"{why} (a filter, diff converter, driver, included file or another work folder), so Trigami "
                           "will not run git there. Check that file, then try again.")

    def _check_found(self) -> None:
        """Once: git's own search from the project folder has to land on the project's repository. Naming it (`_env`) skips
        git's refusal of a folder that belongs to someone else; this keeps that refusal."""
        _code, out = self._call(("rev-parse", "--show-toplevel"), (0,), named=False)
        try:
            own = os.path.samefile(out.strip(), self.workspace)
        except OSError:
            own = False
        if not own:
            raise GitError(NOT_OWN_REPO)
        self._found = True

    def run(self, *args: str, ok: tuple[int, ...] = (0,)) -> tuple[int, str]:
        """(exit code, stdout). Raises GitError for a code not in `ok`, a timeout or a missing program."""
        self._check_repo_config()
        named = args[:1] != ("init",)  # `init` makes the repository in the project folder itself
        if named and not self._found:
            self._check_found()
        return self._call(args, ok, named)

    def _call(self, args, ok, named: bool) -> tuple[int, str]:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        code, out, err = -1, "", ""
        try:
            # Project code runs inside the sandbox but can write the project's .git folder; this git runs outside it.
            # So hooks and the file-system monitor are switched off here (a command-line -c wins over the repo's config).
            proc = subprocess.run([self.exe, *SAFE_CONFIG, *args], cwd=str(self.workspace), env=self._env(named), capture_output=True,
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
            if "not a git repository" in err:
                raise GitError(NOT_OWN_REPO)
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

    def differing(self, sha: str) -> list[str]:
        """Files that are not as in `sha`: changed since (committed or not), and new ones git does not ignore."""
        if not valid_sha(sha):
            raise GitError("the job has no checkpoint to compare with")
        _code, changed = self.run("diff", "--name-only", "--no-renames", "-z", sha)
        _code, new = self.run("ls-files", "--others", "--exclude-standard", "-z")
        return sorted({name for name in (changed + new).split("\0") if name} | set(self._hidden_edits(sha)))

    def _hidden_edits(self, sha: str) -> list[str]:
        """Changed files git was told to leave alone (skip-worktree, assume-unchanged), which no diff shows."""
        _code, out = self.run("ls-files", "-v", "-z")
        found = []
        for row in out.split("\0"):
            rel = row[2:]
            if (row[:1] == "S" or row[:1].islower()) and (self.workspace / rel).is_file():
                _code, was = self.run("rev-parse", "-q", "--verify", f"{sha}:{rel}", ok=(0, 1))
                if was.strip() and was.strip() != self.run("hash-object", "--", rel)[1].strip():
                    found.append(rel)
        return found

    def not_put_back(self, sha: str, names: list[str]) -> list[str]:
        """What is still not as in `sha` after a rollback: one of `names` (a repository inside the project), or a changed file
        git was told to leave alone."""
        return sorted((set(self.differing(sha)) & set(names)) | set(self._hidden_edits(sha)))

    def tracked(self, sha: str, paths) -> list[str]:
        """Those of `paths` (absolute, case as `os.path.normcase` gives it) that `sha` has a file for. Names only: no filter runs."""
        if not valid_sha(sha) or not paths:
            return []
        _code, out = self.run("ls-tree", "-r", "-z", "--name-only", "--full-tree", sha)
        root = os.path.join(os.path.normcase(str(self.workspace.resolve())), "")
        have = {root + os.path.normcase(name) for name in out.split("\0") if name}
        return [p for p in paths if p in have]

    # ---- writing --------------------------------------------------------------------------------------------
    def _tracked(self, sha: str = "") -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
        """(mode, path) of what git tracks now, and of what `sha` holds (nothing without one)."""
        def rows(out: str) -> list[tuple[str, str]]:
            return [(head.split(" ", 1)[0], path) for head, _, path in (row.partition("\t") for row in out.split("\0") if row)]

        now = rows(self.run("ls-files", "-s", "-z")[1])
        return now, rows(self.run("ls-tree", "-r", "-z", "--full-tree", sha)[1]) if sha else []

    def guard_links(self, sha: str = "") -> None:
        """Before a commit, or a rollback to `sha`: git must not reach through a link that leads outside the project.
        Untracked ones are excluded; raises GitError when git tracks something behind one."""
        closed: list[str] = []
        links = outside_links(self.workspace, closed)
        if not links and not closed:
            return
        now, then = self._tracked(sha)
        tracked = now + then
        fold = str.lower if sys.platform == "win32" else str
        for rel in closed:
            under = fold(rel) + "/" if rel else ""
            if any(fold(p).startswith(under) for _mode, p in tracked):
                name = f"'{rel}'" if rel else "the project folder"
                raise GitError(f"{name} cannot be listed (another program holds it, or reading it is not allowed) and git tracks files "
                               "in it, so a checkpoint or rollback could reach outside the project through it. Close that program or "
                               "allow reading it, then try again.")
        here, there = ({fold(p) + "/" for mode, p in rows if mode == "160000"} for rows in (now, then))
        steady = tuple(here & there if sha else here)  # repositories inside it that git does not look into, before or after
        turning = tuple((here | there) - set(steady))
        for rel in links:
            mine = fold(rel)
            # a link git tracks as a link is put back as a link; anything else under that name is what lies behind it
            if any(fold(p).startswith(mine + "/") or (fold(p) == mine and mode != "120000") for mode, p in tracked):
                raise GitError(f"'{rel}' is a link that leads outside the project, and git tracks files behind it, so a checkpoint or "
                               "rollback would reach those outside files. Remove the link (not what it points to), then try again.")
            if any(fold(p) == mine for _mode, p in tracked):
                continue
            if mine.startswith(steady):
                continue
            if mine.startswith(turning):
                raise GitError(f"'{rel}' is a link that leads outside the project, inside a repository that this rollback would turn "
                               "into an ordinary folder or back. Remove the link (not what it points to), then try again.")
            if self.run("check-ignore", "-q", "--", rel, ok=(0, 1))[0] == 0:
                continue  # git does not look into it anyway
            self._exclude(["/" + re.sub(r"([\\*?\[ ])", r"\\\1", rel)])
            if self.run("check-ignore", "-q", "--", rel, ok=(0, 1))[0] != 0:
                raise GitError(f"'{rel}' is a link that leads outside the project, and a .gitignore rule makes git look into it. "
                               "Remove the link (not what it points to) or that rule, then try again.")
            if self.say is not None:
                self.say(f"'{rel}' is a link that leads outside this project. Trigami leaves it out of checkpoints and rollbacks.")

    def _exclude(self, wanted: list[str], also: dict | None = None) -> None:
        """Add lines to .git/info/exclude (git's own per-repository ignore list, never committed) unless they, or one of the
        spellings `also` gives for them, are there."""
        _code, out = self.run("rev-parse", "--git-path", "info/exclude")
        path = Path(out.strip())
        if not path.is_absolute():
            path = self.workspace / path
        try:
            existing = path.read_text(encoding="utf-8") if path.exists() else ""
            lines = {line.strip() for line in existing.splitlines()}
            missing = [w for w in wanted if not lines & {w, *(also or {}).get(w, ())}]
            if not missing:
                return
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8", newline="\n") as fh:
                fh.write(("" if not existing or existing.endswith("\n") else "\n") + "".join(f"{w}\n" for w in missing))
        except (OSError, UnicodeError):
            raise GitError("git's exclude list could not be updated, so the job was not started") from None

    def _exclude_state_folder(self) -> None:
        """Keep `.trigami/` and `.scratch/` (the model's throwaway folder, build 80) out of git."""
        names = (FOLDER, ".scratch")
        self._exclude([f"{n}/" for n in names], {f"{n}/": (n, f"/{n}/") for n in names})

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
        self.guard_links()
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
        self.guard_links()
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
        self.guard_links(sha)
        self.run("reset", "-q", "--hard", sha)
        self.run("clean", "-q", "-fd")


def _verb(args) -> str:
    """The git command word of an argument list, skipping `-c key=value` pairs."""
    items = list(args)
    i = 0
    while i < len(items) and items[i] == "-c":
        i += 2
    return items[i] if i < len(items) else ""
