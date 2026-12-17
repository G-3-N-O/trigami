"""Build 67 (1.12.2), rewritten in build 73 (1.14.1): the ONE place that decides whether a request may do something that is "for this
computer's own screen".

Two facts per request are set by the server (ui/server.py, ui/console_link.py):

  * `console_link.request_is_remote()`: the physical truth. True unless the request came from a browser on this computer.
  * `console_link.request_on_home_network()`: True only when the token was good AND the peer is a device on this computer's own
    private network with no proxy in between (`console_link.peer_on_home_network`).

Build 73 rule (docs/designs/TRUST_HOME_NETWORK_DESIGN_1.12.2.md, "1.14.1 change"): an action is allowed when the request is physically local,
OR when the switch "Trust devices on my home network" is on (`home_trust.get`) and the request is on the home network, EXCEPT the
names in `STRICT_ALWAYS` (a short list that stays at this computer's own screen whatever the switch says) and, on a GET or HEAD, every
name that is not in `HOME_READS` (home trust is for acts; a read is answered to a home device only where this file says so).

Names. A call site passes either a bare name or, through its module's `_local_only` wrapper, a name made by `strict(module, what)`
(`module:what`). Matching is exact: no prefix, no pattern. A name that is not in `STRICT_ALWAYS` is allowed from home, so a typo in a
new entry would fail OPEN: a test pins the exact set and that every entry is emitted by a real call site.

Unnamed helpers stay physical: `physically_remote` is what `remote_api._is_remote_request`, `wisdom_api._is_local` and
`skills_api._is_local` mean. Typed lessons and skills from a home device are still saved waiting.
"""

from __future__ import annotations

from . import console_link
from .store import ApiError

