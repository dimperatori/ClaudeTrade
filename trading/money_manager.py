"""
trading/money_manager.py — Money Management & Risk Control

CRITICAL MODULE — controls all real money decisions.
Every calculation is precise. No approximations.

Three core responsibilities:
1. Position sizing (the 1% rule)
2. Dynamic stop management (3-stage stop engine)
3. Daily risk monitoring (loss warnings)

All thresholds from cfg — never hardcoded.
All timestamps from get_et_now() — never datetime.now().
All persistence through data/store.py.
"""

import logging
import io
from dataclasses import dataclass
from enum import Enum
from typing import Optional, Tuple

from rich.console import Console
from rich.table import Table

from config import cfg
from utils.market_hours import get_et_now, display_time
from data import store

logger = logging.getLogger(__name__)
console = Console()


# ══════════════════════════════════════════════════════════════════════════════
#  POSITION SIZING — The 1% Rule
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class PositionSizing:
    shares: int
    position_cost: float
    risk_per_share: float
    actual_risk: float
    risk_pct_of_budget: float
    capped_by_position_limit: bool
    entry_price: float
    stop_price: float


def calculate_position(entry_price: float, stop_price: float) -> PositionSizing:
    """
    Calculate position size so that hitting the stop loses
    exactly cfg.max_loss_per_trade (default $80).

    Rules:
    - risk_per_share = abs(entry_price - stop_price)
    - raw_shares = cfg.max_loss_per_trade / risk_per_share
    - cap shares so position_cost <= cfg.max_position_usd
    - always round DOWN (int) — never round up
    - minimum 1 share
    - if risk_per_share is 0, raise ValueError
    """
    risk_per_share = abs(entry_price - stop_price)
    if risk_per_share == 0:
        raise ValueError("Entry and stop price cannot be the same.")

    # Shares from risk rule: lose at most max_loss_per_trade if stopped
    raw_shares_risk = cfg.max_loss_per_trade / risk_per_share

    # Shares from position cap: position cost <= max_position_usd
    raw_shares_cap = cfg.max_position_usd / entry_price

    capped = raw_shares_risk * entry_price > cfg.max_position_usd
    shares = int(min(raw_shares_risk, raw_shares_cap))
    shares = max(shares, 1)  # minimum 1 share

    position_cost = round(shares * entry_price, 2)
    actual_risk = round(shares * risk_per_share, 2)
    risk_pct = round(actual_risk / cfg.budget * 100, 4)

    return PositionSizing(
        shares=shares,
        position_cost=position_cost,
        risk_per_share=round(risk_per_share, 4),
        actual_risk=actual_risk,
        risk_pct_of_budget=risk_pct,
        capped_by_position_limit=capped,
        entry_price=entry_price,
        stop_price=stop_price,
    )


# ══════════════════════════════════════════════════════════════════════════════
#  DYNAMIC STOP ENGINE — 3-Stage Stop Management
# ══════════════════════════════════════════════════════════════════════════════

class StopStage(Enum):
    INITIAL = "initial"
    BREAKEVEN = "breakeven"
    TRAILING = "trailing"


@dataclass
class StopState:
    stage: StopStage
    stop_price: float
    entry_price: float
    shares: int
    max_gain_seen: float      # highest unrealized P&L ever seen ($)
    last_updated: str         # ET ISO timestamp


def initialize_stop(
    entry_price: float,
    stop_price: float,
    shares: int,
) -> StopState:
    """Create initial StopState when trade opens."""
    return StopState(
        stage=StopStage.INITIAL,
        stop_price=stop_price,
        entry_price=entry_price,
        shares=shares,
        max_gain_seen=0.0,
        last_updated=get_et_now().isoformat(),
    )


