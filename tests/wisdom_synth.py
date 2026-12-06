"""Synthetic Wisdom data for the build 69 benchmark and accuracy tests (clearly labeled synthetic: nothing here is a real failure).

`make_lessons(n)` builds n verified, signed lessons that look like what the harness saves: a program, an error signature, a problem
and a fix, spread over a few hundred distinct (program, error) pairs and filled out with distinct detail words, so a 50,000-lesson
bank is not 50,000 copies of one text. `seed(w, n)` writes them with `Wisdom._put_many`.
"""
from __future__ import annotations

import random

from trigami import wisdom as W

NOW = 1_800_000_000.0

PROGRAMS = ("pip", "git", "npm", "robocopy", "powershell", "python", "pytest", "dotnet", "cargo", "docker", "node", "msbuild", "tar",
            "ssh", "curl", "winget", "choco", "gradle", "mvn", "go", "ruby", "gem", "yarn", "pnpm", "sqlite3", "ffmpeg", "7z", "xcopy",
            "netsh", "sc", "schtasks", "reg", "certutil", "openssl", "make", "cmake", "gcc", "clang", "java", "javac")
ERRORS = ("permission denied", "access is denied", "file not found", "module not found", "timed out", "connection refused",
          "being used by another process", "syntax error", "unterminated string literal", "command not found", "no such file or directory",
          "out of memory", "disk full", "certificate verify failed", "invalid argument", "unexpected token", "version conflict",
          "lock file exists", "path too long", "encoding error", "ssl handshake failed", "dns lookup failed", "quota exceeded",
          "checksum mismatch", "dependency cycle", "port already in use", "read only file system", "broken pipe", "stale handle",
          "missing header file")
FIXES = ("run it again from an elevated prompt", "close the other program holding the file first", "use the full path to the file",
         "install the missing package into the project virtual environment", "raise the timeout and retry once",
         "write the code to a file instead of the command line", "set the proxy variable before running it",
         "delete the stale lock file and run it again", "pass the flag that skips the prompt", "switch to the other port")
DETAIL = ("alpha", "bravo", "cobalt", "delta", "ember", "falcon", "garnet", "harbor", "indigo", "juniper", "kestrel", "lantern", "meadow",
          "nickel", "orchid", "pewter", "quartz", "raven", "sorrel", "tundra", "umber", "violet", "willow", "xenon", "yarrow", "zephyr")


def make_lessons(n: int, seed_value: int = 7) -> list[dict]:
    rnd = random.Random(seed_value)
    out = []
    for i in range(n):
        prog = PROGRAMS[i % len(PROGRAMS)]
        err = ERRORS[(i // len(PROGRAMS)) % len(ERRORS)]
        d1, d2 = DETAIL[rnd.randrange(len(DETAIL))], DETAIL[rnd.randrange(len(DETAIL))]
        fix = FIXES[rnd.randrange(len(FIXES))]
        x = {"id": f"y{i:011d}", "scope": "global", "trigger": {"tool": "shell", "program": prog, "signature": err}, "created": NOW,
             "last_used": NOW, "source": "retry", "wrong": f"{prog} failed with {err} while handling the {d1} {d2} batch {i}",
             "works": f"{fix} ({d1} {d2} {i})", "tags": f"{prog} {d1}", "error": err}
        W.sign(x)
        out.append(x)
    return out


def seed(w: "W.Wisdom", n: int) -> list[dict]:
    rows = make_lessons(n)
    w._put_many(rows)
    return rows
