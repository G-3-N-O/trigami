"""Notifications: in-app notices plus web push, ntfy and email (Telegram keeps its own path). See notifier.py."""

from .notifier import Notifier  # noqa: F401
from .webpush import NotifyError  # noqa: F401
