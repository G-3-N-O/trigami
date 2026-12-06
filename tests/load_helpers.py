"""Build 69: helpers for tests that start real operating-system programs (PowerShell, Git bash).

On a heavily loaded Windows machine (the full suite on every core) the system sometimes fails to start such a program at all:
CreateProcess is refused with "Access is denied", or PowerShell / msys bash dies at start-up and prints nothing. That says nothing
about the code under test, so these helpers run the program again (up to a few times) until it produces the output the script
always ends with. A script that really is wrong still fails: it produces the wrong text every time, and the last attempt is the
one the test asserts on."""
import subprocess
import time


def run_until(cmd, done, *, attempts=5, pause=2.0, **kw):
    """subprocess.run(cmd, **kw), repeated while it cannot be started or `done(result)` is false; returns the last result.
    `done` only has to recognize "the script ran to its end" (its closing marker), never the expected values."""
    res = None
    for n in range(attempts):
        try:
            res = subprocess.run(cmd, **kw)
        except (OSError, subprocess.TimeoutExpired):
            if n == attempts - 1:
                raise
        else:
            if done(res):
                return res
        time.sleep(pause * (n + 1))
    return res


def text_of(res):
    """stdout of a result as text, whether it was run with text=True or not."""
    out = res.stdout
    return out.decode("utf-8", "replace") if isinstance(out, bytes) else (out or "")