def update_stop(
    state: StopState,
    current_price: float,
) -> Tuple[StopState, Optional[str]]:
    """
    Recalculate stop given current price.

    Returns:
        (new_state, action_message)
        action_message is None if nothing changed.

    Stage transitions:
        INITIAL   → BREAKEVEN  when unrealized >= 50% of max_loss_per_trade
        BREAKEVEN → TRAILING   when unrealized >= 100% of max_loss_per_trade (1:1)

    In TRAILING:
        stop = entry + (max_gain_seen * 0.5) / shares
        Stop NEVER decreases.
    """
    unrealized_pnl = (current_price - state.entry_price) * state.shares
    now_str = get_et_now().isoformat()
    action: Optional[str] = None

    # Update high-water mark
    if unrealized_pnl > state.max_gain_seen:
        state.max_gain_seen = unrealized_pnl

    old_stage = state.stage
    old_stop = state.stop_price

    # ── Stage advancement ────────────────────────────────────────
    half_risk = cfg.max_loss_per_trade * 0.5
    full_risk = cfg.max_loss_per_trade

    if state.stage == StopStage.INITIAL:
        if unrealized_pnl >= half_risk:
            state.stage = StopStage.BREAKEVEN
            new_stop = state.entry_price
            if new_stop > state.stop_price:
                state.stop_price = new_stop
            action = (
                f"⬆️  Stop → BREAKEVEN ${state.stop_price:.2f} "
                f"(unrealized +${unrealized_pnl:.2f})"
            )

    if state.stage == StopStage.BREAKEVEN:
        if unrealized_pnl >= full_risk:
            state.stage = StopStage.TRAILING
            # Calculate initial trailing stop
            trail_stop = state.entry_price + (state.max_gain_seen * 0.5) / state.shares
            if trail_stop > state.stop_price:
                state.stop_price = round(trail_stop, 2)
            action = (
                f"🔒 Stop → TRAILING ${state.stop_price:.2f} "
                f"(locking 50% of +${state.max_gain_seen:.2f})"
            )

    if state.stage == StopStage.TRAILING:
        trail_stop = state.entry_price + (state.max_gain_seen * 0.5) / state.shares
        trail_stop = round(trail_stop, 2)
        # Stop only ratchets UP
        if trail_stop > state.stop_price:
            state.stop_price = trail_stop
            if old_stage == StopStage.TRAILING:
                action = (
                    f"📈 Trailing stop raised → ${state.stop_price:.2f} "
                    f"(peak gain +${state.max_gain_seen:.2f})"
                )

    state.last_updated = now_str

    # Persist to store if stop actually changed
    if state.stop_price != old_stop:
        trade = store.get_open_trade()
        if trade:
            store.update_stop(trade["id"], state.stop_price)

    return state, action


def should_stop_out(state: StopState, current_price: float) -> bool:
    """True if current price has hit or crossed the stop."""
    return current_price <= state.stop_price


# ══════════════════════════════════════════════════════════════════════════════
#  DAILY RISK MONITORING
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class DailyRiskStatus:
    daily_pnl: float
    warning_level: Optional[str]      # None, 'yellow', 'orange', 'red'
    warning_message: Optional[str]
    trades_today: int
    budget_remaining: float
    pct_of_budget_at_risk: float


def check_daily_risk() -> DailyRiskStatus:
    """
    Check today's P&L against warning thresholds from cfg.

    Thresholds:
    - yellow: daily_pnl <= -cfg.warn_yellow_usd  (-$160 default)
    - orange: daily_pnl <= -cfg.warn_orange_usd  (-$240 default)
    - red:    daily_pnl <= -cfg.warn_red_usd     (-$400 default)

    Logs warning to store.py if threshold crossed.
    """
    daily_pnl = store.get_daily_loss()
    pnl_record = store.get_daily_pnl()
    trades_today = pnl_record["total_trades"] if pnl_record else 0
    budget_remaining = cfg.budget + daily_pnl

    warning_level: Optional[str] = None
    warning_message: Optional[str] = None

    if daily_pnl <= -cfg.warn_red_usd:
        warning_level = "red"
        warning_message = (
            f"🔴 CRITICAL: Daily loss ${abs(daily_pnl):.2f} exceeds "
            f"red threshold (${cfg.warn_red_usd:.2f}). "
            f"Consider stopping for the day."
        )
    elif daily_pnl <= -cfg.warn_orange_usd:
        warning_level = "orange"
        warning_message = (
            f"🟠 WARNING: Daily loss ${abs(daily_pnl):.2f} approaching "
            f"red threshold (${cfg.warn_red_usd:.2f}). "
            f"Tighten stops, reduce size."
        )
    elif daily_pnl <= -cfg.warn_yellow_usd:
        warning_level = "yellow"
        warning_message = (
            f"🟡 CAUTION: Daily loss ${abs(daily_pnl):.2f} exceeds "
            f"yellow threshold (${cfg.warn_yellow_usd:.2f}). "
            f"Stay disciplined."
        )

    if warning_level:
        store.log_warning(warning_level, daily_pnl, warning_message)
        logger.warning(warning_message)

    return DailyRiskStatus(
        daily_pnl=daily_pnl,
        warning_level=warning_level,
        warning_message=warning_message,
        trades_today=trades_today,
        budget_remaining=round(budget_remaining, 2),
        pct_of_budget_at_risk=round(abs(daily_pnl) / cfg.budget * 100, 2),
    )


