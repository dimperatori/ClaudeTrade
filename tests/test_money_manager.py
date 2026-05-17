"""
tests/test_money_manager.py — Tests for trading/money_manager.py

Validates:
    - Position sizing respects cfg limits
    - Dynamic stop logic (initial → breakeven → trailing)
    - Daily P&L tracking and warning levels
    - Trade validation catches violations
"""

import pytest
from trading.money_manager import (
    MoneyManager, TradePosition, DailyPnL,
    StopType, WarningLevel,
)
from config import cfg


class TestPositionSizing:
    """Tests for position calculation and validation."""

    def test_calculate_position_basic(self) -> None:
        """Should return valid position size."""
        # TODO: Implement test
        pass

    def test_validate_trade_within_limits(self) -> None:
        """Valid trade should pass validation."""
        # TODO: Implement test
        pass

    def test_validate_trade_exceeds_risk(self) -> None:
        """Trade exceeding max_loss_per_trade should fail."""
        # TODO: Implement test
        pass

    def test_validate_trade_exceeds_position_size(self) -> None:
        """Trade exceeding max_position_usd should fail."""
        # TODO: Implement test
        pass

    def test_validate_trade_max_positions(self) -> None:
        """Should reject when at cfg.max_positions limit."""
        # TODO: Implement test
        pass


class TestDynamicStops:
    """Tests for dynamic stop management."""

    def test_initial_stop_set(self) -> None:
        """Initial stop should limit loss to cfg.max_loss_per_trade."""
        # TODO: Implement test
        pass

    def test_breakeven_stop_triggered(self) -> None:
        """Stop should move to entry when gain >= breakeven threshold."""
        # TODO: Implement test
        pass

    def test_trailing_stop_triggered(self) -> None:
        """Stop should trail at 50% of gain when gain >= trailing threshold."""
        # TODO: Implement test
        pass

    def test_stop_never_moves_down(self) -> None:
        """Stop should only move up, never down."""
        # TODO: Implement test
        pass


class TestDailyPnL:
    """Tests for daily P&L tracking."""

    def test_record_winning_trade(self) -> None:
        """Recording a winner should increase realized P&L."""
        # TODO: Implement test
        pass

    def test_record_losing_trade(self) -> None:
        """Recording a loser should decrease realized P&L."""
        # TODO: Implement test
        pass

    def test_warning_level_yellow(self) -> None:
        """Yellow warning at -cfg.warn_yellow_usd."""
        # TODO: Implement test
        pass

    def test_warning_level_red(self) -> None:
        """Red warning at -cfg.warn_red_usd."""
        # TODO: Implement test
        pass

    def test_daily_reset(self) -> None:
        """Daily reset should clear all tracking."""
        # TODO: Implement test
        pass
