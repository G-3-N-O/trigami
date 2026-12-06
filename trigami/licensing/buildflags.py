"""Build-time switches. Edited only by the packaging step.

ALLOW_TEST_KEYS must be False in the repo and in every release build. A QA build is made with
`packaging/build.py --qa-test-keys`, which sets it to True for the length of that build only. While it is False,
the test environment variables (TRIGAMI_LICENSE_TEST_PUBKEY, TRIGAMI_LICENSE_API_BASE, TRIGAMI_EXT_TEST_PUBKEY)
are ignored, so nobody can make a shipped copy trust their own key by setting a variable.
"""

ALLOW_TEST_KEYS = False