def get_risk_summary() -> str:
    """
    Return a rich-formatted string showing current risk state.
    """
    status = check_daily_risk()

    table = Table(title="💰 Risk Status", show_header=False)
    table.add_column("Metric", style="cyan")
    table.add_column("Value", style="bold")

    table.add_row("Budget", f"${cfg.budget:,.2f}")
    pnl_color = "green" if status.daily_pnl >= 0 else "red"
    table.add_row(
        "Today's P&L",
        f"[{pnl_color}]${status.daily_pnl:+,.2f} "
        f"({status.pct_of_budget_at_risk:.1f}%)[/{pnl_color}]",
    )
    table.add_row("Budget Remaining", f"${status.budget_remaining:,.2f}")
    table.add_row("Trades Today", str(status.trades_today))
    table.add_row("Max Loss/Trade", f"${cfg.max_loss_per_trade:,.2f}")
    table.add_row("Max Position", f"${cfg.max_position_usd:,.2f}")

    if status.warning_level:
        level_icons = {"yellow": "🟡", "orange": "🟠", "red": "🔴"}
        icon = level_icons.get(status.warning_level, "⚪")
        table.add_row(
            "Warning Level",
            f"{icon} {status.warning_level.upper()}",
        )
    else:
        table.add_row("Warning Level", "[green]✅ None[/green]")

    table.add_row("Clock", display_time())

    buf = io.StringIO()
    cons = Console(file=buf, force_terminal=True)
    cons.print(table)
    return buf.getvalue()


# ══════════════════════════════════════════════════════════════════════════════
#  EOD POSITION CHECKS
# ══════════════════════════════════════════════════════════════════════════════

def has_open_position() -> bool:
    """True if store.py shows an open trade exists."""
    return store.get_open_trade() is not None


def get_open_position_value(current_price: float) -> float:
    """Return current market value of open position."""
    trade = store.get_open_trade()
    if not trade:
        return 0.0
    return round(current_price * trade["shares"], 2)


# ══════════════════════════════════════════════════════════════════════════════
#  TRADE VALIDATION
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class TradeValidation:
    is_valid: bool
    reject_reasons: list
    position: Optional[PositionSizing]


def validate_trade_setup(
    entry_price: float,
    stop_price: float,
    target_price: float,
) -> TradeValidation:
    """
    Comprehensive pre-trade validation.

    Checks:
    1. Prices make sense (entry > stop for long)
    2. Position size is calculable
    3. No open position already exists
    4. Risk/reward ratio >= 1.5:1
    5. Daily loss not already at red level
    6. Position cost within budget remaining
    """
    reasons = []

    # 1. Price logic (long only for now)
    if entry_price <= 0 or stop_price <= 0 or target_price <= 0:
        reasons.append("All prices must be > 0")
    if stop_price >= entry_price:
        reasons.append(
            f"Stop ${stop_price:.2f} must be below entry ${entry_price:.2f} (long)"
        )
    if target_price <= entry_price:
        reasons.append(
            f"Target ${target_price:.2f} must be above entry ${entry_price:.2f} (long)"
        )

    # 2. Position sizing
    position: Optional[PositionSizing] = None
    try:
        position = calculate_position(entry_price, stop_price)
    except ValueError as e:
        reasons.append(f"Position sizing error: {e}")

    # 3. No existing open position
    if has_open_position():
        reasons.append("Already have an open position")

    # 4. Risk/reward ratio
    if entry_price > 0 and stop_price > 0 and target_price > 0:
        risk = abs(entry_price - stop_price)
        reward = abs(target_price - entry_price)
        if risk > 0:
            rr = reward / risk
            if rr < 1.5:
                reasons.append(
                    f"R:R ratio {rr:.2f}:1 is below minimum 1.5:1"
                )

    # 5. Daily risk
    daily_pnl = store.get_daily_loss()
    if daily_pnl <= -cfg.warn_red_usd:
        reasons.append(
            f"Daily loss ${abs(daily_pnl):.2f} at RED level — "
            f"trading should stop"
        )

    # 6. Budget check
    if position:
        budget_remaining = cfg.budget + daily_pnl
        if position.position_cost > budget_remaining:
            reasons.append(
                f"Position cost ${position.position_cost:,.2f} exceeds "
                f"remaining budget ${budget_remaining:,.2f}"
            )

    return TradeValidation(
        is_valid=len(reasons) == 0,
        reject_reasons=reasons,
        position=position,
    )


