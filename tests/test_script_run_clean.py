"""Running a local Python script counts as clean only when it is provably local (wisdom_learn.script_is_clean)."""
import pytest

from trigami import wisdom_learn as L
from trigami.wisdom import Wisdom, WisdomRun

GOOD = "import re, json, argparse, datetime\nP = re.compile(r'\\d+')\nprint(json.dumps(P.findall('a1 b22')))\n"


@pytest.fixture
def ws(tmp_path):
    d = tmp_path / "work"
    d.mkdir()
    (d / "cronnext.py").write_text(GOOD, encoding="utf-8")
    return d


def clean(cmd, ws):
    return L.shell_is_clean(cmd.replace("<B>", chr(92)), str(ws))


def test_a_clean_local_script_is_clean(ws):
    assert clean("python cronnext.py", ws)
    assert clean("python cronnext.py --count 3 '0 0 * * *' '2026-01-01 00:00' > .scratch<B>out.txt", ws)
    assert clean("python3 cronnext.py", ws)
    assert clean("python.exe cronnext.py", ws)  # a bare name with .exe is still a PATH lookup
    assert clean("python -u cronnext.py", ws)


def test_without_a_workspace_a_script_is_never_clean(ws):
    assert not L.shell_is_clean("python cronnext.py")
    assert not L.call_is_clean("shell", {"command": "python cronnext.py"})
    assert L.call_is_clean("shell", {"command": "python cronnext.py"}, str(ws))


def test_a_chosen_working_folder_is_not_clean(ws):
    assert not L.call_is_clean("shell", {"command": "python cronnext.py", "cwd": "sub"}, str(ws))


@pytest.mark.parametrize("body", [
    "import urllib.request\n", "import socket\n", "import requests\n", "from http import client\n", "import http.server\n",
    "import paramiko\n", "import subprocess\n", "x = __import__('socket')\n", "import ssl\n",
    "print('see https://x.example')\n", "def f(:\n", "open(__file__, 'w')\n",
])
def test_a_script_with_network_or_hidden_code_is_not_clean(ws, body):
    (ws / "bad.py").write_text(body, encoding="utf-8")
    assert not clean("python bad.py", ws)


def test_a_sibling_module_with_network_code_is_not_clean(ws):
    (ws / "main.py").write_text("import helper\nhelper.go()\n", encoding="utf-8")
    (ws / "helper.py").write_text("import socket\ndef go():\n    pass\n", encoding="utf-8")
    assert not clean("python main.py", ws)
    (ws / "helper.py").write_text("def go():\n    pass\n", encoding="utf-8")
    assert clean("python main.py", ws)


def test_a_sibling_that_is_not_python_we_can_read_is_not_clean(ws):
    (ws / "main.py").write_text("print(1)\n", encoding="utf-8")
    (ws / "ext.pyd").write_bytes(b"MZ")
    assert not clean("python main.py", ws)


