"""Entry point the packagers compile into trigami.exe (same as `python -m trigami`)."""
import sys

from trigami.cli import entry

if __name__ == "__main__":
    sys.exit(entry())
