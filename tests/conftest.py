"""Test-wide setup: Wisdom signs approved lessons with a key from the OS secret store. Tests use a fixed key so they never touch
the real store or write a key file."""
import atexit
import hashlib
import os
import shutil
import subprocess
import tempfile as _tempfile
from pathlib import Path

# Build 71 (NEXT_BUILD 114): a test that starts a trigami process (the app, `python -m trigami ...`, a sandboxed shell) must not
# write into the REAL %LOCALAPPDATA% (the Wisdom key folder gathered ~89 origin-*.sealed files that way). Before anything reads the
# variable, remember the real value in TRIGAMI_TEST_REAL_LOCALAPPDATA (set once; xdist workers inherit it) and point LOCALAPPDATA at a
# private temp folder for this process; every child process inherits that. Each process (controller and each worker) has its own.
from tests import _isolate  # noqa: E402  (tests/__init__.py already ran it; this returns the same values)
_iso = _isolate.apply()
REAL_LOCALAPPDATA = _iso["real"]
_TEST_LOCALAPPDATA = _iso["local"]

# Build 73 (NEXT_BUILD 131): a test that starts a console child (cmd, powershell, python, git, node) must not pop a console window on
# the desktop while someone is working. On Windows every Popen that does not set creationflags itself gets CREATE_NO_WINDOW. A test
# that passes its own creationflags (or positional flags) is left alone. Child processes of the test are the only ones affected.
if os.name == "nt" and getattr(subprocess, "CREATE_NO_WINDOW", 0):
    _real_popen_init = subprocess.Popen.__init__

    def _popen_no_window(self, *args, **kwargs):
        if len(args) < 14 and "creationflags" not in kwargs:
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        _real_popen_init(self, *args, **kwargs)

    subprocess.Popen.__init__ = _popen_no_window

from trigami import wisdom  # noqa: E402



import pytest  # noqa: E402


# Build 83: no test can ever reach trigami.dev. The update check reads this address (a source run only); port 9 (discard) refuses.


def pytest_configure(config):
    if getattr(config.option, "dist", None) == "load":  # xdist's default: switch to loadgroup so the textual-app group stays on one worker
        config.option.dist = "loadgroup"
        config.option.loadgroup = True  # the workers read this flag (not `dist`) before they put the group name on each test id
    config.addinivalue_line("markers", "xdist_group(name): run these tests together on one xdist worker (with --dist loadgroup)")
    config.addinivalue_line("markers", "idle_thread: use the real background Wisdom visit scheduler (switched off in tests by default)")


@pytest.fixture(autouse=True)
def _tests_run_as_a_normal_user(monkeypatch):
    """A CI runner (GitHub's windows-latest) runs the suite from an elevated token, and Trigami rightly refuses to install or start
    its normal flow then. The tests are about the flow, not the machine, so the default admin check answers "not elevated". A test
    that passes its own checker, or patches `running_elevated`, still gets exactly what it asks for."""
    from trigami import uacwatch
    real = uacwatch.running_elevated

    def _normal_user(checker=None):
        return real(checker) if checker is not None else False

    monkeypatch.setattr(uacwatch, "running_elevated", _normal_user)
    state = uacwatch.elevation  # build 126: the administrator box reads this one; a real True reads as False too

    def _normal_state():
        return None if state() is None else False

    monkeypatch.setattr(uacwatch, "elevation", _normal_state)


@pytest.fixture(autouse=True)
def _never_the_real_admin_start_key_or_box(monkeypatch):
    """Build 126: even from an elevated token, a test must not read or write HKLM or draw the "start as administrator" box.
    The code takes a failure here as "ask" or "No", so a reach is also recorded and fails the test at its end."""
    from trigami.ui import windows_admin
    reached = []

    def _refuse(what):
        def refuse(*_args):
            reached.append(what)
            raise OSError(f"a test reached the real {what}")
        return refuse

    monkeypatch.setattr(windows_admin, "_winreg", _refuse("registry"))
    monkeypatch.setattr(windows_admin, "_task_dialog", _refuse("task dialog"))
    monkeypatch.setattr(windows_admin, "_local_confirmation", _refuse("message box"))
    yield
    assert not reached, f"a test reached the real {', '.join(reached)}"


@pytest.fixture(autouse=True)
def _no_background_wisdom_visit_after_a_run(request, monkeypatch):
    """Build 66: when a run ends the app starts a background Wisdom visit two seconds later (the self-review, the tidy-up, tags,
    sharpen). In the parallel suite the visit of one test fired during the NEXT test of the same class and took the reply that test
    had queued on the shared stub model server, so an approval never appeared or the run ended with "no scripted response".
    Tests that exercise the visit call `idle_work` directly; mark a test `idle_thread` to get the real scheduler."""
    if request.node.get_closest_marker("idle_thread"):
        return
    monkeypatch.setattr("trigami.wisdom_learn.schedule_idle", lambda app, entry, *, delay=2.0: False)


