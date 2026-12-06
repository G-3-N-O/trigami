"""Build the Trigami wheel, install it in a clean virtual environment and prove the install works.

    python tools/check_wheel.py                    # temporary folder, deleted afterward
    python tools/check_wheel.py --work C:\\tmp\\trigami-wheel --keep

Steps (exit code 0 only when every one passes):
  1. `pip wheel . --no-deps` builds the wheel from this checkout.
  2. The wheel's file list is checked: every package and every data file under trigami/ is in it, and nothing from the
     private Pro package (trigami_pro), private/, tests/, docs/ or a __pycache__ folder is.
  3. A fresh venv gets the wheel and its dependencies (from PyPI).
  4. `trigami --version` runs from the venv, outside this checkout, so the source tree cannot be imported by accident.
  5. `trigami gui --no-window` starts on a free 127.0.0.1 port with a throwaway home; the page, a static file and
     /api/about are fetched with the session cookie; then the server is stopped.
The sign-in token of the throwaway server is never printed. Standard library only (Python 3.12+).
"""
from __future__ import annotations

import argparse
import http.cookiejar
import json
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PKG = ROOT / "trigami"
FORBIDDEN = re.compile(r"(^|/)(trigami_pro|private|tests|docs|bench|supabase|__pycache__)(/|$)|\.py[co]$")


def step(msg: str) -> None:
    print(f"== {msg}", flush=True)


def run(args, **kw) -> subprocess.CompletedProcess:
    r = subprocess.run([str(a) for a in args], capture_output=True, text=True, encoding="utf-8", errors="replace", **kw)
    if r.returncode != 0:
        raise SystemExit(f"FAILED ({r.returncode}): {' '.join(map(str, args))}\n{(r.stdout + r.stderr)[-4000:]}")
    return r


def source_files() -> set[str]:
    """Every file under trigami/ that a source install must ship (wheel-style paths): the tracked files when this is a git
    checkout (stray untracked files are not the wheel's business), else everything on disk."""
    try:
        r = subprocess.run(["git", "ls-files", "-z", "trigami"], cwd=ROOT, capture_output=True, check=True)
        tracked = {n for n in r.stdout.decode("utf-8").split("\0") if n}
        if tracked:
            return tracked
    except (OSError, subprocess.CalledProcessError):
        pass
    out = set()
    for p in PKG.rglob("*"):
        if p.is_file() and "__pycache__" not in p.parts and p.suffix not in (".pyc", ".pyo"):
            out.add(p.relative_to(ROOT).as_posix())
    return out


def check_contents(wheel: Path) -> int:
    with zipfile.ZipFile(wheel) as z:
        names = [n for n in z.namelist() if ".dist-info/" not in n]
    bad = [n for n in names if FORBIDDEN.search(n)]
    if bad:
        raise SystemExit("FAILED: the wheel holds files that must never ship:\n  " + "\n  ".join(bad[:40]))
    if any(not n.startswith("trigami/") for n in names):
        raise SystemExit("FAILED: files outside trigami/ in the wheel:\n  " + "\n  ".join(n for n in names if not n.startswith("trigami/")))
    missing = sorted(source_files() - set(names))
    if missing:
        raise SystemExit("FAILED: files under trigami/ that the wheel leaves out (package discovery or package-data):\n  "
                         + "\n  ".join(missing[:60]))
    return len(names)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def stop(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
    else:
        proc.terminate()
    try:
        proc.wait(timeout=20)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)