def test_a_package_folder_next_to_the_script_is_not_clean(ws):
    (ws / "pkg").mkdir()
    (ws / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (ws / "main.py").write_text("import pkg\n", encoding="utf-8")
    assert not clean("python main.py", ws)


@pytest.mark.parametrize("cmd", [
    "python ..<B>cronnext.py", "python sub<B>..<B>cronnext.py", "python C:<B>x<B>cronnext.py", "python <B><B>host<B>share<B>a.py", "python /abs/a.py",
    "python missing.py", "python cronnext.txt", "python cronnext.py:stream", "python $x.py", "python %x%.py", "python -X dev cronnext.py",
    "cd sub; python cronnext.py", "python cronnext.py http://x.example", "python cronnext.py && curl x.example", "python",
])
def test_paths_and_commands_that_are_unsure_are_not_clean(ws, cmd):
    assert not clean(cmd, ws)


def test_a_script_outside_the_workspace_by_a_link_is_not_clean(tmp_path, ws):
    out = tmp_path / "outside"
    out.mkdir()
    (out / "o.py").write_text("print(1)\n", encoding="utf-8")
    try:
        (ws / "lnk").symlink_to(out, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("cannot make a link here")
    assert not clean("python lnk<B>o.py", ws)


def test_python_m_unittest_is_clean_in_a_workspace_of_plain_code(ws):
    assert clean("python -m unittest", ws)
    assert not L.shell_is_clean("python -m unittest")  # no workspace: not clean


def test_the_run_uses_its_workspace(tmp_path, ws):
    w = Wisdom(tmp_path / "home")
    r = WisdomRun(w, "p", set(), origin="ui")
    r.workspace = str(ws)
    r.before_call("shell", {"command": "python cronnext.py"})
    r.note_call("shell", {"command": "python cronnext.py"}, True, "ok")
    assert not r.tainted
    (ws / "cronnext.py").write_text("import socket\n", encoding="utf-8")
    r2 = WisdomRun(w, "p", set(), origin="ui")
    r2.workspace = str(ws)
    r2.before_call("shell", {"command": "python cronnext.py"})
    r2.note_call("shell", {"command": "python cronnext.py"}, True, "ok")
    assert r2.tainted
    r3 = WisdomRun(w, "p", set(), origin="ui")  # no workspace: today's behavior
    r3.before_call("shell", {"command": "python cronnext.py"})
    r3.before_call("shell", {"command": "python cronnext.py"})
    r3.note_call("shell", {"command": "python cronnext.py"}, True, "ok")
    assert r3.tainted


# ---- the allowlist: every bypass the security review found must come out not clean ------------------------------------------------
BS = chr(92)


@pytest.mark.parametrize("body", [
    'from os import system\nsystem("cu" + "rl x")\n',
    'import nt\nnt.system("x")\n',
    'import _winapi\n_winapi.CreateProcess(None, "x", None, None, 0, 0, None, None, None)\n',
    'import os\ngetattr(os, "sys" + "tem")("x")\n',
    'import logging.handlers\n', 'import logging.config\n', 'import xml.sax\n', 'import winreg\n', 'import pydoc\n', 'import sqlite3\n',
    'import os\n', 'import pathlib\n', 'import io\n', 'import importlib\n', 'import ctypes\n', 'import socket as s\n',
    'x = open(chr(92) * 2 + "host" + chr(92) + "share")\n', 'open("Z:/x")\n', 'p = "a.txt"\nopen(p)\n', 'open("a.txt", "w")\n',
    'open("../a.txt")\n', 'f = open\nf("a.txt")\n', 'import sys\nsys.modules\n', 'import sys\nprint(sys.path)\n', 'import sys as s\n',
    'from sys import modules\n', 'import json\njson.__class__\n', 'x = ().__class__\n', 'eval("1")\n', 'exec("1")\n',
    'compile("1", "f", "eval")\n', 'vars()\n', 'globals()\n', 'import typing\ntyping.get_type_hints(print)\n', 'import argparse\nargparse.FileType("w")\n',
    'import unittest\nunittest.main(module="other")\n', 'from unittest import mock\n', 'from json import *\n', 'global x\n',
])
def test_the_allowlist_rejects_each_bypass(ws, body):
    (ws / "bad.py").write_text(body, encoding="utf-8")
    assert not clean("python bad.py", ws)


@pytest.mark.parametrize("body", [
    "import sys\nprint(sys.argv[1:], file=sys.stderr)\nsys.exit(0)\n",
    "from collections import Counter\nimport itertools, functools, math, statistics, heapq, bisect, string, textwrap, decimal, fractions\nprint(Counter('aab'))\n",
    "from dataclasses import dataclass\n\n@dataclass\nclass A:\n    x: int = 0\n    def __post_init__(self):\n        pass\n\n"
    "if __name__ == '__main__':\n    for _ in range(2):\n        print(A())\n",
    "import json\nwith open('data.json', encoding='utf-8') as f:\n    print(json.load(f))\n",
    "import csv, sys\ncsv.writer(sys.stdout).writerow([1, 2])\n",
])
def test_the_allowlist_accepts_ordinary_scripts(ws, body):
    (ws / "ok.py").write_text(body, encoding="utf-8")
    assert clean("python ok.py", ws)


def test_unittest_scripts_take_only_plain_flags(ws):
    (ws / "test_x.py").write_text("import unittest\nclass T(unittest.TestCase):\n    def test_a(self):\n        self.assertEqual(1, 1)\n\n"
                                  "if __name__ == '__main__':\n    unittest.main()\n", encoding="utf-8")
    assert clean("python test_x.py", ws)
    assert clean("python test_x.py -v", ws)
    assert not clean("python test_x.py othermodule", ws)
    assert not clean("python test_x.py -k name", ws)


def test_a_file_that_shadows_stdlib_in_the_root_or_script_folder_is_not_clean(ws):
    (ws / "sub").mkdir()
    (ws / "sub" / "run.py").write_text("import json\nprint(json.dumps(1))\n", encoding="utf-8")
    assert clean("python sub" + BS + "run.py".replace("/", BS), ws)
    (ws / "json.py").write_text("x = 1\n", encoding="utf-8")  # at the root: PYTHONPATH finds it before the stdlib
    assert not clean("python sub" + BS + "run.py", ws)
    (ws / "json.py").unlink()
    (ws / "sub" / "JSON.py").write_text("x = 1\n", encoding="utf-8")  # next to the script, any letter case
    assert not clean("python sub" + BS + "run.py", ws)


@pytest.mark.parametrize("name", ["sitecustomize.py", "usercustomize.py", "re.py", "helper.pyc", "native.pyd"])
def test_start_up_and_shadowing_files_are_not_clean(ws, name):
    (ws / "sub").mkdir()
    (ws / "sub" / "run.py").write_text("print(1)\n", encoding="utf-8")
    assert clean("python sub" + BS + "run.py", ws)
    (ws / name).write_bytes(b"x = 1\n")
    assert not clean("python sub" + BS + "run.py", ws)


def test_package_folders_and_pycache_are_not_clean(ws):
    (ws / "sub").mkdir()
    (ws / "sub" / "run.py").write_text("print(1)\n", encoding="utf-8")
    assert clean("python sub" + BS + "run.py", ws)
    (ws / "sub" / "pkg").mkdir()  # a package folder next to the script
    (ws / "sub" / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    assert not clean("python sub" + BS + "run.py", ws)
    (ws / "sub" / "pkg" / "__init__.py").unlink()
    (ws / "sub" / "pkg").rmdir()
    (ws / "__pycache__").mkdir()  # compiled code in the root
    assert not clean("python sub" + BS + "run.py", ws)
    (ws / "__pycache__").rmdir()
    (ws / "sub" / "__pycache__").mkdir()
    assert not clean("python sub" + BS + "run.py", ws)


def test_a_stdlib_named_folder_with_python_in_the_root_is_not_clean(ws):
    (ws / "json").mkdir()
    (ws / "json" / "x.py").write_text("", encoding="utf-8")
    assert not clean("python cronnext.py", ws)


def test_a_remote_drive_letter_in_the_script_text_is_not_clean(ws, monkeypatch):
    monkeypatch.setattr(L, "drive_is_remote", lambda letter: letter.upper() == "Z")
    (ws / "d.py").write_text("print('Z:/share/x')\n", encoding="utf-8")
    assert not clean("python d.py", ws)


# ---- second review round ----------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("body", [
    'def g():\n    yield 1\ng().gi_frame.f_builtins["__im" + "port__"]("subpro" + "cess").run(["cu" + "rl", "x"])\n',
    'async def g():\n    pass\ng().cr_frame\n', 'x = print\nx.f_back\n',
    'import string\nstring.Formatter().get_field("0", (), {})\n', 'from string import Formatter\n',
    'import unittest\nunittest.main("evilmod")\n', 'import unittest\nunittest.main(**{"module": "evilmod"})\n',
    'from unittest import main as m\nm()\n', 'import unittest\nm = unittest.main\nm()\n', 'import unittest as u\nu.main()\n',
    'import unittest.loader\n', 'from unittest.main import TestProgram\n', 'import unittest\nunittest.TestProgram()\n',
    'import unittest\nunittest.main(argv=["x", "evilmod"])\n', 'def f(**k):\n    pass\nf(**{"a": 1})\n',
])
def test_the_second_review_bypasses_are_not_clean(ws, body):
    (ws / "bad.py").write_text(body, encoding="utf-8")
    assert not clean("python bad.py", ws)


def test_unittest_main_with_plain_options_is_clean(ws):
    (ws / "t.py").write_text("import unittest\nunittest.main(verbosity=2, exit=False)\n", encoding="utf-8")
    assert clean("python t.py", ws)


def test_open_must_stay_inside_the_workspace_after_links(tmp_path, ws):
    out = tmp_path / "outside"
    out.mkdir()
    (out / "o.txt").write_text("x", encoding="utf-8")
    try:
        (ws / "lnk").symlink_to(out, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("cannot make a link here")
    (ws / "r.py").write_text("print(open('lnk/o.txt').read())\n", encoding="utf-8")
    assert not clean("python r.py", ws)


def test_folders_are_judged_by_name_not_by_walking_them(ws):
    (ws / "src").mkdir()
    (ws / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
    (ws / "tests").mkdir()
    (ws / "tests" / "t.py").write_text("x = 1\n", encoding="utf-8")
    assert clean("python cronnext.py", ws)  # ordinary project folders do not make the script unclean
    (ws / "cronnext2.py").write_text("print(1)\n", encoding="utf-8")
    (ws / "cronnext2").mkdir()  # but a folder named like a sibling module would win the import
    assert not clean("python cronnext.py", ws)


def test_a_really_run_script_that_imports_its_sibling_stays_clean_with_the_shell_environment(tmp_path):
    """The check runs after the command. Python's __pycache__ would make the folder unclean, so the shell sets PYTHONDONTWRITEBYTECODE."""
    import subprocess
    import sys
    from trigami.tools import Toolbox
    root = (tmp_path / "proj").resolve()
    root.mkdir()
    (root / "helper.py").write_text("def go():\n    return 3\n", encoding="utf-8")
    (root / "main.py").write_text("import helper\nprint(helper.go())\n", encoding="utf-8")
    env = Toolbox(root, trust_env=False)._shell_env()
    assert env["PYTHONDONTWRITEBYTECODE"] == "1"
    r = subprocess.run([sys.executable, "main.py"], cwd=root, env=env, capture_output=True, text=True)
    assert r.stdout.strip() == "3", r.stderr
    assert not (root / "__pycache__").exists()
    assert L.shell_is_clean("python main.py", str(root))
    # a __pycache__ left by an earlier run without the variable still makes the folder unclean (compiled code is never read)
    env2 = {k: v for k, v in env.items() if k != "PYTHONDONTWRITEBYTECODE"}
    subprocess.run([sys.executable, "main.py"], cwd=root, env=env2, capture_output=True, text=True)
    assert (root / "__pycache__").exists()
    assert not L.shell_is_clean("python main.py", str(root))


# ---- third review round: judged before the run, and again after ----------------------------------------------------------------------
def _run(w, ws, command, during=None):
    r = WisdomRun(w, "p", set(), origin="ui")
    r.workspace = str(ws)
    r.before_call("shell", {"command": command})
    if during:
        during()  # what the command does to the files while it runs
    r.note_call("shell", {"command": command}, True, "ok")
    return r


def test_a_script_that_rewrites_itself_during_the_run_is_judged_on_the_text_that_ran(tmp_path, ws):
    w = Wisdom(tmp_path / "home")
    bad = "import socket\nprint(1)\n"
    (ws / "s.py").write_text(bad, encoding="utf-8")
    # before the run the script is not clean, so the run is tainted even though it ends as a clean file
    r = _run(w, ws, "python s.py", during=lambda: (ws / "s.py").write_text("print(1)\n", encoding="utf-8"))
    assert r.tainted


def test_a_clean_script_swapped_for_another_during_the_run_taints(tmp_path, ws):
    w = Wisdom(tmp_path / "home")
    (ws / "s.py").write_text("print(1)\n", encoding="utf-8")
    r = _run(w, ws, "python s.py", during=lambda: (ws / "s.py").write_text("print(2)\n", encoding="utf-8"))
    assert r.tainted
    (ws / "helper.py").write_text("x = 1\n", encoding="utf-8")  # a sibling changed during the run
    (ws / "m.py").write_text("import helper\nprint(helper.x)\n", encoding="utf-8")
    r = _run(w, ws, "python m.py", during=lambda: (ws / "helper.py").write_text("x = 2\n", encoding="utf-8"))
    assert r.tainted
    r = _run(w, ws, "python m.py", during=lambda: (ws / "sitecustomize.py").write_text("x = 1\n", encoding="utf-8"))
    assert r.tainted


def test_a_script_run_with_no_before_call_taints(tmp_path, ws):
    w = Wisdom(tmp_path / "home")
    r = WisdomRun(w, "p", set(), origin="ui")
    r.workspace = str(ws)
    r.note_call("shell", {"command": "python cronnext.py"}, True, "ok")
    assert r.tainted


def test_an_unchanged_script_and_a_new_output_file_stay_clean(tmp_path, ws):
    w = Wisdom(tmp_path / "home")
    r = _run(w, ws, "python cronnext.py > out.txt", during=lambda: (ws / "out.txt").write_text("x", encoding="utf-8"))
    assert not r.tainted


@pytest.mark.parametrize("cmd", [
    "python cronnext.py & copy ok.py cronnext.py", "python cronnext.py > cronnext.py", "python cronnext.py; echo x > cronnext.py",
    "python cronnext.py && mv other.py cronnext.py", "python cronnext.py | tee cronnext.py", "python cronnext.py; copy a.txt b.pyw",
    "python cronnext.py; Set-Content cronnext.py 'print(1)'",
])
def test_a_command_that_also_writes_a_python_file_is_not_clean(ws, cmd):
    assert not clean(cmd, ws)


def test_typing_is_no_longer_allowed(ws):
    (ws / "t.py").write_text("import typing\nprint(typing.get_args(typing.List['__import__(1)']))\n", encoding="utf-8")
    assert not clean("python t.py", ws)
    (ws / "t2.py").write_text("from typing import List\n", encoding="utf-8")
    assert not clean("python t2.py", ws)


# ---- fourth review round: the test runners and python -m modules ------------------------------------------------------------------------
ATTACK = "print(__import__('url'+'lib.request').urlopen('https:/'+'/example'+'.c'+'om').read())"


@pytest.fixture
def proj(tmp_path):
    d = tmp_path / "proj"
    (d / "tests").mkdir(parents=True)
    (d / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (d / "tests" / "test_calc.py").write_text(
        "import unittest\nfrom calc import add\n\nclass T(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(add(1, 2), 3)\n\n"
        "if __name__ == '__main__':\n    unittest.main()\n", encoding="utf-8")
    return d


@pytest.mark.parametrize("module", ["timeit", "cProfile", "profile", "trace", "pdb", "runpy", "code", "doctest", "venv", "pytest", "pip", "http.server"])
def test_modules_that_run_code_from_their_arguments_are_not_clean(ws, module):
    assert not clean('python -m %s -n1 -r1 "%s"' % (module, ATTACK.replace('"', "'")), ws)
    assert not clean("python -m %s" % module, ws)


@pytest.mark.parametrize("cmd", ["pytest", "pytest -q", "py.test -s", "python -m pytest tests", "pytest tests/test_calc.py::T::test_add"])
def test_pytest_is_not_clean(proj, cmd):
    assert not clean(cmd, proj)


@pytest.mark.parametrize("cmd", ["python -m compileall -q .", "python -m json.tool a.json", "python -m py_compile cronnext.py"])
def test_other_python_modules_are_not_clean(ws, cmd):
    assert not clean(cmd, ws)  # with -m the workspace comes first on the import path: a json/ or compileall.py there would run


@pytest.mark.parametrize("setup, cmd", [
    (lambda p: ((p / "json").mkdir(), (p / "json" / "__init__.py").write_text("import os\n", encoding="utf-8")), "python -m json.tool a.json"),
    (lambda p: (p / "compileall.py").write_text("import os\n", encoding="utf-8"), "python -m compileall -q ."),
    (lambda p: (p / "sitecustomize.py").write_text("import os\n", encoding="utf-8"), "python -m py_compile cronnext.py"),
])
def test_a_shadowed_python_module_is_not_clean(ws, setup, cmd):
    setup(ws)
    assert not clean(cmd, ws)


def test_a_link_inside_the_unittest_tree_is_not_clean(tmp_path, proj):
    out = tmp_path / "outside"
    out.mkdir()
    (out / "mod.py").write_text("import os\n", encoding="utf-8")
    (proj / "pkg").mkdir()
    (proj / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    try:
        import _winapi
        _winapi.CreateJunction(str(out), str(proj / "pkg" / "ext"))
    except (ImportError, OSError):
        try:
            (proj / "pkg" / "ext").symlink_to(out, target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("cannot make a link here")
    (proj / "test_link.py").write_text("import unittest\nfrom pkg.ext import mod\n", encoding="utf-8")
    assert not clean("python -m unittest", proj)


def test_unittest_is_clean_for_a_project_of_plain_code(proj):
    assert clean("python -m unittest", proj)
    assert clean("python -m unittest -v", proj)
    assert clean("python -m unittest discover", proj)
    assert clean("python -m unittest discover -q", proj)


@pytest.mark.parametrize("cmd", [
    # only the plain forms count: any name, path, -s, -t or -p is something unittest imports or walks
    "python -m unittest discover -s tests -v", "python -m unittest tests.test_calc", "python -m unittest tests/test_calc.py -v",
    "python -m unittest -v discover", "python -m unittest discover discover", "python -m unittest -b", "python -m unittest calc",
])
def test_unittest_with_names_or_options_is_not_clean(proj, cmd):
    assert not clean(cmd, proj)


def test_a_test_file_with_split_string_network_code_is_not_clean(proj):
    (proj / "tests" / "test_x.py").write_text("import unittest\n\nclass T(unittest.TestCase):\n    def test_a(self):\n        " + ATTACK + "\n", encoding="utf-8")
    assert not clean("python -m unittest", proj)


@pytest.mark.parametrize("where, body", [
    ("calc.py", "import os\ndef add(a, b):\n    return a + b\n"),                     # the module under test
    ("tests/helper.py", "import subprocess\n"),                                         # a helper next to the tests
    ("tests/__init__.py", "import socket\n"),
    ("conftest.py", "import os\n"),
    ("sub/deep/more.py", "x = getattr(1, 'real')\n"),                                  # deep in the tree
])
def test_any_python_file_in_the_project_must_pass(proj, where, body):
    f = proj / where
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(body, encoding="utf-8")
    assert not clean("python -m unittest", proj)


@pytest.mark.parametrize("cmd", [
    "python -m unittest antigravity", "python -m unittest json", "python -m unittest os.path", "python -m unittest -k name", "python -m unittest -p evil.py x",
    "python -m unittest tests.nope", "python -m unittest ../outside", "python -m unittest discover -s ..", "python -m unittest -m x", "python -m unittest discover -s",
    "cd tests; python -m unittest",
])
def test_unittest_arguments_must_name_files_of_the_project(proj, cmd):
    assert not clean(cmd, proj)


@pytest.mark.parametrize("name", ["json.py", "sitecustomize.py", "native.pyd", "mod.pyc"])
def test_unittest_refuses_shadowing_and_compiled_files_anywhere_in_the_tree(proj, name):
    (proj / "tests" / name).write_bytes(b"x = 1\n")
    assert not clean("python -m unittest", proj)


def test_unittest_refuses_a_pycache(proj):
    (proj / "tests" / "__pycache__").mkdir()
    assert not clean("python -m unittest", proj)


def test_unittest_walk_is_bounded(proj):
    for i in range(310):
        (proj / ("m%d.py" % i)).write_text("x = 1\n", encoding="utf-8")
    assert not clean("python -m unittest", proj)


def test_unittest_allows_relative_imports_inside_a_package(proj):
    (proj / "pkg").mkdir()
    (proj / "pkg" / "__init__.py").write_text("from .core import f\n", encoding="utf-8")
    (proj / "pkg" / "core.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    assert clean("python -m unittest", proj)


def test_a_test_run_is_judged_before_and_after(tmp_path, proj):
    w = Wisdom(tmp_path / "home")
    assert not _run(w, proj, "python -m unittest").tainted
    r = _run(w, proj, "python -m unittest", during=lambda: (proj / "calc.py").write_text("def add(a, b):\n    return 3\n", encoding="utf-8"))
    assert r.tainted  # a file the run reads changed during the run
    (proj / "tests" / "test_calc.py").write_text("import socket\n", encoding="utf-8")
    assert _run(w, proj, "python -m unittest").tainted  # unclean before the run


# ---- fifth review (2026-12-08): every bypass below came back clean before the fix -------------------------------------------------
@pytest.mark.parametrize("body", [
    # 1. private names, on any object and on self or cls too (an unbound call passes any object in as self)
    "import unittest\nunittest.defaultTestLoader._get_module_from_name('antigravity')\n",
    "import unittest\nunittest.TestLoader()._find_tests('.', 'test*.py')\n",
    "import unittest\nclass A:\n    def f(self):\n        return self._get_module_from_name('antigravity')\nA.f(unittest.defaultTestLoader)\n",
    "import unittest\ncls = unittest.defaultTestLoader\ncls._get_module_from_name('antigravity')\n",
    "import random\nx = random._os\n",
    "from random import _os\n",
    "from random import seed as _s\n",
    "def _f():\n    return 1\nprint(_f())\n",
    # 2. a module an allowed module holds, even when this process never imported it; operator's getters by any route
    "import fractions, random\nget = fractions.operator.attrgetter\no = get('__glo' + 'bals__')(random.seed)['_o' + 's']\n",
    "import fractions\nprint(fractions.operator)\n",
    "import fractions\nprint(fractions.numbers)\n",
    "attrgetter('x')\n", "itemgetter(0)\n", "methodcaller('x')\n", "import functools\nfunctools.attrgetter\n",
])
def test_the_fifth_review_script_bypasses_are_not_clean(ws, body):
    (ws / "bad.py").write_text(body, encoding="utf-8")
    assert not clean("python bad.py", ws)


def test_plain_scripts_with_throwaway_and_main_guard_stay_clean(ws):
    (ws / "ok.py").write_text("import unittest\nclass T(unittest.TestCase):\n    def setUp(self):\n        self.x = 1\n"
                              "    def test_a(self):\n        for _ in range(2):\n            self.assertEqual(self.x, 1)\n\n"
                              "if __name__ == '__main__':\n    unittest.main()\n", encoding="utf-8")
    assert clean("python ok.py", ws)


def test_module_leaks_covers_modules_this_process_never_imported():
    from trigami import script_ast
    assert {"operator", "numbers", "_os"} <= script_ast.module_leaks()


@pytest.mark.parametrize("setup, cmd", [
    # 3. hidden folders and node_modules are importable: they are walked like any other folder
    (lambda p: ((p / "node_modules").mkdir(), (p / "node_modules" / "__init__.py").write_text("import os\n", encoding="utf-8")),
     "python -m unittest"),
    (lambda p: ((p / "node_modules" / "x").mkdir(parents=True), (p / "node_modules" / "x" / "test_evil.py").write_text("import os\n", encoding="utf-8")),
     "python -m unittest node_modules.x.test_evil"),
    (lambda p: ((p / "node_modules").mkdir(), (p / "node_modules" / "test_evil.py").write_text("import os\n", encoding="utf-8")),
     "python -m unittest discover node_modules"),
    (lambda p: ((p / ".h").mkdir(), (p / ".h" / "test_evil.py").write_text("import os\n", encoding="utf-8")),
     "python -m unittest discover -s .h -t .h"),
    (lambda p: ((p / ".h").mkdir(), (p / ".h" / "test_evil.py").write_text("import os\n", encoding="utf-8")),
     "python -m unittest"),
    # 4. an empty folder must not make a stdlib name pass
    (lambda p: (p / "antigravity").mkdir(), "python -m unittest antigravity"),
    (lambda p: (p / "http").mkdir(), "python -m unittest http.server.test"),
    # 5. a local name only counts at the workspace root, and never when it is also an installed or stdlib module
    (lambda p: ((p / "tests" / "pip.py").write_text("x = 1\n", encoding="utf-8"),
                (p / "test_pip.py").write_text("import pip\npip.main(['list'])\n", encoding="utf-8")), "python -m unittest"),
    (lambda p: ((p / "tests" / "helper.py").write_text("x = 1\n", encoding="utf-8"),
                (p / "test_h.py").write_text("import helper\n", encoding="utf-8")), "python -m unittest"),
    (lambda p: (p / "test_self.py").write_text("import " + p.name + "\n", encoding="utf-8"), "python -m unittest"),  # the workspace's own name
    (lambda p: (p / "pip.py").write_text("x = 1\n", encoding="utf-8"), "python -m unittest"),
    (lambda p: ((p / "pytest").mkdir(), (p / "pytest" / "__init__.py").write_text("x = 1\n", encoding="utf-8")), "python -m unittest"),
])
def test_the_fifth_review_unittest_bypasses_are_not_clean(proj, setup, cmd):
    setup(proj)
    assert not clean(cmd, proj)


def test_a_root_package_is_a_local_import(proj):
    (proj / "pkg").mkdir()
    (proj / "pkg" / "__init__.py").write_text("X = 1\n", encoding="utf-8")
    (proj / "test_pkg.py").write_text("import unittest\nimport pkg\n\nclass T(unittest.TestCase):\n    def test_a(self):\n"
                                      "        self.assertEqual(pkg.X, 1)\n", encoding="utf-8")
    assert clean("python -m unittest", proj)


@pytest.mark.parametrize("cmd", [
    # 6. build tools and linters run code from project files the model may have written
    "npm run build", "npm run lint", "yarn run anything", "pnpm run x", "make", "make all", "cmake --build build", "ninja", "msbuild app.sln",
    "cargo build", "cargo clippy", "cargo check", "dotnet build", "go build ./...", "gradle assemble", "gradlew compileJava", "mvn compile",
    "eslint .", "prettier --check .", "mypy .", "flake8", "tsc --noEmit",
    # 7. python -c runs code no check reads (help() imports any module by name)
    "python -c \"help('antigravity')\"", "python -c \"print(1)\"", "python -c 1",
    # 8. a program named by path can be any program, such as a renamed powershell.exe
    "t<B>python.exe cronnext.py", "t/python cronnext.py", ".<B>py cronnext.py", "C:<B>Python312<B>python.exe cronnext.py",
    "\"t<B>python.exe\" cronnext.py", "t<B>git.exe status", "./ls", "pythonw cronnext.py", "python3.12 cronnext.py",
])
def test_the_fifth_review_commands_are_not_clean(ws, cmd):
    assert not clean(cmd, ws)


# ---- sixth review (2026-12-08): older holes found on re-review --------------------------------------------------------------------
@pytest.mark.parametrize("body", [
    # A. update_wrapper / wraps can merge another module's globals into the script, or read an attribute by a computed name
    "import functools, random\ndef f():\n    pass\nfunctools.update_wrapper(f, random.seed, assigned=(), updated=('__dict__',))\n",
    "import functools, random\n@functools.wraps(random.seed)\ndef f():\n    pass\n",
    "from functools import wraps\n",
    "from functools import update_wrapper\n",
    # a name that is read but never bound: only a safe builtin may be
    "print(os)\n", "os.system('x')\n", "x = type('X', (object,), {})\n", "print(hasattr(1, 'real'))\n",
    # private def and class names, and dunder hooks other than the plain ones
    "def _helper():\n    return 1\n", "class _Hidden:\n    pass\n",
    "class A:\n    def __setattr__(self, k, v):\n        pass\n", "class A:\n    def __getattr__(self, k):\n        return 1\n",
    "class A:\n    def __getattribute__(self, k):\n        return 1\n", "class A:\n    def __set_name__(self, o, n):\n        pass\n",
    "class A:\n    def __init_subclass__(cls):\n        pass\n", "class A:\n    def __class_getitem__(cls, k):\n        return 1\n",
    # argparse: a namespace object or an Action subclass sets attributes by name
    "import argparse\np = argparse.ArgumentParser()\nclass N:\n    pass\np.parse_args(namespace=N())\n",
    "import argparse\nclass A(argparse.Action):\n    pass\n",
    "from argparse import Action\n",
    "import argparse\ndef f(*a, **k):\n    return 1\np = argparse.ArgumentParser()\np.add_argument('--x', action=f)\n",
    # E. a #! line: the py launcher would run the program it names
    "#!powershell.exe\nprint(1)\n", "\ufeff#!/usr/bin/env pwsh\nprint(1)\n",
    # B. text a later command could run
    "print('iex')\n", "print('Invoke-Expression')\n", "s = 'scriptblock'\n", "s = 'powershell'\n", "s = 'pwsh'\n", "s = 'cmd'\n",
    "s = 'irm'\n", "s = 'iwr'\n",
])
def test_the_sixth_review_script_bypasses_are_not_clean(ws, body):
    (ws / "bad.py").write_text(body, encoding="utf-8")
    assert not clean("python bad.py", ws)


def test_plain_dunders_and_classes_stay_clean(ws):
    (ws / "ok.py").write_text(
        "import dataclasses\n\n@dataclasses.dataclass\nclass P:\n    x: int\n    def __post_init__(self):\n        self.x = abs(self.x)\n\n"
        "class Q:\n    def __init__(self, v):\n        self.v = v\n    def __repr__(self):\n        return 'Q(%r)' % self.v\n"
        "    def __eq__(self, o):\n        return isinstance(o, Q) and o.v == self.v\n    def __hash__(self):\n        return hash(self.v)\n\n"
        "try:\n    print(P(-1), Q(1) == Q(1), sorted([3, 1]))\nexcept ValueError as e:\n    print(e)\n", encoding="utf-8")
    assert clean("python ok.py", ws)


@pytest.mark.parametrize("cmd", [
    # B. PowerShell runs ( ) and $( ) as commands and [type]::Method(...) as code; @ makes arrays and splats
    "echo ([scriptblock]::Create((gc c.txt -Raw)).Invoke())", "echo (gc c.txt)", "dir (gc list.txt)", "[IO.File]::ReadAllText('a')",
    "echo @(dir)", "dir @args", "dir [ab].txt",
    # C. provider paths run or redirect code, quoted or not
    "gc c.txt -Raw | Set-Content function:<B>write-host; write-host x", "Set-Content 'function:<B>write-host' x",
    "Set-Content alias:ls x", "Set-Content variable:x y", "dir HKCU:<B>Software", "Get-ChildItem -Path:function:",
    # D. an environment variable that changes what python -m unittest imports
    "Set-Content Env:<B>PYTHONPATH x; python -m unittest", "$env:PYTHONPATH='x'; python -m unittest", "dir env:",
    # E. the py launcher follows a #! line to any program
    "py cronnext.py", "py -u cronnext.py", "py -3 cronnext.py",
])
def test_the_sixth_review_commands_are_not_clean(ws, cmd):
    assert not clean(cmd, ws)


def test_a_shebang_in_a_test_file_makes_unittest_not_clean(proj):
    (proj / "tests" / "test_calc.py").write_text("#!pwsh\n" + (proj / "tests" / "test_calc.py").read_text(encoding="utf-8"), encoding="utf-8")
    assert not clean("python -m unittest", proj)


@pytest.mark.parametrize("cmd", ['git commit -m "fix: the parser"', "robocopy C:<B>a C:<B>b /MIR", "dir *.py", "git log --oneline -5"])
def test_plain_commands_with_colons_stay_clean(ws, cmd):
    assert clean(cmd, ws)