# What stays at this computer's own screen even with the switch on. Key: the exact name the call site produces. Value: one plain
# phrase saying what it is (the refusal adds why it stays here). Eight groups: (1) anything that loosens home trust itself, (2) the admin
# helper, (3) showing saved secrets, (4) enabling access from outside the home network, (5) redirecting a saved secret to a new address
# (added after the build 73 security review; each is required only when the request makes that change), (6) anything that widens the use of saved logins, (7) installing a Trigami update (build 83), (8) turning Braveheart on and changing its restriction lines (build 84).
# A test pins this dict to the exact expected set.
STRICT_ALWAYS: dict[str, str] = {
    # 1. home trust itself
    "mcp:home_trust_on": "Turning on trust for devices on your home network stays at {name}'s own screen, so a device on the network can never grant itself that trust.",
    "mcp:tripwire_approve": "Accepting a change the tamper check found stays at {name}'s own screen, because that record also protects the home-network switch.",
    "mcp:tripwire_delete": "Deleting an item the tamper check found stays at {name}'s own screen, because that record also protects the home-network switch.",
    "mcp:tripwire_trust": "Resetting the tamper-check record stays at {name}'s own screen, because it also protects the home-network switch.",
    # 2. the admin helper
    "adminhelper:admin_helper": "Installing or removing the admin helper stays at {name}'s own screen, because Windows shows its administrator prompt there.",
    # 3. saved secrets in clear
    "mcp:notify_settings_view": "Showing the private alert address stays at {name}'s own screen, because it works like a password for your alerts.",
    # 4. access from outside the home network
    "remote:setting": "Allowing more remote reach stays at {name}'s own screen, so a device on the network can never open the door to outside access.",
    "remote:setup": "Setting up a remote machine stays at {name}'s own screen, because it decides who can reach this computer from outside.",
    "remote:host": "Changing a remote machine's address stays at {name}'s own screen, because it decides who can reach this computer from outside.",
    "remote:trust": "Trusting a remote machine stays at {name}'s own screen, because it decides who can reach this computer from outside.",
    "remote:enable": "Turning a remote machine on stays at {name}'s own screen, because it decides who can reach this computer from outside.",
    "remote:password": "Saving a remote machine's password stays at {name}'s own screen, because it decides who can reach this computer from outside.",
    "remote:scratch_remove": "Cleaning up a remote machine stays at {name}'s own screen, because remote machines are outside the home network.",
    "mcp:wisdom_remote_setting": "Letting devices outside your home network approve lessons stays at {name}'s own screen, so a device on the network can never open the door to outside access.",
    "mcp:phone_token": "Saving the phone bot's token stays at {name}'s own screen, because whoever holds the bot can send approvals from outside your home network.",
    "mcp:phone_on": "Turning the phone link on stays at {name}'s own screen, because it opens a way in from outside your home network.",
    "mcp:phone_pair_start": "Pairing a phone stays at {name}'s own screen, because a paired phone can reach this computer from outside your home network.",
    "telegram:intake_on": "Turning on tasks from Telegram stays at {name}'s own screen, because it lets messages from outside your home network start work on this computer.",
    # 5. redirecting a saved secret (changing where something already saved is sent)
    "mcp:notify_email_redirect": "Changing the email server or sign-in name while a password is saved stays at {name}'s own screen, because it would send that saved password to a different server.",
    "mcp:model_key_redirect": "Pointing a model that uses a saved key at a new address stays at {name}'s own screen, because it would send that key to a different server.",
    "mcp:server_secret_redirect": "Changing where a tool server connects or what it runs while it has saved secrets stays at {name}'s own screen, because it would hand those secrets to something else.",
    # 6. saved logins: anything that widens their use
    "vault:switch_on": "Turning saved logins on stays at {name}'s own screen, so a device on the network can never open the vault.",
    "vault:switches_on": "Turning on a wider saved-login setting stays at {name}'s own screen, because it lets more places and runs use your saved passwords.",
    "vault:unlock_all": "Turning on every wider saved-login setting stays at {name}'s own screen, because it lets more places and runs use your saved passwords.",
    "vault:level_raise": "Letting a saved login be used with less asking stays at {name}'s own screen, because a device on the network must never widen how a password is used.",
    "vault:delete_all": "Deleting every saved login stays at {name}'s own screen, so a device on the network can never wipe them all.",
    # 7. build 83: installing a new version of Trigami itself
    "update:install": "Installing an update stays at {name}'s own screen, because it replaces the program that runs on this computer.",
    # 8. build 84: Braveheart and its restriction lines (what Braveheart keeps asking about, and what it keeps protected)
    "braveheart:windows_admin": "Changing Windows administrator access stays at {name}'s own screen.",
    "braveheart:on": "Turning Braveheart on stays at {name}'s own screen, because it lets Trigami act without asking.",
    "braveheart:lines": "Changing what Braveheart still asks about or protects stays at {name}'s own screen, because a device on the network must never loosen it.",
}

# The reads a home device may be answered on a GET or HEAD (never an act). This is the full list. Pure reads in none of the four groups above whose page
# would otherwise stay empty on another device; nothing here returns a secret. Exact names, like everything in this file.
HOME_READS = frozenset({
    "plugin.shelf_api:GET /api/shelf", "plugin.shelf_api:GET /api/shelf/search",
    "plugin.office_api:GET /api/office/trusted", "office:list",
    "plugin.graph_api:GET /api/graph/status", "graph:status",
    "plugin.desktop_api:GET /api/desktop/status", "desktop:status",
    "plugin.vault_api:GET /api/vault/status", "vault:status", "plugin.vault_api:GET /api/vault/entries", "vault:list",
    "plugin.vault_api:GET /api/vault/activity", "vault:activity",
    "plugin.projectfiles_api:GET /api/projectfiles/list", "plugin.projectfiles_api:GET /api/projectfiles/settings",
    "plugin.catalog_api:GET /api/catalog/state",
    "plugin.help_api:GET /api/help/settings",
    "plugin.undo_api:GET /api/undo/last", "plugin.undo_api:GET /api/undo/changes",
    "plugin.diag_api:GET /api/diag/state",
    "plugin.telegram_api:GET /api/telegram/intake",
    "plugin.projects_api:GET /api/folder-dialog/timing",
    "mcp:eyes_windows", "mcp:chatgpt_models",
    "schedule:list", "autostart:status",  # asked through shows_local (which ignores this list); named here so this stays the full list of home reads
})


