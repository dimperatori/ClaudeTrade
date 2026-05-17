"""
notifications/alerts.py — Desktop & SMS Alert System

Sends alerts for critical trading events:
    - Stop loss hit
    - Daily loss warning thresholds crossed
    - EOD close triggered
    - Trade entry/exit confirmations

Supports:
    - macOS desktop notifications (via osascript)
    - SMS via Twilio (optional, if cfg.sms_enabled)

Usage:
    from notifications.alerts import AlertManager
    am = AlertManager()
    am.send("Stop hit on AAPL at $148.50", level="critical")
"""

import logging
import subprocess
from typing import Optional
from enum import Enum

from config import cfg

logger = logging.getLogger(__name__)


class AlertLevel(Enum):
    """Alert severity levels."""
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


class AlertManager:
    """Sends desktop and SMS notifications for trading events."""

    def __init__(self) -> None:
        """Initialize the alert manager."""
        self._twilio_client = None
        if cfg.sms_enabled:
            self._init_twilio()

    def _init_twilio(self) -> None:
        """Initialize the Twilio SMS client."""
        # TODO: Implement Twilio client initialization
        # from twilio.rest import Client  # pip install twilio
        # self._twilio_client = Client(cfg.twilio_account_sid, cfg.twilio_auth_token)
        pass

    def send(self, message: str, level: AlertLevel = AlertLevel.INFO) -> None:
        """
        Send an alert via configured channels.

        Args:
            message: Alert message text.
            level:   Severity level.
        """
        # TODO: Implement alert dispatch
        # 1. Always log the alert
        # 2. Desktop notification if cfg.notify_desktop
        # 3. SMS if cfg.sms_enabled and level is WARNING or CRITICAL
        logger.info(f"Alert [{level.value}]: {message}")
        pass

    def _send_desktop(self, title: str, message: str) -> None:
        """
        Send a macOS desktop notification via osascript.

        Args:
            title:   Notification title.
            message: Notification body.
        """
        # TODO: Implement macOS desktop notification
        # subprocess.run([
        #     "osascript", "-e",
        #     f'display notification "{message}" with title "{title}"'
        # ])
        pass

    def _send_sms(self, message: str) -> bool:
        """
        Send an SMS via Twilio.

        Args:
            message: SMS body text.

        Returns:
            True if SMS sent successfully.
        """
        # TODO: Implement Twilio SMS sending
        pass

    def alert_stop_hit(self, symbol: str, stop_price: float, pnl: float) -> None:
        """Send alert when a stop loss is hit."""
        # TODO: Implement stop hit alert
        pass

    def alert_daily_warning(self, level: str, daily_pnl: float) -> None:
        """Send alert when daily loss crosses a warning threshold."""
        # TODO: Implement daily warning alert
        pass

    def alert_eod_close(self, positions_closed: int, total_pnl: float) -> None:
        """Send alert when EOD close completes."""
        # TODO: Implement EOD close alert
        pass
