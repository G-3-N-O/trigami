"""Run the whole unit test suite in parallel, one process per test module.

    python tools/run_tests.py                 # all modules, one worker per CPU (capped at 12)
    python tools/run_tests.py -j 8            # eight workers
    python tools/run_tests.py test_gate test_build48_stall   # only these modules
    python tools/run_tests.py --serial        # one worker, same as `python -m unittest discover`

Each module runs in its own interpreter (`python -m unittest tests.<module>`), so the per-process
throwaway config home that `tests/__init__.py` creates keeps the workers from sharing any state.
Modules in SOLO run alone, after the parallel batch, because they need a fixed port or are
timing-sensitive under load. Exit code 0 only when every module passed.
"""

import argparse
import concurrent.futures
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = ROOT / "tests"

# Modules that must not share the machine with other test processes (fixed ports, wall-clock timing).
SOLO = set()


def modules():
    return sorted(p.stem for p in TESTS.glob("test_*.py"))


def run_one(name, timeout):
    t0 = time.time()
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    try:
        p = subprocess.run([sys.executable, "-m", "unittest", f"tests.{name}"], cwd=ROOT, env=env,
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        out, rc = (p.stdout or "") + (p.stderr or ""), p.returncode
    except subprocess.TimeoutExpired as e:
        out, rc = f"TIMEOUT after {timeout}s\n{(e.stdout or b'')!r}", 124
    ran = re.search(r"^Ran (\d+) tests?", out, re.M)
    skipped = re.search(r"skipped=(\d+)", out)
    return {"name": name, "rc": rc, "ran": int(ran.group(1)) if ran else 0,
            "skipped": int(skipped.group(1)) if skipped else 0, "secs": time.time() - t0, "out": out}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("names", nargs="*", help="test module names (default: all)")
    ap.add_argument("-j", "--jobs", type=int, default=0, help="workers (default: CPU count, at most 12)")
    ap.add_argument("--serial", action="store_true", help="one worker")
    ap.add_argument("--timeout", type=int, default=1800, help="seconds allowed per module")
    a = ap.parse_args(argv)
    names = [n.removesuffix(".py").replace("tests.", "") for n in a.names] or modules()
    jobs = 1 if a.serial else (a.jobs or min(12, os.cpu_count() or 4))
    # Longest first (file size is a fair guess) so the big modules do not start last.
    size = lambda n: (TESTS / f"{n}.py").stat().st_size if (TESTS / f"{n}.py").exists() else 0
    parallel = sorted((n for n in names if n not in SOLO), key=size, reverse=True)
    solo = [n for n in names if n in SOLO]
    t0 = time.time()
    results = []
    with concurrent.futures.ThreadPoolExecutor(jobs) as ex:
        for r in ex.map(lambda n: run_one(n, a.timeout), parallel):
            results.append(r)
            if r["rc"]:
                print(f"FAIL {r['name']} ({r['secs']:.0f}s)", flush=True)
    for n in solo:
        r = run_one(n, a.timeout)
        results.append(r)
        if r["rc"]:
            print(f"FAIL {n} ({r['secs']:.0f}s)", flush=True)
    bad = [r for r in results if r["rc"]]
    for r in bad:
        print("\n" + "=" * 70 + f"\n{r['name']} (exit {r['rc']})\n" + "=" * 70)
        print(r["out"][-6000:])
    ran = sum(r["ran"] for r in results)
    skipped = sum(r["skipped"] for r in results)
    slow = sorted(results, key=lambda r: -r["secs"])[:5]
    print("\nSlowest: " + ", ".join(f"{r['name']} {r['secs']:.0f}s" for r in slow))
    print(f"\nRan {ran} tests in {len(results)} modules, {jobs} workers, {time.time() - t0:.0f}s, "
          f"{skipped} skipped: {'FAILED, ' + str(len(bad)) + ' modules' if bad else 'OK'}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
