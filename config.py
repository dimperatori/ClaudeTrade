"""
config.py
Central configuration module for the trading app.
Loads all settings from environment variables with validation.
All other modules import from here — never read env vars directly.

Usage:
    from config import cfg
    print(cfg.budget)              # 8000.0
    print(cfg.max_loss_per_trade)  # 80.0  (derived)
    print(cfg.max_position_usd)    # 2000.0 (derived)
"""

import os
from dataclasses import dataclass, field
from pathlib import Path
from dotenv import load_dotenv

# Load .env file from project root (works in PyCharm and terminal)
_env_path = Path(__file__).parent / ".env"
if _env_path.exists():
    load_dotenv(_env_path)
else:
    # Try current working directory as fallback
    load_dotenv()


# ── Helpers ───────────────────────────────────────────────────────────────────

def _get(key: str, default=None, required=False) -> str:
    val = os.getenv(key, default)
    if required and not val:
        raise EnvironmentError(
            f"Required environment variable '{key}' is not set.\n"
            f"Copy .env.example to .env and fill in your values."
        )
    return val

def _float(key: str, default: float, min_val=None, max_val=None) -> float:
    try:
        val = float(_get(key, str(default)))
    except (TypeError, ValueError):
        raise ValueError(f"Environment variable '{key}' must be a number (got: {_get(key)})")
    if min_val is not None and val < min_val:
        raise ValueError(f"'{key}' must be >= {min_val} (got: {val})")
    if max_val is not None and val > max_val:
        raise ValueError(f"'{key}' must be <= {max_val} (got: {val})")
    return val

def _int(key: str, default: int, min_val=None) -> int:
    try:
        val = int(_get(key, str(default)))
    except (TypeError, ValueError):
        raise ValueError(f"Environment variable '{key}' must be an integer (got: {_get(key)})")
    if min_val is not None and val < min_val:
        raise ValueError(f"'{key}' must be >= {min_val} (got: {val})")
    return val

def _bool(key: str, default: bool) -> bool:
    val = _get(key, str(default)).lower()
    if val in ("true", "1", "yes"):  return True
    if val in ("false", "0", "no"):  return False
    raise ValueError(f"Environment variable '{key}' must be true/false (got: {val})")


# ── Config Dataclass ──────────────────────────────────────────────────────────