def probe_gui(trigami_exe: Path, env: dict, work: Path) -> None:
    ws = work / "workspace"
    ws.mkdir(exist_ok=True)
    port = free_port()
    proc = subprocess.Popen([str(trigami_exe), "gui", "--no-window", "--print-url", "--port", str(port), "--workspace", str(ws)],
                            cwd=work, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                            text=True, encoding="utf-8", errors="replace")
    lines: queue.Queue = queue.Queue()
    threading.Thread(target=lambda: [lines.put(ln) for ln in proc.stdout], daemon=True).start()
    try:
        url, seen, deadline = None, [], time.time() + 90
        while url is None and time.time() < deadline:
            try:
                ln = lines.get(timeout=1)
            except queue.Empty:
                if proc.poll() is not None:
                    break
                continue
            m = re.search(r"http://127\.0\.0\.1:%d/\?t=\S+" % port, ln)
            if m:
                url = m.group(0)
            else:
                seen.append(ln.rstrip())
        if url is None:
            raise SystemExit("FAILED: the GUI server did not print its address within 90 s. Output:\n  " + "\n  ".join(seen[-30:]))
        base = f"http://127.0.0.1:{port}"
        jar = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        # The bootstrap sets the cookie and redirects to /; the opener follows it, so this returns the page.
        with opener.open(url, timeout=20) as r:
            page = r.read().decode("utf-8", "replace")
            if r.status != 200 or "<script" not in page:
                raise SystemExit(f"FAILED: GET / returned {r.status} without the app page")
        with opener.open(base + "/app.js", timeout=20) as r:
            if r.status != 200 or len(r.read()) < 1000:
                raise SystemExit("FAILED: /app.js did not come back (static files missing from the wheel?)")
        with opener.open(base + "/api/about", timeout=20) as r:
            about = json.loads(r.read().decode("utf-8"))
        print(f"   GUI server answered on port {port}: page, /app.js, /api/about (version {about.get('version')})", flush=True)
        try:
            urllib.request.urlopen(base + "/api/about", timeout=10)
            raise SystemExit("FAILED: /api/about answered without the session cookie")
        except urllib.error.HTTPError as e:
            if e.code != 401:
                raise SystemExit(f"FAILED: /api/about without the cookie returned {e.code}, expected 401")
    finally:
        stop(proc)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--work", help="working folder (default: a new temporary folder)")
    ap.add_argument("--keep", action="store_true", help="keep the working folder afterward")
    a = ap.parse_args(argv)
    if a.work:
        work = Path(a.work).resolve()
        if work.exists() and any(work.iterdir()):
            print(f"refusing: {work} is not empty")
            return 2
        work.mkdir(parents=True, exist_ok=True)
    else:
        work = Path(tempfile.mkdtemp(prefix="trigami-wheel-"))
    t0 = time.time()
    try:
        step("building the wheel")
        dist = work / "dist"
        run([sys.executable, "-m", "pip", "wheel", ".", "--no-deps", "--quiet", "-w", dist], cwd=ROOT)
        # setuptools leaves build/ and *.egg-info in the checkout; they are ignored by git, but tidy them anyway.
        shutil.rmtree(ROOT / "build", ignore_errors=True)
        for egg in ROOT.glob("*.egg-info"):
            shutil.rmtree(egg, ignore_errors=True)
        wheels = sorted(dist.glob("trigami-*.whl"))
        if len(wheels) != 1:
            raise SystemExit(f"FAILED: expected one wheel, found {[w.name for w in wheels]}")
        wheel = wheels[0]
        step(f"checking {wheel.name}")
        print(f"   {check_contents(wheel)} files; every package and data file under trigami/ is in it; no trigami_pro, "
              "private, tests or docs", flush=True)

        step("installing into a clean venv")
        venv = work / "venv"
        run([sys.executable, "-m", "venv", venv])
        scripts = venv / ("Scripts" if os.name == "nt" else "bin")
        py = scripts / ("python.exe" if os.name == "nt" else "python")
        run([py, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", wheel])
        exe = scripts / ("trigami.exe" if os.name == "nt" else "trigami")

        env = {k: v for k, v in os.environ.items() if not k.startswith("TRIGAMI_") and k != "PYTHONPATH"}
        env["TRIGAMI_HOME"] = str(work / "home")
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        step("trigami --version")
        r = run([exe, "--version"], cwd=work, env=env)
        version = r.stdout.strip()
        print(f"   {version}", flush=True)
        if not version:
            raise SystemExit("FAILED: trigami --version printed nothing")
        r = run([py, "-c", "import trigami, trigami.clip, trigami.desktop; print(trigami.__file__)"], cwd=work, env=env)
        if Path(r.stdout.strip()).resolve().is_relative_to(ROOT):
            raise SystemExit("FAILED: the venv imported trigami from the checkout, not the installed wheel")

        step("starting the GUI server headless")
        probe_gui(exe, env, work)
        print(f"PASS in {time.time() - t0:.0f} s", flush=True)
        return 0
    finally:
        if a.keep:
            print(f"kept {work}")
        else:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
