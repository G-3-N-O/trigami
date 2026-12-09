"""The product's names in ONE place.

"Trigami" is the decided product name ("steadyhand" was the code name); "rig" is still a
working title that may change before release.
Everything user-visible that names the product, the rig concept or the data
directory reads it from here (the CLI banner and --version, About, the data-dir
lookup, the protected-path needles), so a rename is a change to this file plus
the package folder, not a hunt through the code.

Plain constants and tiny functions only: no imports from the rest of the
package, so every module can import this one without cycles, and it bundles
into the single executable (ARCHITECTURE 1.10).
"""

from __future__ import annotations

PRODUCT_NAME = "Trigami"
PRODUCT_TAGLINE = "The safe-by-default harness that helps local models finish the job."

# Build number, shown in About next to the version (CLI --about, GUI Settings > About).
# Bump it for every build that is handed out; nothing reads git at run time.
BUILD = "106"

# The date this build was made (YYYY-MM-DD). A Pro license with "updates until" before this date does not turn
# Pro on in this build (licensing/entitlement.py). Set it for every build that is handed out.
RELEASE_DATE = "2026-12-08"

# "Rig" is what the My rig screen and the Rig Score call a model plus an engine
# plus the harness (ARCHITECTURE 1.15, 1.16).
RIG_TERM = "rig"
RIG_TERM_TITLE = "Rig"
RIG_SCREEN_TITLE = "My " + RIG_TERM  # the screen that shows the model, engine and harness together
SCORE_NAME = RIG_TERM_TITLE + " Score"
SCORE_VERSION_LABEL = "Score v2 (public suite)"  # the public suite; the hidden, signed, rotating suite is a later version
SCORE_VERSION_V1_LABEL = "Score v1 (sample suite)"  # old results stay readable in history but are never compared with v2

# Per-user data directory (a folder under the user's home) and the environment
# variable that overrides its location.
DATA_DIR_NAME = ".trigami"
HOME_ENV_VAR = "TRIGAMI_HOME"

# Calibration results (tool-reliability probe) live in the data directory, which the
# guard already protects, under this file name.
CALIBRATION_FILE = "calibration.json"

# Substrings that make a shell command mention the harness's own data (lower case).
PROTECTED_NEEDLES = (DATA_DIR_NAME.lower(), HOME_ENV_VAR.lower())


def version_line(version: str) -> str:
    """What --version prints."""
    return f"{PRODUCT_NAME} {version} (build {BUILD})"


def banner_title(version: str) -> str:
    """First line of the start-up banner."""
    return f"{PRODUCT_NAME} {version}"


def about_lines(version: str, build: str = "") -> list[str]:
    """The About text: name, version (and build number when there is one), tagline."""
    head = f"{PRODUCT_NAME} {version}" + (f" (build {build})" if build else "")
    return [head, PRODUCT_TAGLINE]
