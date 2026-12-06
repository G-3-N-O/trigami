"""What a person's license lets this build do. Pure logic: no files, no network, no clock of its own, so every
rule is tested with plain numbers. The core of Trigami never depends on this; only the Pro features ask.

Rules (docs/LICENSING.md):
* Pro is one plan: paid once, perpetual, all future updates included, up to 3 PCs. There are no renewals and no
  subscriptions. (A token that carries an `updates until` date still stops Pro in builds released after it; the
  server no longer issues such tokens.)
* Any license term other than "perpetual" (or a trial) is not trusted: Pro stays off.
* An activation token is trusted offline for `grace_days` after it was issued; the app asks the server again
  every `recheck_days`. Past the grace, Pro waits for one successful check. Nothing is ever deleted or locked out.
* A trial is a signed token with an end date, one per PC.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

from . import keys as _keys
from .token import KEY_PREFIX, TOKEN_PREFIX, TokenError, verify

DAY = 86400


def iso_date(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")


def pretty_date(iso: str) -> str:
    try:
        return datetime.strptime(iso, "%Y-%m-%d").strftime("%B %d, %Y").replace(" 0", " ")
    except (ValueError, TypeError):
        return str(iso or "")


@dataclass(frozen=True)
class Entitlement:
    status: str = "free"          # free | trial | trial_ended | active | needs_check | updates_ended | invalid | wrong_pc | revoked
    plan: str = "free"            # free | pro
    features: frozenset = field(default_factory=frozenset)
    message: str = ""
    updates_until: str = ""
    valid_until: str = ""
    trial_ends: str = ""
    days_left: int | None = None
    last_check: float = 0.0
    test_mode: bool = False
    can_trial: bool = True

    def allows(self, feature: str) -> bool:
        return feature in self.features

    @property
    def pro_on(self) -> bool:
        return bool(self.features)


FREE_MESSAGE = ("Free works on all your computers. Pro adds your phone, full browsing, the admin helper and model catalog updates. "
                "$49 once, all updates, up to 3 PCs.")
PRO_MESSAGE = "Pro. Thank you. All updates included, up to 3 PCs."


def evaluate(state: dict, *, now: float, release_date: str, machine_id: str, license_keys: list | None = None,
             test_mode: bool = False) -> Entitlement:
    """The entitlement for a saved state (see state.py for its shape)."""
    token_text = state.get("token") or ""
    last_check = float(state.get("last_check") or 0)
    can_trial = not state.get("trial_used")
    base = dict(last_check=last_check, test_mode=test_mode, can_trial=can_trial)
    if not token_text:
        msg = state.get("notice") or FREE_MESSAGE
        return Entitlement(status="revoked" if state.get("revoked") else "free", message=msg, **base)
    try:
        if license_keys is None:
            license_keys, test_mode = _keys.license_keys()
            base["test_mode"] = test_mode
        tok = verify(token_text, TOKEN_PREFIX, license_keys)
    except TokenError:
        return Entitlement(status="invalid", message=(
            "The saved license could not be verified, so Pro is off. The free core is unaffected. "
            "Enter your key again in Settings, License."), **base)
    if tok.get("test") and not _keys.test_keys_allowed():  # from a Stripe test-mode purchase: QA builds only
        return Entitlement(status="invalid", message=(
            "This license came from a test purchase and works only in test builds, so Pro is off. The free core is "
            "unaffected."), **base)
    if tok.get("mid") != machine_id:
        return Entitlement(status="wrong_pc", message=(
            "This license was activated on a different PC. Activate it here from Settings, License; "
            "it uses one of your PC slots."), **base)
    issued = float(tok.get("iat") or 0)
    grace_days = int(_keys.plans()["grace_days"])
    # A clock set backwards does not stretch the grace (seen never falls below the latest time we saw). A clock that
    # was once set far forward must not lock Pro out for good either, so the remembered time is capped just past
    # the end of the grace: any forward jump lands on "needs a check", and one successful check clears it.
    remembered = min(float(state.get("last_seen") or 0), issued + (grace_days + 1) * DAY)
    seen = max(now, remembered)
    plan = "pro"  # the only paid plan; the features come from the plan table, never from the token
    feats = _keys.plan_features(plan)
    if tok.get("kind") == "trial":
        end = float(tok.get("exp") or 0)
        left = int((end - seen) // DAY) + 1 if end > seen else 0
        if end <= seen:
            return Entitlement(status="trial_ended", trial_ends=iso_date(end), can_trial=False, last_check=last_check,
                               test_mode=test_mode, message=(
                "Your Pro trial has ended. The free core keeps working and nothing was removed. "
                "Buy Pro to keep the Pro features."))
        return Entitlement(status="trial", plan="pro", features=feats, trial_ends=iso_date(end), days_left=left,
                           can_trial=False, last_check=last_check, test_mode=test_mode,
                           message=f"Your free Pro trial has {left} day{'s' if left != 1 else ''} left.")
    uu = str(tok.get("uu") or "")
    common = dict(plan=plan, updates_until=uu, valid_until="", last_check=last_check, test_mode=test_mode,
                  can_trial=False)
    if tok.get("kind") != "license" or tok.get("term") != "perpetual":
        return Entitlement(status="invalid", message=(
            "The saved license is not a Trigami Pro license this version understands, so Pro is off. The free core is "
            "unaffected. Enter your key again in Settings, License."), **base)
    if uu and release_date > uu:
        return Entitlement(status="updates_ended", message=(
            f"This license covered versions released until {pretty_date(uu)}, and this version was released on "
            f"{pretty_date(release_date)}, so Pro is off in this version. Your older version keeps working. "
            "Contact support to move the license to all-updates Pro."), **common)
    if seen > issued + grace_days * DAY:
        days = int((seen - issued) // DAY)
        return Entitlement(status="needs_check", message=(
            f"Trigami has not been able to check your license for {days} days. Connect to the internet and press "
            "Check now to turn Pro back on. The free core keeps working."), **common)
    return Entitlement(status="active", features=feats, message=PRO_MESSAGE, **common)


def recheck_due(state: dict, now: float) -> bool:
    days = int(_keys.plans()["recheck_days"])
    return bool(state.get("token")) and now - float(state.get("last_check") or 0) > days * DAY


def now() -> float:
    return time.time()