# ══════════════════════════════════════════════════════════════════════════════
#  MAIN — Self-test
# ══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    store.init_db()
    store.initialize_day()

    console.print(cfg.summary())

    # ── Position Sizing Tests ────────────────────────────────────
    console.print("[bold cyan]📐 Position Sizing Tests[/bold cyan]\n")

    tests = [
        ("Penny stock",   5.00, 4.60),
        ("Mid-cap",      15.00, 14.50),
        ("Tight stop",   10.00,  9.95),
        ("Wide stop",    20.00, 18.00),
    ]

    pos_table = Table(title="Position Sizing (1% Rule)")
    pos_table.add_column("Scenario", style="cyan")
    pos_table.add_column("Entry", justify="right")
    pos_table.add_column("Stop", justify="right")
    pos_table.add_column("Shares", justify="right", style="bold")
    pos_table.add_column("Cost", justify="right")
    pos_table.add_column("Risk $", justify="right")
    pos_table.add_column("Risk %", justify="right")
    pos_table.add_column("Capped", justify="center")

    for name, entry, stop in tests:
        pos = calculate_position(entry, stop)
        pos_table.add_row(
            name,
            f"${entry:.2f}",
            f"${stop:.2f}",
            str(pos.shares),
            f"${pos.position_cost:,.2f}",
            f"${pos.actual_risk:.2f}",
            f"{pos.risk_pct_of_budget:.2f}%",
            "🔒" if pos.capped_by_position_limit else "—",
        )

    console.print(pos_table)

    # ── Stop Engine Simulation ───────────────────────────────────
    console.print("\n[bold cyan]🛡️  Stop Engine Simulation[/bold cyan]")
    console.print("[dim]Simulating a long trade: entry $10.00, stop $9.60, 175 shares[/dim]\n")

    sim_state = initialize_stop(entry_price=10.00, stop_price=9.60, shares=175)
    price_path = [10.00, 10.10, 10.25, 10.50, 10.80, 11.00, 10.70, 10.90, 11.50, 11.20]

    stop_table = Table(title="Stop Engine Walkthrough")
    stop_table.add_column("Price", justify="right")
    stop_table.add_column("Unreal P&L", justify="right")
    stop_table.add_column("Stage", style="bold")
    stop_table.add_column("Stop", justify="right", style="bold red")
    stop_table.add_column("Action")

    for price in price_path:
        sim_state, msg = update_stop(sim_state, price)
        unreal = (price - sim_state.entry_price) * sim_state.shares
        stop_table.add_row(
            f"${price:.2f}",
            f"${unreal:+.2f}",
            sim_state.stage.value.upper(),
            f"${sim_state.stop_price:.2f}",
            msg or "—",
        )

    console.print(stop_table)

    # ── Trade Validation Test ────────────────────────────────────
    console.print("\n[bold cyan]✅ Trade Validation Tests[/bold cyan]\n")

    val_tests = [
        ("Good setup",      10.00, 9.60, 11.00),
        ("Bad R:R",         10.00, 9.60, 10.20),
        ("Stop above entry", 10.00, 10.50, 11.00),
    ]

    for name, entry, stop, target in val_tests:
        result = validate_trade_setup(entry, stop, target)
        if result.is_valid:
            console.print(f"  [green]✅ {name}[/green]: VALID — "
                          f"{result.position.shares} shares, "
                          f"${result.position.position_cost:,.2f}")
        else:
            console.print(f"  [red]❌ {name}[/red]: REJECTED")
            for r in result.reject_reasons:
                console.print(f"     → {r}")

    # ── Risk Summary ─────────────────────────────────────────────
    console.print()
    console.print(get_risk_summary())