@pytest.fixture(autouse=True)
def _office_trust_never_reads_the_real_home(monkeypatch):
    """Build 72 (1.14.0): the "Open with Office without asking" list is read from the config home's Wisdom database whenever a policy
    judges an Office file. A test that builds a Policy without its own home would read the REAL ~/.trigami, so the real home reads as
    an empty list here; a test home (a temp folder, or TRIGAMI_HOME set by the test) is read normally."""
    from trigami import officetrust
    real_load = officetrust.load
    real_home = os.path.normcase(os.path.realpath(os.path.join(os.path.expanduser("~"), ".trigami")))

    def load(home):
        if os.path.normcase(os.path.realpath(str(home))) == real_home:
            return []
        return real_load(home)
    monkeypatch.setattr(officetrust, "load", load)
    real_mode = officetrust.get_mode

    def get_mode(home):
        if os.path.normcase(os.path.realpath(str(home))) == real_home:
            return officetrust.DEFAULT_MODE
        return real_mode(home)
    monkeypatch.setattr(officetrust, "get_mode", get_mode)


@pytest.fixture(autouse=True)
def _no_skill_draft_calls_by_default(monkeypatch):
    """Build 66: the skill draft pass is ON by default in the product. In tests it is off unless a test sets the mode itself, so a
    draft call made after some other test's run cannot take a reply that test queued on a shared stub model server."""
    monkeypatch.setattr("trigami.skills_draft.DEFAULT_MODE", "off")


class _FakeHeadStore:
    def __init__(self):
        self.d = {}

    def get(self, account):
        return self.d.get(account)

    def set(self, account, value):
        self.d[account] = value

    def delete(self, account):
        self.d.pop(account, None)


@pytest.fixture(autouse=True)
def _no_office_installed_by_default():
    """Build 72 (C): what Office is installed is read from the registry of the machine running the tests. Every test sees "nothing
    installed" unless it pins its own answer, so results never depend on the computer (the built-in office skill is then not in use)."""
    from trigami import officeinfo
    officeinfo.reset_cache(officeinfo.NOTHING)
    yield
    officeinfo.reset_cache(None)


@pytest.fixture(autouse=True)
def _tripwire_fake_secret_store():
    """Build 66 (D2): the tripwire mirrors its ledger head to the OS secret store. Tests get an in-memory one, never the real store."""
    from trigami import tripwire
    store = _FakeHeadStore()
    tripwire.use_store(store)
    yield store
    tripwire.use_store(None)
    tripwire._cache.clear()
    tripwire._registry_hint.clear()


def _prefer_git_bash():
    """NEXT_BUILD 52: from PowerShell on Windows, `bash` on PATH is WSL's launcher, which cannot run the POSIX remote-script tests.
    Put Git's own bash first on PATH (found through `git --exec-path`); with no Git bash the tests skip as before."""
    if os.name != "nt":
        return
    try:
        git = shutil.which("git")
        if not git:
            return
        out = subprocess.run([git, "--exec-path"], capture_output=True, text=True, timeout=20).stdout.strip()
        root = Path(out).parents[1] if out else Path(git).parents[1]  # <root>/mingw64/libexec/git-core -> <root>
        for cand in (root / "bin" / "bash.exe", root / "usr" / "bin" / "bash.exe"):
            if cand.is_file():
                os.environ["PATH"] = str(cand.parent) + os.pathsep + os.environ.get("PATH", "")
                return
    except Exception:  # noqa: BLE001
        return


_prefer_git_bash()


_TEXTUAL_FILES = {}


def _uses_textual_app(path):
    """True when the test module drives a Textual app (`run_test(`)."""
    key = str(path)
    if key not in _TEXTUAL_FILES:
        try:
            _TEXTUAL_FILES[key] = "run_test(" in Path(key).read_text(encoding="utf-8", errors="replace")
        except OSError:
            _TEXTUAL_FILES[key] = False
    return _TEXTUAL_FILES[key]


def pytest_collection_modifyitems(config, items):
    """NEXT_BUILD 8/39: Textual app tests are timing sensitive and fail one at a time when several apps run beside each other on a
    loaded machine. Put them all in one xdist group so they run one after another on a single worker; the rest of the suite stays
    fully parallel.

    Build 69: xdist 3.8 puts the group name on the test id with `item._nodeid = ...`, but pytest 9.2 keeps the id in `item._id`
    (a NodeId), so that line changed nothing and the Textual tests were spread over every worker (the flaky NoMatches and
    "did not answer" failures). On a worker we add the `@textual-app` suffix to the real id ourselves, in the form the scheduler reads."""
    worker = hasattr(config, "workerinput")
    for item in items:
        if _uses_textual_app(item.path):
            item.add_marker(pytest.mark.xdist_group("textual-app"))
            if worker and "@textual-app" not in item.nodeid:
                tagged = item.nodeid + "@textual-app"
                if hasattr(item, "_id"):
                    from _pytest.nodeid import NodeId
                    item._id = NodeId.parse(tagged)
                else:
                    item._nodeid = tagged


