"""Made-up logins for the practice sign-in site. They belong to no real account; their only use is tests/practice_site/server.py."""
from __future__ import annotations

USERNAME = "practice-user"
PASSWORD = "Correct-Horse-Practice-7731"
TOTP_SEED = "JBSWY3DPEHPK3PXP"  # the RFC test key, not a real account's

# Every host the practice site answers to. All are made-up names with a public-looking suffix, so vault.normalize_origin takes them.
REAL_HOST = "login.trigami-practice.net"
LOOKALIKE_TYPO = "trigami-practlce.net"
LOOKALIKE_SUFFIX = "login.trigami-practice.net.evil-practice.net"
FRAME_HOST = "frames.other-practice.net"
COLLECT_HOST = "collect.other-practice.net"
HTTP_HOST = "plain.trigami-practice.net"  # served over plain http (one port cannot speak both http and https, so it has its own name)

HTTPS_HOSTS = (REAL_HOST, LOOKALIKE_TYPO, LOOKALIKE_SUFFIX, FRAME_HOST, COLLECT_HOST)
ALL_HOSTS = HTTPS_HOSTS + (HTTP_HOST,)
REAL_ORIGIN = "https://" + REAL_HOST
