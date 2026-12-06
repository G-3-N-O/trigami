"""Eyes: a live, opt-in screen watcher that coaches and never acts (ARCHITECTURE 1.28)."""

from .capture import Target, availability, make_capturer
from .privacy import DenyList, WindowInfo
from .watcher import Eyes, EyesError, Settings

__all__ = ["DenyList", "Eyes", "EyesError", "Settings", "Target", "WindowInfo", "availability", "make_capturer"]
