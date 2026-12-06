"""Clip (build 46): a shortcut that lets the user drag a rectangle on the screen, type a question and send the
cropped picture to the current chat; plus sending the last Snipping Tool clip from the clipboard.

Windows only for now. On Mac and Linux this package imports fine and `availability()` says why Clip is off;
nothing is registered, captured or drawn there. The package receives one key combination and sends no input."""

from .config import ClipConfig
from .hotkeys import DEFAULT_HOTKEY, parse_hotkey
from .service import ClipHooks, ClipService, availability

__all__ = ["ClipConfig", "ClipHooks", "ClipService", "DEFAULT_HOTKEY", "availability", "parse_hotkey"]
