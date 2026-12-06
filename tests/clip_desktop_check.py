"""Real-desktop check for Clip (a script, not a unittest). Run it in a signed-in Windows desktop session
(for example a Windows test PC) from the repo root:

    python -m tests.clip_desktop_check [Hotkey] [seconds]

It turns Clip on with a temporary config folder, registers the hotkey (default Win+Alt+S), and waits (default 120
seconds). Press the hotkey, drag a rectangle, type a question, press Enter: it prints the picture size and the
question instead of sending anything. Pass "clipboard" as the hotkey to read the clipboard picture instead
(copy a Snipping Tool clip first). Nothing is saved; the temporary folder is removed at the end."""

import sys
import tempfile
import time
from pathlib import Path

from trigami.clip import ClipHooks, ClipService, availability


def main() -> int:
    arg = sys.argv[1] if len(sys.argv) > 1 else "Win+Alt+S"
    wait = float(sys.argv[2]) if len(sys.argv) > 2 else 120.0
    ok, why = availability()
    print("available:", ok, why)
    if not ok:
        return 1

    def deliver(png: bytes, question: str) -> None:
        w, h = int.from_bytes(png[16:20], "big"), int.from_bytes(png[20:24], "big")
        print(f"DELIVER: {w}x{h} PNG, {len(png)} bytes, question={question!r}", flush=True)

    with tempfile.TemporaryDirectory() as d:
        svc = ClipService(ClipHooks(deliver=deliver, home=Path(d), notify=lambda m: print("NOTE:", m, flush=True)))
        if arg.lower() == "clipboard":
            print(svc.send_last_clipboard())
            time.sleep(wait)
            svc.stop()
            return 0
        print(svc.configure(enabled=True, hotkey=arg))
        print(f"Press {arg} now. Waiting {wait:.0f} seconds...", flush=True)
        try:
            time.sleep(wait)
        except KeyboardInterrupt:
            pass
        svc.stop()
        print("stopped:", svc.status())
    return 0


if __name__ == "__main__":
    sys.exit(main())
