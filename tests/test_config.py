"""
tests/test_config.py — Tests for config.py

Validates that:
    - Config loads correctly from .env
    - Derived values are computed properly
    - Position sizer works with edge cases
    - Validation catches invalid inputs
"""

import pytest
from config import cfg, TradingConfig


class TestTradingConfig:
    """Tests for the TradingConfig dataclass."""

    def test_budget_loaded(self) -> None:
        """Budget should be loaded from TRADING_BUDGET env var."""
        # TODO: Implement test
        assert cfg.budget > 0

    def test_max_loss_per_trade_derived(self) -> None:
        """max_loss_per_trade should be budget * max_risk_pct."""
        # TODO: Implement test
        expected = cfg.budget * cfg.max_risk_pct
        assert cfg.max_loss_per_trade == round(expected, 2)

    def test_max_position_usd_derived(self) -> None:
        """max_position_usd should be budget * max_position_pct."""
        # TODO: Implement test
        expected = cfg.budget * cfg.max_position_pct
        assert cfg.max_position_usd == round(expected, 2)

    def test_warning_thresholds(self) -> None:
        """Warning levels should be correctly derived from budget."""
        # TODO: Implement test
        assert cfg.warn_yellow_usd < cfg.warn_orange_usd < cfg.warn_red_usd

    def test_sandbox_default(self) -> None:
        """Default environment should be sandbox."""
        # TODO: Implement test
        pass

    def test_position_sizer_basic(self) -> None:
        """Position sizer should calculate correct shares."""
        # TODO: Implement test
        # pos = cfg.position_size(entry_price=5.00, stop_price=4.60)
        # assert pos['shares'] > 0
        # assert pos['actual_risk'] <= cfg.max_loss_per_trade
        pass

    def test_position_sizer_capped(self) -> None:
        """Position sizer should cap at max_position_usd."""
        # TODO: Implement test — use tight stop to trigger cap
        pass

    def test_position_sizer_zero_risk(self) -> None:
        """Position sizer should reject entry == stop."""
        # TODO: Implement test
        # with pytest.raises(ValueError):
        #     cfg.position_size(entry_price=5.00, stop_price=5.00)
        pass

    def test_summary_output(self) -> None:
        """Summary should return a non-empty string."""
        # TODO: Implement test
        assert len(cfg.summary()) > 0