# ---- the real Wisdom key folder must stay untouched (read-only snapshot, controller only) ---------------------------------------

def real_key_folders() -> list[Path]:
    """The real TrigamiWisdomKey folder under both spellings: as the real %LOCALAPPDATA% names it, and inside the packaged Claude
    app's per-file redirection cache (Packages\\Claude_*\\LocalCache\\Local) when that exists. Only folders that exist."""
    out: list[Path] = []
    real = REAL_LOCALAPPDATA
    if real:
        out.append(Path(real) / "TrigamiWisdomKey")
        try:
            for pkg in sorted((Path(real) / "Packages").glob("Claude_*")):
                out.append(pkg / "LocalCache" / "Local" / "TrigamiWisdomKey")
        except OSError:
            pass
    seen, keep = set(), []
    for p in out:
        k = os.path.normcase(str(p))
        if k not in seen and p.is_dir():
            seen.add(k)
            keep.append(p)
    return keep


def snapshot_folder(folder: Path) -> dict:
    """relative name -> (size, mtime_ns, sha256) for every file under `folder`. Read-only."""
    snap: dict = {}
    for f in sorted(folder.rglob("*")):
        name = str(f.relative_to(folder))
        try:
            if f.is_dir():
                snap[name + os.sep] = ("dir",)
                continue
            st = f.stat()
            snap[name] = (st.st_size, st.st_mtime_ns, hashlib.sha256(f.read_bytes()).hexdigest())
        except OSError as e:
            snap[name] = ("unreadable", type(e).__name__)
    return snap


_REAL_KEY_BEFORE: dict = {}


def pytest_sessionstart(session):
    if hasattr(session.config, "workerinput"):
        return  # an xdist worker: the controller owns the check, so it is not raced
    for folder in real_key_folders():
        _REAL_KEY_BEFORE[str(folder)] = snapshot_folder(folder)


def pytest_sessionfinish(session, exitstatus):
    if hasattr(session.config, "workerinput"):
        return
    problems = []
    for key, before in _REAL_KEY_BEFORE.items():
        after = snapshot_folder(Path(key))
        added = sorted(set(after) - set(before))
        removed = sorted(set(before) - set(after))
        changed = sorted(n for n in set(before) & set(after) if before[n] != after[n])
        if added or removed or changed:
            problems.append(f"{key}: added {len(added)} {added[:3]}, removed {len(removed)}, changed {len(changed)}")
    if problems:
        print("\nTEST RUN TOUCHED THE REAL WISDOM KEY FOLDER (tests must never write there):\n  " + "\n  ".join(problems))
        session.exitstatus = 1


# Build 87: tests never use the network. A connect to anything but this machine raises, so a test that builds a real Agent with a
# help ladder or early search cannot reach a search engine by accident (stub web_search instead). Loopback stays open: the UI tests
# and the stub model server run on it. Only this process is guarded; a child process is not.
import socket as _socket  # noqa: E402

_real_connect, _real_connect_ex = _socket.socket.connect, _socket.socket.connect_ex


def _is_local(address) -> bool:
    if not isinstance(address, tuple) or not address:
        return True  # a unix or pipe address is not the network
    host = str(address[0]).strip("[]").lower()
    if host in ("localhost", "0.0.0.0", ""):
        return True
    try:
        return __import__("ipaddress").ip_address(host.split("%")[0]).is_loopback  # all of 127.0.0.0/8 and ::1
    except ValueError:
        return False  # a name: not resolved here, so not known to be this machine


def _guarded_connect(self, address):
    if not _is_local(address):
        raise OSError(f"tests never use the network (tried to connect to {address[0]})")
    return _real_connect(self, address)


def _guarded_connect_ex(self, address):
    if not _is_local(address):
        raise OSError(f"tests never use the network (tried to connect to {address[0]})")
    return _real_connect_ex(self, address)


_socket.socket.connect, _socket.socket.connect_ex = _guarded_connect, _guarded_connect_ex


@pytest.fixture(autouse=True)
def _shell_env_never_reads_the_real_registry(monkeypatch):
    """Build 95: a command's environment also takes the variables Windows defines now (machine and user registry keys). Tests see
    none of them unless a test pins its own, so results never depend on the computer and the real registry is never read."""
    monkeypatch.setattr("trigami.tools._windows_env_from_registry", lambda: ({}, {}))


@pytest.fixture(autouse=True)
def _no_real_onedrive(monkeypatch):
    """1.22.0: no test reads this computer's real OneDrive sync roots (registry or environment); the synced-folder tests pass fakes."""
    from trigami import syncfolders
    monkeypatch.setattr(syncfolders, "read_registry", lambda: [])
    for var in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        monkeypatch.delenv(var, raising=False)
