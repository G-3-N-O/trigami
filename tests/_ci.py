"""Timing limits are written for a developer machine. A shared CI runner (2 cores, many pytest workers) is several times slower, so
a limit that guards against a real slowdown (an old fixed tick, a backtracking pattern, an index that scans everything) is stretched
there. A real regression is still many times over the stretched limit."""
import os

SLOWDOWN = 3.0 if os.environ.get("CI") else 1.0
