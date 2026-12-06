"""`trigami license ...`: the terminal side of Settings > About."""

from __future__ import annotations

import sys

from ..config import config_home
from .entitlement import pretty_date
from .manager import LicenseError, LicenseManager


def format_status(s: dict) -> list[str]:
    out = [f"Plan: {s['plan_title']}" + ("   [TEST MODE: a test key is trusted]" if s["test_mode"] else ""),
           s["message"], f"Trigami {s['version']} (build {s['build']}), released {pretty_date(s['release_date'])}",
           "Pro package: " + ("included" if s.get("pro_package") else "not included (built from the public source)"),
           "License check: " + ("on" if s.get("configured") else "off (no public key in this build)")]
    if s["updates_until"]:
        out.append(f"Updates until: {pretty_date(s['updates_until'])}")
    if s["valid_until"]:
        out.append(f"Active until: {pretty_date(s['valid_until'])}")
    if s["trial_ends"]:
        out.append(f"Trial ends: {pretty_date(s['trial_ends'])}")
    m = s["machines"]
    if m.get("limit"):
        out.append(f"PCs: {m['used']} of {m['limit']} in use")
        for pc in m.get("list", []):
            out.append(f"  {pc['id']}  {pc['name']}" + ("  (this PC)" if pc.get("this") else ""))
    if s["last_error"]:
        out.append(f"Last check problem: {s['last_error']}")
    if s["pro_on"]:
        out.append("Pro features on: " + ", ".join(s["feature_names"].get(f, f) for f in s["features"]))
    return out


def license_main(argv: list[str], manager: LicenseManager | None = None) -> int:
    mgr = manager or LicenseManager(config_home())
    sub = argv[0] if argv else "status"
    try:
        if sub == "status":
            snap = mgr.snapshot()
        elif sub == "activate":
            if len(argv) < 2:
                print("error: trigami license activate KEY", file=sys.stderr)
                return 2
            snap = mgr.activate(argv[1])
        elif sub == "trial":
            snap = mgr.start_trial()
        elif sub == "check":
            snap = mgr.refresh(force=True)
        elif sub == "deactivate":
            snap = mgr.deactivate(argv[1] if len(argv) > 1 else "")
        else:
            print("usage: trigami license [status | activate KEY | trial | check | deactivate [PC-ID]]", file=sys.stderr)
            return 2
    except LicenseError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print("\n".join(format_status(snap)))
    return 0
