"""SSH_ASKPASS helper: prints one host's stored password for exactly one ssh run.

The parent (ssh.Transport) stores a random one-time nonce in the OS secret store, naming the host,
and puts only the nonce in this process's environment. This helper looks the nonce up, deletes it
first (so it works once, and running this file by hand later prints nothing), then prints that
host's password. The password is never on a command line or in an environment variable.

The server's prompt text is never passed to this helper (the shim drops it, so a hostile server cannot
inject shell syntax through a prompt) and password sign-in is the only method ssh is allowed to use in
this mode, so the one answer is always for the password prompt."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv if argv is None else argv
    # The prompt text (argv) comes from the remote server and is deliberately ignored: the launcher shim
    # does not pass it on, and a one-time nonce is the only thing that lets this helper answer.
    nonce = os.environ.get("TRIGAMI_ASKPASS_NONCE", "")
    home = os.environ.get("TRIGAMI_HOME", "")
    if not nonce or not home:
        return 1
    # Run from a file path: put the package's parent on the path (isolated mode adds nothing).
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    try:
        from trigami.remote.secrets import open_secrets
        store = open_secrets(Path(home), os.environ.get("TRIGAMI_ASKPASS_STORE", ""))
        host = store.get(f"remote:askpass:{nonce}")
        store.delete(f"remote:askpass:{nonce}")
        if not host:
            return 1
        password = store.get(f"remote:password:{host}")
    except Exception:
        return 1
    if not password:
        return 1
    sys.stdout.write(password + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