@dataclass
class TradingConfig:
    """
    Single source of truth for all app settings.
    All values are validated on load. Derived values are computed automatically.
    """

    # ── API Keys ──────────────────────────────────────────────
    anthropic_api_key:      str = field(default_factory=lambda: _get("ANTHROPIC_API_KEY", required=True))
    etrade_consumer_key:    str = field(default_factory=lambda: _get("ETRADE_CONSUMER_KEY", required=True))
    etrade_consumer_secret: str = field(default_factory=lambda: _get("ETRADE_CONSUMER_SECRET", required=True))
    etrade_account_id:      str = field(default_factory=lambda: _get("ETRADE_ACCOUNT_ID", required=True))
    etrade_env:             str = field(default_factory=lambda: _get("ETRADE_ENV", "sandbox"))

    # ── Budget & Risk (raw from env) ──────────────────────────
    budget:                 float = field(default_factory=lambda: _float("TRADING_BUDGET", 8000.0, min_val=100.0))
    max_risk_pct:           float = field(default_factory=lambda: _float("MAX_RISK_PER_TRADE", 0.01, min_val=0.001, max_val=0.10))
    max_position_pct:       float = field(default_factory=lambda: _float("MAX_POSITION_SIZE", 0.25, min_val=0.05, max_val=1.0))
    max_positions:          int   = field(default_factory=lambda: _int("MAX_SIMULTANEOUS_POSITIONS", 1, min_val=1))

    # ── Daily Loss Warnings ───────────────────────────────────
    warn_yellow_pct:        float = field(default_factory=lambda: _float("DAILY_LOSS_WARNING_YELLOW", 0.02))
    warn_orange_pct:        float = field(default_factory=lambda: _float("DAILY_LOSS_WARNING_ORANGE", 0.03))
    warn_red_pct:           float = field(default_factory=lambda: _float("DAILY_LOSS_WARNING_RED", 0.05))

    # ── Universe Filters ──────────────────────────────────────
    filter_price_min:           float = field(default_factory=lambda: _float("FILTER_PRICE_MIN", 1.0))
    filter_price_max:           float = field(default_factory=lambda: _float("FILTER_PRICE_MAX", 40.0))
    filter_avg_volume_min:      int   = field(default_factory=lambda: _int("FILTER_AVG_DAILY_VOLUME_MIN", 500_000))
    filter_premarket_volume_min:int   = field(default_factory=lambda: _int("FILTER_PREMARKET_VOLUME_MIN", 50_000))
    filter_spread_max:          float = field(default_factory=lambda: _float("FILTER_BID_ASK_SPREAD_MAX", 0.05))
    filter_rvol_min:            float = field(default_factory=lambda: _float("FILTER_RVOL_MIN", 1.5))
    filter_exclude_earnings:    bool  = field(default_factory=lambda: _bool("FILTER_EXCLUDE_EARNINGS_TODAY", True))
    filter_gap_up_max:          float = field(default_factory=lambda: _float("FILTER_GAP_UP_MAX", 0.40))
    filter_gap_down_max:        float = field(default_factory=lambda: _float("FILTER_GAP_DOWN_MAX", 0.30))

    # ── Trading Hours ─────────────────────────────────────────
    scan_start_time:    str = field(default_factory=lambda: _get("SCAN_START_TIME", "07:00"))
    eod_close_start:    str = field(default_factory=lambda: _get("EOD_CLOSE_START", "15:45"))
    eod_close_force:    str = field(default_factory=lambda: _get("EOD_CLOSE_FORCE", "15:55"))

    # ── LLM Models ────────────────────────────────────────────
    llm_analysis_model:      str = field(default_factory=lambda: _get("LLM_ANALYSIS_MODEL", "claude-opus-4-20250514"))
    llm_realtime_model:      str = field(default_factory=lambda: _get("LLM_REALTIME_MODEL", "claude-sonnet-4-20250514"))
    llm_realtime_max_tokens: int = field(default_factory=lambda: _int("LLM_REALTIME_MAX_TOKENS", 500))
    llm_analysis_max_tokens: int = field(default_factory=lambda: _int("LLM_ANALYSIS_MAX_TOKENS", 2000))

    # ── Scanner Output ────────────────────────────────────────
    watchlist_size:      int = field(default_factory=lambda: _int("WATCHLIST_SIZE", 5))
    watchlist_min_score: int = field(default_factory=lambda: _int("WATCHLIST_MIN_SCORE", 50))

    # ── Logging ───────────────────────────────────────────────
    log_level: str = field(default_factory=lambda: _get("LOG_LEVEL", "info").upper())
    log_dir:   str = field(default_factory=lambda: _get("LOG_DIR", "./logs"))

    # ── Notifications ─────────────────────────────────────────
    notify_desktop:    bool = field(default_factory=lambda: _bool("NOTIFY_DESKTOP", False))
    twilio_account_sid:str  = field(default_factory=lambda: _get("TWILIO_ACCOUNT_SID", ""))
    twilio_auth_token: str  = field(default_factory=lambda: _get("TWILIO_AUTH_TOKEN", ""))
    twilio_from_phone: str  = field(default_factory=lambda: _get("TWILIO_FROM_PHONE", ""))
    twilio_to_phone:   str  = field(default_factory=lambda: _get("TWILIO_TO_PHONE", ""))

    # ── Derived values (computed from budget + risk settings) ──
    @property
    def max_loss_per_trade(self) -> float:
        """Max dollar loss per trade ($80 at default 1% of $8,000)."""
        return round(self.budget * self.max_risk_pct, 2)

    @property
    def max_position_usd(self) -> float:
        """Max dollar size of any single position."""
        return round(self.budget * self.max_position_pct, 2)

    @property
    def warn_yellow_usd(self) -> float:
        return round(self.budget * self.warn_yellow_pct, 2)

    @property
    def warn_orange_usd(self) -> float:
        return round(self.budget * self.warn_orange_pct, 2)

    @property
    def warn_red_usd(self) -> float:
        return round(self.budget * self.warn_red_pct, 2)

    @property
    def is_sandbox(self) -> bool:
        return self.etrade_env.lower() == "sandbox"

    @property
    def sms_enabled(self) -> bool:
        return all([self.twilio_account_sid, self.twilio_auth_token,
                    self.twilio_from_phone, self.twilio_to_phone])

    def position_size(self, entry_price: float, stop_price: float) -> dict:
        """
        Calculate position size so that hitting the stop loses exactly
        max_loss_per_trade dollars. Caps at max_position_usd.

        Args:
            entry_price: Price you plan to enter the trade
            stop_price:  Your stop loss price

        Returns:
            dict with shares, cost, actual_risk, risk_pct, capped
        """
        risk_per_share = abs(entry_price - stop_price)
        if risk_per_share == 0:
            raise ValueError("Entry and stop price cannot be the same.")

        raw_shares   = self.max_loss_per_trade / risk_per_share
        raw_cost     = raw_shares * entry_price
        capped       = raw_cost > self.max_position_usd
        shares       = int(min(raw_shares, self.max_position_usd / entry_price))
        cost         = round(shares * entry_price, 2)
        actual_risk  = round(shares * risk_per_share, 2)

        return {
            "shares":      shares,
            "cost":        cost,
            "actual_risk": actual_risk,
            "risk_pct":    round(actual_risk / self.budget * 100, 2),
            "capped":      capped,       # True if position size limit hit
        }

    def summary(self) -> str:
        """Print a human-readable config summary."""
        lines = [
            f"\n{'═' * 50}",
            f"  💰 Trading Configuration",
            f"{'═' * 50}",
            f"  Budget              : ${self.budget:,.2f}",
            f"  Max loss/trade      : ${self.max_loss_per_trade:,.2f}  ({self.max_risk_pct*100:.1f}%)",
            f"  Max position size   : ${self.max_position_usd:,.2f}  ({self.max_position_pct*100:.0f}%)",
            f"  Max positions       : {self.max_positions}",
            f"{'─' * 50}",
            f"  Warn yellow at      : -${self.warn_yellow_usd:,.2f}  ({self.warn_yellow_pct*100:.0f}%)",
            f"  Warn orange at      : -${self.warn_orange_usd:,.2f}  ({self.warn_orange_pct*100:.0f}%)",
            f"  Warn red at         : -${self.warn_red_usd:,.2f}   ({self.warn_red_pct*100:.0f}%)",
            f"{'─' * 50}",
            f"  E*TRADE env         : {'🟡 SANDBOX' if self.is_sandbox else '🔴 LIVE'}",
            f"  Analysis model      : {self.llm_analysis_model}",
            f"  Realtime model      : {self.llm_realtime_model}",
            f"  SMS alerts          : {'✓ enabled' if self.sms_enabled else '✗ disabled'}",
            f"{'═' * 50}\n",
        ]
        return "\n".join(lines)


# ── Singleton ─────────────────────────────────────────────────────────────────
# Import this in every other module:  from config import cfg
try:
    cfg = TradingConfig()
except EnvironmentError as e:
    # Show a clean error instead of a traceback on first run
    print(f"\n⚠️  Configuration Error:\n{e}\n")
    raise


# ── Quick test ────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    print(cfg.summary())

    # Test position sizer
    print("  Position sizer test:")
    print(f"  Stock at $5.00, stop at $4.60:")
    pos = cfg.position_size(entry_price=5.00, stop_price=4.60)
    print(f"    Shares: {pos['shares']}  Cost: ${pos['cost']}  "
          f"Risk: ${pos['actual_risk']} ({pos['risk_pct']}%)  "
          f"Capped: {pos['capped']}")

    print(f"\n  Stock at $15.00, stop at $14.50:")
    pos = cfg.position_size(entry_price=15.00, stop_price=14.50)
    print(f"    Shares: {pos['shares']}  Cost: ${pos['cost']}  "
          f"Risk: ${pos['actual_risk']} ({pos['risk_pct']}%)  "
          f"Capped: {pos['capped']}\n")
