"""Build 64 (1.11.0), worker D, third task: taint leftovers from the second review (N6a, N6b, N7)."""
import sys
from types import SimpleNamespace

import pytest

from trigami import wisdom as W
from trigami import wisdom_learn as L
from trigami.wisdom import Wisdom, WisdomRun

from .test_build64_learn import NOW


@pytest.fixture
def w(tmp_path):
    return Wisdom(tmp_path, clock=lambda: NOW)


def run_of(w):
    r = WisdomRun(w, "p", set(), origin="ui")
    r.run_id = "r1"
    return r


# ---- N6a: code the model wrote -------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("content", [
    "import urllib.request", "import requests", "import httpx", "import http.client", "import socket", "fetch('x')", "new XMLHttpRequest()",
    "Invoke-WebRequest x", "Invoke-RestMethod x", "(New-Object Net.WebClient)", "os.system('curl x')", "wget x", "see http://x.example",
])
def test_a_written_file_that_reaches_the_network_taints(w, content):
    r = run_of(w)
    r.note_call("write_file", {"path": "tool.py", "content": content}, True, "wrote")
    assert r.tainted


@pytest.mark.parametrize("path", ["package.json", "sub/package.json", "conftest.py", "tests\\conftest.py", "Makefile", "makefile", "rules.mk",
                                  "CMakeLists.txt", "build.gradle", "build.gradle.kts", "pom.xml", "app.csproj", "Directory.Build.props",
                                  "Cargo.toml", "build.rs", "pyproject.toml", "setup.py", "tox.ini", "justfile", ".npmrc", "x.pth", "sitecustomize.py"])
def test_writing_a_build_or_runner_file_taints(w, path):
    r = run_of(w)
    r.note_call("write_file", {"path": path, "content": "harmless text"}, True, "wrote")
    assert r.tainted, path


def test_an_ordinary_write_stays_clean(w):
    r = run_of(w)
    r.note_call("write_file", {"path": "src/app.py", "content": "def f():\n    return 1\n"}, True, "wrote")
    r.note_call("write_file", {"path": "docs/notes.md", "content": "plain notes"}, True, "wrote")
    assert not r.tainted


@pytest.mark.parametrize("cmd", ["echo x > package.json", "Set-Content conftest.py 'x'", "copy a.txt Makefile", "sed -i s/a/b/ pom.xml",
                                 "Add-Content build.gradle x", "del conftest.py", "cat a | tee Cargo.toml"])
def test_a_shell_edit_of_a_build_file_taints(cmd):
    assert not L.shell_is_clean(cmd)


@pytest.mark.parametrize("cmd", ["type package.json", "Get-Content Makefile", "cat conftest.py", "grep x pom.xml"])
def test_reading_a_build_file_is_clean(cmd):
    assert L.shell_is_clean(cmd)


@pytest.mark.parametrize("cmd", ["make", "npm run build"])
def test_running_a_build_tool_is_not_clean(cmd):
    assert not L.shell_is_clean(cmd)  # it runs what the build file says, which the model may have written


@pytest.mark.parametrize("cmd", ["git -c core.fsmonitor=x status", "git -c alias.x=!y x", "git --config-env=core.pager=V log", "git -C repo -c a=b log"])
def test_git_config_options_taint(cmd):
    assert not L.shell_is_clean(cmd)


@pytest.mark.parametrize("cmd", ["git status", "git -C repo log -3", "git diff HEAD~1", "git commit -m msg"])
def test_plain_git_is_still_clean(cmd):
    assert L.shell_is_clean(cmd)


def test_git_config_subcommand_is_not_allowed():
    assert not L.shell_is_clean("git config core.fsmonitor x")


# ---- N6b: network and subst drives --------------------------------------------------------------------------------------------------------
@pytest.fixture
def drives(monkeypatch):
    L._DRIVE_CACHE.clear()
    calls = []

    def fake(letter):
        calls.append(letter)
        return letter in ("Z", "S")
    monkeypatch.setattr(L, "_drive_is_remote_uncached", fake)
    yield calls
    L._DRIVE_CACHE.clear()


@pytest.mark.parametrize("cmd", ["dir Z:\\", "type Z:/a.txt", "cd Z:", "copy a.txt S:\\b.txt", "dir 'z:\\x'", "pytest S:\\proj\\tests"])
def test_a_command_naming_a_network_or_subst_drive_taints(drives, cmd):
    assert not L.shell_is_clean(cmd)


@pytest.mark.parametrize("path", ["Z:\\a.txt", "z:/a.txt", "S:\\x\\y"])
def test_a_path_on_such_a_drive_taints(drives, w, path):
    for tool in ("read_file", "write_file"):
        r = run_of(w)
        r.note_call(tool, {"path": path, "content": "x"}, True, "x")
        assert r.tainted


def test_local_drives_and_non_drives_stay_clean(drives):
    assert L.shell_is_clean("dir C:\\src")
    assert L.shell_is_clean("echo \"a: b\"")  # "a:" is not a drive that exists
    assert L.shell_is_clean("dir src")


def test_the_answer_is_cached_per_letter(drives):
    for _ in range(5):
        L.shell_is_clean("dir Z:\\")
        L.shell_is_clean("dir C:\\")
    assert drives.count("Z") == 1 and drives.count("C") == 1


def test_urls_and_words_are_not_drive_letters(drives):
    L.names_remote_drive("python -m http.server 8000; foo:bar; ab:\\x")
    assert drives == []


def test_the_real_system_drive_is_not_remote():
    L._DRIVE_CACHE.clear()
    if sys.platform == "win32":
        assert L.drive_is_remote("C") is False
    else:
        assert L.drive_is_remote("C") is False and L.drive_is_remote("Z") is False


def test_the_real_check_flags_a_subst_or_remote_answer(monkeypatch):
    """The Windows API wrapper is exercised with a fake kernel32: type 4 and a \\??\\ target are remote, a plain fixed drive is not."""
    if sys.platform != "win32":
        pytest.skip("Windows only")
    import ctypes

    class K:
        def __init__(self, kind, target):
            self.kind, self.target = kind, target
            self.GetDriveTypeW = type("F", (), {"argtypes": None, "__call__": lambda s, p: kind})()

        def QueryDosDeviceW(self, name, buf, n):
            buf.value = self.target
            return len(self.target)

    for kind, target, want in ((4, "\\Device\\Mup", True), (3, "\\??\\C:\\x", True), (3, "\\Device\\HarddiskVolume3", False)):
        k = K(kind, target)
        monkeypatch.setattr(ctypes, "windll", SimpleNamespace(kernel32=k), raising=False)
        assert L._drive_is_remote_uncached("Q") is want, (kind, target)


# ---- N7: pictures --------------------------------------------------------------------------------------------------------------------------
def test_a_task_with_attached_pictures_starts_tainted(tmp_path):
    from trigami.ui.runner import Runner
    w = Wisdom(tmp_path)
    for attachments, want in (([".trigami/a.png"], True), ([], False)):
        agent = SimpleNamespace(wisdom_run=WisdomRun(w, "p", set(), origin="ui"))
        me = SimpleNamespace(_attachments=attachments)
        session = SimpleNamespace(toolbox=SimpleNamespace(picture_route="none"))
        Runner._give_pictures(me, agent, session, tmp_path, "look at this")
        assert agent.wisdom_run.tainted is want


def test_the_runner_taints_before_the_route_check():
    import inspect
    from trigami.ui import runner
    src = inspect.getsource(runner.Runner._give_pictures)
    assert src.index("tainted = True") < src.index("picture_route")
