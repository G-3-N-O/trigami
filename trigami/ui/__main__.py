"""`python -m trigami.ui` starts the GUI server (same as `trigami gui`), through the licensing entry point."""

import sys

if __name__ == "__main__":
    from trigami.cli import entry
    sys.exit(entry(["gui", *sys.argv[1:]]))
