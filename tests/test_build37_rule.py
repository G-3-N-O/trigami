"""Build 37: the Safe-project rule also allows comma-list and array pipes, plain `$env:` reads and variables, and
`python -c` with the project's own Python (shapes build 36's QA saw refused). Every refused neighbor is listed too."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from trigami.projectrule import is_project_command

B = chr(92)
WIN = unittest.skipUnless(os.name == "nt", "PowerShell shapes")


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "proj"
        (self.root / "calc_app").mkdir(parents=True)
        (self.root / "calc.py").write_text("", encoding="utf-8")
        (self.root / "calc_app" / "calc.py").write_text("", encoding="utf-8")
        (self.root / ".python").mkdir()
        (self.root / ".python" / "python.exe").write_text("", encoding="utf-8")
        (self.root / "exprs.txt").write_text("1+1", encoding="utf-8")

    def ok(self, cmd):
        return is_project_command(cmd, self.root)

    def check(self, allowed, refused):
        for cmd in allowed:
            with self.subTest(allowed=cmd):
                self.assertTrue(self.ok(cmd))
        for cmd in refused:
            with self.subTest(refused=cmd):
                self.assertFalse(self.ok(cmd))


@WIN
class ListPipeTests(Base):
    def test_lists_and_arrays_of_plain_text_piped_into_the_projects_program(self):
        self.check(
            ['"1+1","2*3" | python calc.py', f'"1+1","2*3" | .python{B}python.exe calc.py', '"1+1", "2*3" | python calc.py',
             '@("1+1","2*3") | python calc.py', "@('1+1', '2*3') | python calc.py", "1,2,3 | python calc.py",
             '@("1+1") | python calc.py', f'cd calc_app; @("3 * (1+2)","10 / 4") | ..{B}.python{B}python.exe calc.py',
             '"1+1","2*3" | & ".python/python.exe" calc.py 2>&1', '"1","2" | python calc.py | Select-Object -First 5'],
            ['"1+1",$x | python calc.py', '"1+1","$x" | python calc.py', '"1+1",(Get-Content exprs.txt) | python calc.py',
             "@(Get-Content exprs.txt) | python calc.py", '@("1+1",dir) | python calc.py', '"1",,"2" | python calc.py',
             '"1+1", | python calc.py', '@("1+1" | python calc.py', '"1+1","2*3" | python calc.py | python calc.py',
             '@("1+1","2*3") | python ../other.py', '"1+1","2*3" > out.txt', '"1","2" | Out-File x.txt',
             "@('a'+'b') | python calc.py", '"1+1","2*3" | python -c "print(1)"', '"a","b" | iex', "1,2,calc | python calc.py",
             '@("1")+@("2") | python calc.py', '"`whoami`","2" | python calc.py', '"%x%","2" | python calc.py',
             "(1,2) | python calc.py", "1..3 | python calc.py", '"a","b" | python missing.py', "@() | python calc.py",
             "Get-Content exprs.txt | python calc.py", "type exprs.txt | python calc.py", "cat exprs.txt | python calc.py"])


@WIN
class EnvAndVariableTests(Base):
    def test_env_reads_and_assignments(self):
        self.check(
            ["$env:COMPUTERNAME", "$env:PYTHONPATH", "echo $env:USERNAME", "Write-Output $env:COMPUTERNAME 'x'",
             "$env:PYTHONPATH = '.'; python -m unittest", '$env:PYTHONPATH="."; python calc.py',
             "$env:PYTHONPATH='calc_app'; python -m unittest", "$env:PYTHONUTF8 = 1; python calc.py",
             "$env:PYTHONIOENCODING='utf-8'; python calc.py", "$env:PYTHONDONTWRITEBYTECODE=1; python -m unittest",
             '$env:PYTHONPATH = "."; $env:PYTHONUTF8=1; python -m unittest', "$env:COMPUTERNAME | python calc.py",
             "echo $env:COMPUTERNAME | python calc.py"],
            ["$env:PATH = '.'; python calc.py", "$env:API_KEY", "$env:GH_PAT", "$env:DATABASE_URL", "$env:OPENAI", "$env:ANTHROPIC", "$env:JWT", "$env:SLACK_WEBHOOK", "$env:USERPROFILE",
             "$env:PYTHONPATH = 'calc.py'", "echo $env:OPENAI_API_KEY", "$env:GITHUB_TOKEN | python calc.py",
             "$env:MY_PASSWORD", "$env:AWS_SECRET_ACCESS_KEY", "$env:PYTHONPATH = '..'", "$env:PYTHONPATH = 'C:/x'",
             "$env:PYTHONPATH = ''", "$env:PYTHONSTARTUP = 'calc.py'; python calc.py", "$env:PYTHONHOME = '.'",
             "$env:COMSPEC = 'calc.py'", "$env:PSModulePath = '.'", "$env:NODE_OPTIONS = 'x'", "$env:GIT_DIR = '.'",
             "$env:PYTHONUTF8 = $env:PATH", "$env:PYTHONPATH = $x", "$env:PYTHONUTF8 = 'a b'", "$env:PYTHONUTF8 = 1 2",
             "$env:PYTHONUTF8 = 1; $env:PATH = 'x'", "$env:Path+='x'", "$env:A.Length", "$env:COMPUTERNAME.ToUpper()",
             "${env:COMPUTERNAME}", "$($env:COMPUTERNAME)", "$env:", "$env:X:Y", "echo $env:COMPUTERNAME > out.txt",
             "echo $env:COMPUTERNAME | more", "python calc.py $env:COMPUTERNAME", "python calc.py $env:PATH",
             "$env:X | Out-File y.txt", "Remove-Item $env:TEMP", "& $env:COMSPEC", "$env:COMPUTERNAME; dir"])

    def test_variables_that_hold_only_quoted_text(self):
        self.check(
            ['$exprs = "1+1","2*3"; $exprs | python calc.py', '$e="1+1"; echo $e | python calc.py',
             '$e = @("1+1","2*3"); $e | python calc.py 2>&1', "$e = '1+1'; Write-Output $e", "$n = 5; $n | python calc.py"],
            ["$x", "$_ = 'a'", "$x = 1 + 2", '$x = Get-Content exprs.txt; $x | python calc.py', '$x = "1+1"; $y | python calc.py',
             '$x = "$env:PATH"', '$x = "1+1"; $x.ToUpper()', "$x = (dir); $x | python calc.py", '$x = "a" + "b"',
             '$x = "1+1"; python calc.py $x', '$x = "1+1"; echo "$x" | python calc.py', '$args = "a"; $args | python calc.py',
             '$ErrorActionPreference = "x"; python calc.py', '$null = "a"', '$PROFILE = "a"', '$env = "a"',
             '$x = "a"; $x = Get-Content exprs.txt; $x | python calc.py', "$x = 1; $x | python calc.py extra ../x",
             '$x = "1+1" | python calc.py', "$x = $y", '$x = ${env:PATH}', "$x = @{a=1}", "$x = { dir }"])


@WIN
class InlineCodeTests(Base):
    def test_inline_code_with_the_projects_own_python(self):
        self.check(
            [f'.python{B}python.exe -c "print(1+2)"', '.python/python.exe -c "import calc; print(1 / 2)"',
             f'& ".python{B}python.exe" -c "import calc; print(calc.add(1, 2))"', ".python/python.exe -u -c 'print(1)'",
             '.python/python.exe -c "from calc import add; print(add(2, 3))" 2>&1',
             f'cd calc_app; ..{B}.python{B}python.exe -c "import calc; print(sum([1,2,3]))"',
             ".python/python.exe -c \"d = {'a': 1}; print(d['a'])\"", ".python/python.exe -c \"import json, math; print(json.dumps([math.sqrt(16)]))\"",
             ".python/python.exe -c \"from decimal import Decimal; import calc; print(Decimal('1.5') + 1)\"",
             '.python/python.exe -c "for i in range(3): print(i * 2)"', ".python/python.exe -c \"import collections as c; print(c.Counter('aab'))\"",
             ".python/python.exe -c \"print('x')\" 2>&1 | Select-Object -Last 5", '.python/python.exe -c "print(7 // 2)"'],
            ['python -c "print(1)"', 'py -c "print(1)"', 'python3 -c "print(1)"', "python -c print(1)",
             f'..{B}.python{B}python.exe -c "print(1)"', ".python/python.exe -c", '.python/python.exe -c ""', '.python/python.exe -c " "',
             '.python/python.exe -c "print(1)" extra', '.python/python.exe -c "print(1)" calc.py',
             ".python/python.exe -c \"import os; os.system('dir')\"",
             '.python/python.exe -c "import subprocess"', '.python/python.exe -c "import socket"',
             '.python/python.exe -c "import urllib.request"', '.python/python.exe -c "import ctypes"',
             ".python/python.exe -c \"eval('1')\"", ".python/python.exe -c \"exec('1')\"", ".python/python.exe -c \"__import__('os')\"",
             '.python/python.exe -c "import shutil"', ".python/python.exe -c \"import os; os.remove('x')\"",
             ".python/python.exe -c \"open('x', 'w')\"", ".python/python.exe -c \"open('x', mode='a')\"",
             ".python/python.exe -c \"import pathlib; pathlib.Path('x').write_text('1')\"",
             ".python/python.exe -c \"import os; os.mkdir('x')\"",
             # build 37 review: bypasses of a name denylist, now refused because the code is parsed
             ".python/python.exe -c \"from os import system; system('calc')\"", ".python/python.exe -c \"import os as o; o.system('calc')\"",
             ".python/python.exe -c \"import nt; nt.system('calc')\"", ".python/python.exe -c \"import posix\"", ".python/python.exe -c \"import _winapi\"",
             ".python/python.exe -c \"import os; print(vars(os)['sys'+'tem']('calc'))\"", ".python/python.exe -c \"import os; os.__dict__\"",
             ".python/python.exe -c \"from os import *\"", ".python/python.exe -c \"import asyncio\"", ".python/python.exe -c \"import xmlrpc.client\"",
             ".python/python.exe -c \"import ssl\"", ".python/python.exe -c \"import imaplib\"", ".python/python.exe -c \"import os; print(os.getenv('X'))\"",
             ".python/python.exe -c \"print(open('a.txt','r+').truncate(0))\"", ".python/python.exe -c \"print(open('.env').read())\"",
             ".python/python.exe -c \"import pathlib; pathlib.Path('a').touch()\"", ".python/python.exe -c \"import zipfile\"",
             ".python/python.exe -c \"import sqlite3\"", ".python/python.exe -c \"import logging\"", ".python/python.exe -c \"import tempfile\"",
             ".python/python.exe -c \"import runpy; runpy.run_path('x.py')\"", ".python/python.exe -c \"import pdb\"",
             ".python/python.exe -c \"import re; print(re.sys)\"", ".python/python.exe -c \"from json import decoder\"",
             ".python/python.exe -c \"import collections; print(collections.abc)\"", ".python/python.exe -c \"import calc; print(calc.os)\"",
             ".python/python.exe -c \"print(().__class__.__bases__)\"", ".python/python.exe -c \"print('{0.__class__}'.format(1))\"",
             ".python/python.exe -c \"print(type(1))\"", ".python/python.exe -c \"x = [c for c in ().__class__.__mro__]\"",
             ".python/python.exe -c \"import string\"", ".python/python.exe -c \"import functools\"", ".python/python.exe -c \"import operator\"",
             ".python/python.exe -c \"import calc as _c\"", ".python/python.exe -c \"import nowhere\"", ".python/python.exe -c \"from . import x\"",
             ".python/python.exe -c \"def f(): pass\"", ".python/python.exe -c \"while True: pass\"", ".python/python.exe -c \"lambda: 1\"",
             ".python/python.exe -c \"try: pass\"", ".python/python.exe -c \"with x: pass\"", ".python/python.exe -c \"print(1 +)\"",
             ".python/python.exe -c \"class A: pass\"", ".python/python.exe -c \"del x\"", ".python/python.exe -c \"print(__builtins__)\"",
             ".python/python.exe -c \"print(f'{x.__class__}')\"", ".python/python.exe -c \"print(**{'a': 1})\"", ".python/python.exe -c \"exit()\"", ".python/python.exe -c \"open('../x')\"",
             ".python/python.exe -c \"open('C:/x')\"", ".python/python.exe -c \"open('/etc/passwd')\"",
             ".python/python.exe -c \"open('~/x')\"", '.python/python.exe -c "print($x)"', '.python/python.exe -c "print(`whoami`)"',
             ".python/python.exe -c \"print('%PATH%')\"", '.python/python.exe -c "print(1)" > out.txt',
             '.python/python.exe -c "print(1)" | python calc.py', '.python/python.exe -c "print(1)"; dir',
             '.python/python.exe -c "print(1)" && python -c "print(2)"', ".python/python.exe -c \"import sys; print(sys.path)\"",
             '.python/python.exe -c "import sitecustomize"', ".python/python.exe -c \"open('.git/config')\"",
             ".python/python.exe -c \"open('.trigami/JOB.json')\"", '.python/python.exe -c "input()"',
             '.python/python.exe -c "import importlib"', '.python/python.exe -c "import multiprocessing"',
             '.python/python.exe -c "print(1" "2")',
             '.python/python.exe -c "' + "a" * 450 + '"', '.python/python.exe -W error -c "print(1)"',
             ".python/python.exe -c \"print('\u00e9')\"", 'calc.py -c "print(1)"', '.python/python.exe -c "import sys; sys.exit(1)"',
             'C:/Windows/py.exe -c "print(1)"', '.python/python.exe -c "print(1)"; $x', '.python/python.exe -c "print(1)\\n"',
             ".python/python.exe -c \"open(r'C:\\x')\"", ".python/python.exe -c 'print(\"a\")'"])


class ThroughThePolicyTests(unittest.TestCase):
    """The same shapes through the real policy: no earlier lock refuses them, and the refused ones stay refused."""

    @WIN
    def test_policy(self):
        from trigami.executor import Executor
        from trigami.tools import Toolbox
        from .test_build33_policy import PolicyBase

        class Inner(PolicyBase):
            def runTest(self):
                pass
        inner = Inner()
        inner.setUp()
        self.addCleanup(inner.tearDown)
        ws = inner.ws
        (ws / "calc.py").write_text("print('hi')", encoding="utf-8")
        (ws / ".python").mkdir()
        (ws / ".python" / "python.exe").write_text("", encoding="utf-8")
        (ws / "exprs.txt").write_text("1+1", encoding="utf-8")
        pol = inner.policy(None)
        pol.network_blocked = lambda: True
        ex = Executor(pol, Toolbox(ws, guard=pol.guard), confirm=lambda n, a, r: False)
        for cmd in ('"1+1","2*3" | .python\\python.exe calc.py', '@("1+1","2*3") | .python\\python.exe calc.py',
                    "$env:PYTHONPATH = '.'; .python\\python.exe -m unittest", "$env:COMPUTERNAME",
                    '$e = "1+1","2*3"; $e | python calc.py', '.python\\python.exe -c "import calc; print(1 / 2)"'):
            with self.subTest(cmd=cmd):
                d = ex.policy.check("shell", {"command": cmd})
                self.assertEqual((d.verdict, d.rule), ("allow", "shell.project_rule"), cmd)
        for cmd in ("echo $env:COMPUTERNAME",  # the path guard's own lock: a variable in an argument may build a path
                    "Get-Content exprs.txt | python calc.py", '$x = Get-Content exprs.txt; $x | python calc.py',
                    '.python\\python.exe -c "import subprocess"', "$env:OPENAI_API_KEY", 'python -c "print(1)"',
                    '"1+1","2*3" > out.txt'):
            with self.subTest(cmd=cmd):
                self.assertNotEqual(ex.policy.check("shell", {"command": cmd}).verdict, "allow", cmd)


if __name__ == "__main__":
    unittest.main()