def strict(module: str, what: str) -> str:
    """The decision name for a call site: module-qualified (`module:what`)."""
    return f"{module}:{what}"


def _bare(what: str) -> str:
    return what.split(":", 1)[-1]


def physically_remote(app) -> bool:
    """True when this request did not come from a browser on this computer. Outside a request the bind address decides."""
    from .server import is_loopback_host
    remote = console_link.request_is_remote()
    if remote is None:
        remote = not is_loopback_host(getattr(app, "bind_host", "127.0.0.1"))
    return bool(remote)


def switch_on(app) -> bool:
    """The switch "Trust devices on my home network" (signed, tripwire-checked; any doubt reads off)."""
    try:
        from .. import home_trust
        return home_trust.get(app.home)
    except Exception:
        return False


def on_home(app) -> bool:
    """For pages only: this request is from another device that counts as home right now (the switch is on and the server saw a home
    peer). It authorizes nothing by itself."""
    return physically_remote(app) and console_link.request_on_home_network() and switch_on(app)


def _home_allows(app, what: str, *, enforce: bool) -> bool:
    if what in STRICT_ALWAYS:
        return False  # first, so `shows_local` reports these as "not here" too
    if enforce and what not in HOME_READS and console_link.request_method() in ("GET", "HEAD"):
        return False  # home trust is for acts; a read is answered only where HOME_READS says so (GET is cookie-only auth)
    return console_link.request_on_home_network() and switch_on(app)


def acts_as_local(app, what: str) -> bool:
    """True when this request may do `what` as if it sat at this computer: it is on this computer's screen, or it is from the home
    network with the switch on and `what` is not in STRICT_ALWAYS (and, on a GET or HEAD, is in HOME_READS)."""
    return (not physically_remote(app)) or _home_allows(app, what, enforce=True)


def shows_local(app, what: str) -> bool:
    """For what a page is told ("remote": false, "can approve here"): the same answer as `acts_as_local`, but also on a GET. It
    never authorizes anything; the route that acts calls `acts_as_local` or `require_local` itself. A STRICT_ALWAYS name is False."""
    return (not physically_remote(app)) or _home_allows(app, what, enforce=False)


def via(app, what: str) -> str:
    """"screen" (this computer's own window), "home" (the home network, switch on, not a STRICT_ALWAYS name) or "remote"."""
    if not physically_remote(app):
        return "screen"
    return "home" if _home_allows(app, what, enforce=True) else "remote"


def _default_audit(app, what: str, args: dict, *, verdict: str = "deny", reason: str = "") -> None:
    try:
        from ..audit import AuditLog
        from ..config import audit_log_path
        AuditLog(audit_log_path(app.home)).record(f"local_only_{what}", args or {}, verdict=verdict, auto_allowed=False, confirmed=False, reason=reason)
    except Exception:
        pass


def require_local(app, what: str, args: dict | None = None, *, audit=None) -> str:
    """Raise `ApiError(403)` unless `acts_as_local(app, what)`. A refusal is audited (`audit(app, name, args, verdict="deny",
    reason=...)`, the calling module's own audit writer, with the name the user already sees) and says how the request was seen
    (`via`). Returns the way it was allowed, "screen" or "home", so the caller can put it in its own audit line."""
    how = via(app, what)
    if how != "remote":
        return how
    from . import localonly
    reason = f"refused over a remote GUI (via {how})"
    (audit or _default_audit)(app, _bare(what), args or {}, verdict="deny", reason=reason)
    raise ApiError(403, localonly.refusal_message(app, what))
