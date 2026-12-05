"""Notifications package: Telegram, Email, and deduplicated alert dispatching."""

from myrentmonitor.notifications.dispatcher import (
    dispatch_alerts,
    matches_search_profile,
)
from myrentmonitor.notifications.email_notifier import format_email_html, send_email
from myrentmonitor.notifications.telegram import (
    format_telegram_message,
    send_telegram_message,
)

__all__ = [
    "dispatch_alerts",
    "format_email_html",
    "format_telegram_message",
    "matches_search_profile",
    "send_email",
    "send_telegram_message",
]
