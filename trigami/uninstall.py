"""What the Windows uninstaller asks the program to clean up before it deletes the exe (ARCHITECTURE 1.14).

`trigami.exe --internal-uninstall-cleanup` calls `run_cleanup`. Each step is a small function that must
never raise and returns a one-line note. To add a step (for example removing the sandbox network block), write the function and append it to `CLEANUP_STEPS`; the installer
needs no change. The user's settings folder is NOT touched here: the installer's "remove my settings"
choice deletes it separately.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Callable


def revoke_sandbox_grants(home: Path) -> str:
    """Remove every folder permission entry the command sandbox added (sandbox.revoke)."""
    if sys.platform != "win32":
        return "sandbox grants: not applicable on this system"
    from . import sandbox
    count = sandbox.revoke(home)
    return f"sandbox grants: {count} path(s) restored"


def remove_network_block(home: Path) -> str:
    """Remove the Windows Filtering Platform filters of the sandbox network switch (sandbox_net.py). They
    outlive the program, and removing them needs administrator rights, so this asks once (one UAC prompt)
    and only when the filters are present."""
    if sys.platform != "win32":
        return "network block: not applicable on this system"
    from . import sandbox_net, uacwatch
    if uacwatch.running_elevated():  # build 126: the remembered "start as administrator" answer goes too, with no prompt
        from .ui import windows_admin
        windows_admin.forget_all_of_this_user()
    if sandbox_net.installed() is not True:
        return "network block: not installed"
    ok, msg = sandbox_net.run_elevated("uninstall")  # removes the block and, being elevated, that answer
    return "network block: removed" if ok else f"network block: NOT removed ({msg}); turn it off in Settings first"


def remove_admin_helper(home: Path, deps=None) -> str:
    """Remove the optional admin helper service (build 38a, item 4d) when it is installed: it is a SYSTEM service that must
    not outlive Trigami. Removing it needs administrator rights, so this asks once (one Windows prompt), and only when the
    helper is there. `deps` is for tests (adminhelper.Deps)."""
    if sys.platform != "win32" and deps is None:
        return "admin helper: not applicable on this system"
    from . import adminhelper
    st = adminhelper.status(deps)
    if not st.registered:  # no service (or Windows could not be asked): never raise a prompt for nothing
        return "admin helper: not installed"
    ok, msg = adminhelper.remove(deps)
    return "admin helper: removed" if ok else f"admin helper: NOT removed ({msg}); remove it in Settings first"


def remove_saved_logins(home: Path) -> str:
    """Build 69 (V-S6): remove every saved login (the `Trigami vault` records) from Windows Credential Manager, unless the uninstaller
    was told `--keep-saved-logins`. Upgrades never run this. Only the vault's own records are touched, never any other saved password."""
    if "--keep-saved-logins" in sys.argv[1:]:
        return "saved logins: kept"
    from .providers import keystore
    if not keystore.vault_available():
        return "saved logins: none (no secure store)"
    from . import vault
    count, ok = vault.delete_all()
    return f"saved logins: {count} removed" if ok else f"saved logins: NOT all removed ({count} removed); delete them in Settings first"


CLEANUP_STEPS: list[Callable[[Path], str]] = [revoke_sandbox_grants, remove_network_block, remove_admin_helper, remove_saved_logins]


def run_cleanup(home: Path) -> list[str]:
    notes: list[str] = []
    for step in CLEANUP_STEPS:
        try:
            notes.append(step(home))
        except Exception as exc:  # an uninstall must finish even when one step fails
            notes.append(f"{step.__name__}: skipped ({type(exc).__name__})")
    return notes
