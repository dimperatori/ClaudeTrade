"""
trading/trade_monitor.py — Live Trading Loop

Central orchestrator that runs during market hours.
Ties together every module and manages the complete
lifecycle of a trade from entry signal to exit.

Three modes:
  WATCHING    — no position, poll every 30s
  ACTIVE      — position open, poll every 15s
  EOD_CLOSING — 15:45–16:00 ET, poll every 5s

Usage:
    from trading.trade_monitor import TradeMonitor
    monitor = TradeMonitor()
    monitor.start()
    monitor.confirm_entry('TSLA', 182.50, 180.00, 186.00)
    ...
    monitor.stop()
"""

import logging
import threading
import time as time_mod
from dataclasses import dataclass, field
from typing import Optional, Tuple

from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.live import Live

from config import cfg
from utils.market_hours import (
    get_et_now, display_time, is_market_open, minutes_to_close,
    should_close_positions, should_force_close,
)
from data import store
from trading.money_manager import (
    PositionSizing, StopState, StopStage,
    calculate_position, initialize_stop, update_stop,
    should_stop_out, check_daily_risk, validate_trade_setup,
    has_open_position, get_risk_summary,
)
from trading import order_manager
from notifications.alerts import AlertManager, AlertLevel

logger = logging.getLogger(__name__)
console = Console()

_alerts = AlertManager()

# Intervals in seconds
INTERVAL_WATCHING = 30
INTERVAL_ACTIVE = 15
INTERVAL_EOD = 5
MAX_CONSECUTIVE_ERRORS = 3


# ══════════════════════════════════════════════════════════════════════════════
#  STATE
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class MonitorState:
    mode: str = "watching"                  # 'watching' / 'active' / 'eod_closing'
    current_ticker: Optional[str] = None
    entry_price: Optional[float] = None
    current_price: Optional[float] = None
    stop_state: Optional[StopState] = None
    target_price: Optional[float] = None
    shares: Optional[int] = None
    unrealized_pnl: Optional[float] = None
    position_opened_at: Optional[str] = None
    last_update: str = ""
    daily_pnl: float = 0.0
    trades_today: int = 0
    error_count: int = 0
    is_running: bool = False


# ══════════════════════════════════════════════════════════════════════════════
#  PRICE PROVIDER (allows sandbox override)
# ══════════════════════════════════════════════════════════════════════════════

class _PriceProvider:
    """Abstraction over price source; allows sandbox override."""

    def __init__(self) -> None:
        self._client = None
        self._override_price: Optional[float] = None

    def set_override(self, price: float) -> None:
        """Force a specific price (for sandbox simulation)."""
        self._override_price = price

    def clear_override(self) -> None:
        self._override_price = None

    def get_price(self, ticker: str) -> float:
        """Return latest price for ticker."""
        if self._override_price is not None:
            return self._override_price

        if self._client is None:
            from trading.etrade_client import ETradeClient
            self._client = ETradeClient()
            self._client.authenticate()

        quote = self._client.get_quote(ticker)
        return float(quote.get("last_price", 0.0))


# ══════════════════════════════════════════════════════════════════════════════
#  MONITOR CLASS
# ══════════════════════════════════════════════════════════════════════════════

class TradeMonitor:
    """
    Central trading loop. Run during market hours only.
    Manages one position at a time (cfg.max_positions = 1).
    """

    def __init__(self) -> None:
        self.state = MonitorState()
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.pending_entry: Optional[dict] = None
        self.price_provider = _PriceProvider()

        # Initialize DB
        store.init_db()
        store.initialize_day()

    # ── Public API ────────────────────────────────────────────────────────────

    def start(self) -> None:
        """Start monitor in background thread."""
        if self._thread and self._thread.is_alive():
            logger.warning("Monitor already running")
            return

        self._stop_event.clear()
        with self._lock:
            self.state.is_running = True
            self.state.error_count = 0

        self._thread = threading.Thread(target=self._run, daemon=True, name="TradeMonitor")
        self._thread.start()
        logger.info("TradeMonitor started")

    def stop(self) -> None:
        """Stop monitor gracefully."""
        logger.info("TradeMonitor stopping...")
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=10)
        with self._lock:
            self.state.is_running = False
        logger.info("TradeMonitor stopped")

    def confirm_entry(
        self,
        ticker: str,
        entry_price: float,
        stop_price: float,
        target_price: float,
    ) -> Tuple[bool, str]:
        """
        Called by dashboard / user to confirm a trade.
        Validates setup, then sets pending_entry for the next cycle.
        """
        validation = validate_trade_setup(entry_price, stop_price, target_price)
        if not validation.is_valid:
            reasons = "; ".join(validation.reject_reasons)
            msg = f"Trade rejected: {reasons}"
            logger.warning(msg)
            return False, msg

        self.pending_entry = {
            "ticker": ticker,
            "entry_price": entry_price,
            "stop_price": stop_price,
            "target_price": target_price,
        }
        msg = (
            f"✅ Trade confirmed: {ticker} entry ${entry_price:.2f} "
            f"stop ${stop_price:.2f} target ${target_price:.2f} — "
            f"will execute on next cycle"
        )
        logger.info(msg)
        return True, msg

    def manual_exit(self, reason: str = "manual") -> Tuple[bool, str]:
        """Called by dashboard / user to manually close position."""
        with self._lock:
            if not self.state.current_ticker or self.state.mode != "active":
                return False, "No open position to close"

            ticker = self.state.current_ticker
            shares = self.state.shares or 0

        result = order_manager.place_exit_order(
            ticker=ticker, shares=shares, reason=reason,
        )
        if result.success:
            self._clear_position()
            return True, f"Position closed: {ticker} @ ${result.submitted_price:.2f}"
        return False, f"Exit failed: {result.message}"

    def get_state(self) -> MonitorState:
        """Thread-safe state read for dashboard."""
        with self._lock:
            # Return a shallow copy so dashboard has a consistent snapshot
            import copy
            return copy.copy(self.state)

    # ── Main Loop ─────────────────────────────────────────────────────────────

    def _run(self) -> None:
        """Main monitor loop."""
        pfx = "[SANDBOX] " if cfg.is_sandbox else ""
        logger.info(f"{pfx}Monitor loop started")

        while not self._stop_event.is_set():
            try:
                mode = self._determine_mode()

                with self._lock:
                    self.state.mode = mode
                    self.state.last_update = get_et_now().isoformat()

                if mode == "watching":
                    self._cycle_watching()
                elif mode == "active":
                    self._cycle_active()
                elif mode == "eod_closing":
                    self._cycle_eod()

                with self._lock:
                    self.state.error_count = 0

                interval = self._get_interval()
                self._stop_event.wait(timeout=interval)

            except Exception as e:
                with self._lock:
                    self.state.error_count += 1
                    err_count = self.state.error_count

                logger.error(f"Monitor error #{err_count}: {e}", exc_info=True)

                if err_count >= MAX_CONSECUTIVE_ERRORS:
                    logger.critical(
                        f"{MAX_CONSECUTIVE_ERRORS} consecutive errors — emergency close"
                    )
                    _alerts.send(
                        "⚠️ Monitor failed — emergency closing all positions",
                        level=AlertLevel.CRITICAL,
                    )
                    order_manager.emergency_close_all()
                    self._clear_position()
                    self._stop_event.set()
                    break

                self._stop_event.wait(timeout=5)

        with self._lock:
            self.state.is_running = False
        logger.info("Monitor loop exited")

    # ── Mode Determination ────────────────────────────────────────────────────

    def _determine_mode(self) -> str:
        if should_force_close() or should_close_positions():
            return "eod_closing"
        if has_open_position():
            return "active"
        return "watching"

    def _get_interval(self) -> int:
        mode = self.state.mode
        if mode == "active":
            return INTERVAL_ACTIVE
        if mode == "eod_closing":
            return INTERVAL_EOD
        return INTERVAL_WATCHING

    # ── WATCHING Cycle ────────────────────────────────────────────────────────

    def _cycle_watching(self) -> None:
        """Check for pending entry, display status."""

        # 1. Check for pending trade
        if self.pending_entry:
            entry = self.pending_entry
            self.pending_entry = None

            ticker = entry["ticker"]
            entry_price = entry["entry_price"]
            stop_price = entry["stop_price"]
            target_price = entry["target_price"]

            logger.info(f"Processing pending entry: {ticker}")

            sizing = calculate_position(entry_price, stop_price)
            result = order_manager.place_entry_order(
                ticker=ticker, sizing=sizing, order_type="LIMIT",
                limit_price=entry_price,
            )

            if result.success:
                stop_st = initialize_stop(entry_price, stop_price, sizing.shares)
                with self._lock:
                    self.state.mode = "active"
                    self.state.current_ticker = ticker
                    self.state.entry_price = result.submitted_price
                    self.state.stop_state = stop_st
                    self.state.target_price = target_price
                    self.state.shares = sizing.shares
                    self.state.current_price = entry_price
                    self.state.unrealized_pnl = 0.0
                    self.state.position_opened_at = get_et_now().isoformat()
                logger.info(
                    f"Position opened: {ticker} {sizing.shares}x @ "
                    f"${result.submitted_price:.2f}"
                )
                return  # skip to active on next cycle
            else:
                logger.warning(f"Entry order failed: {result.message}")

        # 2. Refresh daily stats
        self._refresh_daily_stats()

        # 3. Display
        self._display_watching()

    # ── ACTIVE Cycle ──────────────────────────────────────────────────────────

    def _cycle_active(self) -> None:
        """Monitor open position — MOST CRITICAL FUNCTION."""
        with self._lock:
            ticker = self.state.current_ticker
            stop_st = self.state.stop_state
            target = self.state.target_price
            shares = self.state.shares
            entry = self.state.entry_price

        if not ticker or not stop_st or not shares or not entry:
            logger.error("Active cycle: missing state data")
            return

        # 1. Fetch current price
        price = self._safe_get_price(ticker)
        if price is None:
            return  # error handled, keep current stop

        with self._lock:
            self.state.current_price = price

        # 2. Update stop engine
        new_stop_st, action_msg = update_stop(stop_st, price)
        with self._lock:
            self.state.stop_state = new_stop_st
        if action_msg:
            logger.info(action_msg)
            _alerts.send(action_msg, level=AlertLevel.INFO)

        # 3. Check stop hit
        if should_stop_out(new_stop_st, price):
            logger.warning(
                f"🛑 STOP HIT: {ticker} @ ${price:.2f} "
                f"(stop=${new_stop_st.stop_price:.2f})"
            )
            result = order_manager.place_exit_order(
                ticker=ticker, shares=shares, reason="stop_hit",
            )
            if result.success:
                self._clear_position()
            return

        # 4. Check target hit
        if target and price >= target:
            logger.info(
                f"🎯 TARGET HIT: {ticker} @ ${price:.2f} "
                f"(target=${target:.2f})"
            )
            result = order_manager.place_exit_order(
                ticker=ticker, shares=shares, reason="target_hit",
            )
            if result.success:
                self._clear_position()
            return

        # 5. Check EOD (belt-and-suspenders)
        if should_close_positions():
            logger.info(f"🔔 EOD window — closing {ticker}")
            result = order_manager.place_exit_order(
                ticker=ticker, shares=shares, reason="eod_close",
            )
            if result.success:
                self._clear_position()
            return

        # 6. Update unrealized P&L
        unrealized = round((price - entry) * shares, 2)
        with self._lock:
            self.state.unrealized_pnl = unrealized

        # 7. Check daily risk
        risk = check_daily_risk()
        if risk.warning_level:
            _alerts.send(risk.warning_message, level=AlertLevel.WARNING)

        # 8. Refresh daily stats
        self._refresh_daily_stats()

        # 9. Display
        self._display_active(price)

    # ── EOD Cycle ─────────────────────────────────────────────────────────────

    def _cycle_eod(self) -> None:
        """Handle end-of-day closing."""

        # 1. Force close at 15:55
        if should_force_close() and has_open_position():
            logger.warning("⏰ Force close time — emergency closing all")
            order_manager.emergency_close_all()
            self._clear_position()

        # 2. Soft close at 15:45
        elif has_open_position():
            trade = store.get_open_trade()
            if trade:
                logger.info(f"🔔 EOD soft close — closing {trade['ticker']}")
                order_manager.place_exit_order(
                    ticker=trade["ticker"],
                    shares=trade["shares"],
                    reason="eod_close",
                )
                self._clear_position()

        # 3. No position — just show report
        self._refresh_daily_stats()
        self._display_eod()

        # 4. Shut down 5 minutes after market close
        if minutes_to_close() <= -5:
            logger.info("Market closed + 5 min — shutting down monitor")
            _alerts.send(
                f"📊 Trading day complete. {display_time()}",
                level=AlertLevel.INFO,
            )
            report = store.daily_report()
            if report:
                console.print(report)
            self._stop_event.set()

    # ── Price Fetching ────────────────────────────────────────────────────────

    def _safe_get_price(self, ticker: str) -> Optional[float]:
        """Fetch price with error handling."""
        try:
            return self.price_provider.get_price(ticker)
        except Exception as e:
            with self._lock:
                self.state.error_count += 1
                err_count = self.state.error_count

            logger.error(f"Price fetch error #{err_count} for {ticker}: {e}")

            if err_count >= MAX_CONSECUTIVE_ERRORS:
                logger.critical("Price fetch failed 3x — emergency close")
                order_manager.emergency_close_all()
                self._clear_position()
                self._stop_event.set()

            # Return last known price
            with self._lock:
                return self.state.current_price

    # ── State Management ──────────────────────────────────────────────────────

    def _clear_position(self) -> None:
        """Reset position-related state after exit."""
        with self._lock:
            self.state.current_ticker = None
            self.state.entry_price = None
            self.state.current_price = None
            self.state.stop_state = None
            self.state.target_price = None
            self.state.shares = None
            self.state.unrealized_pnl = None
            self.state.position_opened_at = None
            self.state.mode = "watching"

    def _refresh_daily_stats(self) -> None:
        """Refresh daily P&L and trade count from store."""
        daily_pnl = store.get_daily_loss()
        pnl_record = store.get_daily_pnl()
        trades_today = pnl_record["total_trades"] if pnl_record else 0
        with self._lock:
            self.state.daily_pnl = daily_pnl
            self.state.trades_today = trades_today

    # ── Display ───────────────────────────────────────────────────────────────

    def _display_watching(self) -> None:
        """Display watching mode status."""
        dtm = display_time()
        mtc = minutes_to_close()
        pnl = self.state.daily_pnl
        pnl_color = "green" if pnl >= 0 else "red"
        pfx = "[SANDBOX] " if cfg.is_sandbox else ""

        risk = check_daily_risk()
        warning_str = "🟢 No warnings" if not risk.warning_level else {
            "yellow": "🟡 Yellow", "orange": "🟠 Orange", "red": "🔴 Red"
        }.get(risk.warning_level, "")

        market_str = "Market OPEN" if is_market_open() else "Market CLOSED"
        if mtc > 0 and is_market_open():
            hrs, mins = divmod(mtc, 60)
            market_str += f" — {hrs}h {mins}m remaining"

        lines = [
            f"  {pfx}👀 WATCHING — {dtm}",
            f"  {market_str}",
            f"  ─────────────────────────────────────────────",
            f"  Today P&L: [{pnl_color}]${pnl:+,.2f}[/{pnl_color}]"
            f"  |  Trades: {self.state.trades_today}"
            f"  |  Budget: ${cfg.budget + pnl:,.2f}",
            f"  {warning_str}",
            f"  ─────────────────────────────────────────────",
            f"  Awaiting trade confirmation...",
            f"  Use dashboard or confirm_entry() to trade",
        ]

        panel = Panel(
            "\n".join(lines),
            border_style="cyan",
            title="Trade Monitor",
            subtitle=f"Refresh in {INTERVAL_WATCHING}s",
        )
        console.print(panel)

    def _display_active(self, price: float) -> None:
        """Display live position status."""
        with self._lock:
            ticker = self.state.current_ticker or "???"
            entry = self.state.entry_price or 0.0
            shares = self.state.shares or 0
            target = self.state.target_price or 0.0
            stop_st = self.state.stop_state
            unrealized = self.state.unrealized_pnl or 0.0
            daily_pnl = self.state.daily_pnl

        dtm = display_time()
        pfx = "[SANDBOX] " if cfg.is_sandbox else ""

        price_change = price - entry
        price_pct = (price_change / entry * 100) if entry else 0
        pnl_pct_budget = (unrealized / cfg.budget * 100) if cfg.budget else 0

        arrow = "↑" if price_change >= 0 else "↓"
        pnl_color = "green" if unrealized >= 0 else "red"
        price_color = "green" if price_change >= 0 else "red"

        stop_price = stop_st.stop_price if stop_st else 0.0
        stop_stage = stop_st.stage.value.upper() if stop_st else "?"
        to_target = target - price if target else 0
        locked = max(0, (stop_price - entry) * shares) if stop_st and entry else 0

        # Danger zone: stop within 2% of current price
        danger = stop_price > 0 and price > 0 and ((price - stop_price) / price) < 0.02
        stop_style = "[bold blink red]" if danger else "[bold red]"
        stop_end = "[/bold blink red]" if danger else "[/bold red]"

        mtc = minutes_to_close()
        hrs, mins = divmod(max(mtc, 0), 60)

        daily_color = "green" if daily_pnl >= 0 else "red"
        risk = check_daily_risk()
        warn_str = "🟢 No warnings" if not risk.warning_level else {
            "yellow": "🟡 Yellow", "orange": "🟠 Orange", "red": "🔴 Red"
        }.get(risk.warning_level, "")

        lines = [
            f"  {pfx}🔴 LIVE — {ticker} {shares} shares — {dtm}",
            f"  ─────────────────────────────────────────────",
            f"  Entry  : ${entry:.2f}      Target: ${target:.2f}",
            f"  Current: [{price_color}]${price:.2f}  {arrow} ${abs(price_change):.2f} "
            f"({price_pct:+.2f}%)[/{price_color}]",
            f"  P&L    : [{pnl_color}]${unrealized:+,.2f} "
            f"({pnl_pct_budget:+.1f}% of budget)[/{pnl_color}]",
            f"  ─────────────────────────────────────────────",
            f"  STOP: {stop_style}${stop_price:.2f}{stop_end} "
            f"[{stop_stage}]",
            f"  Locked: ${locked:,.2f}  |  To target: ${to_target:.2f}",
            f"  ─────────────────────────────────────────────",
            f"  Daily P&L: [{daily_color}]${daily_pnl:+,.2f}[/{daily_color}]"
            f"  |  {warn_str}",
            f"  EOD close in: {hrs}h {mins}m",
        ]

        panel = Panel(
            "\n".join(lines),
            border_style="red" if unrealized < 0 else "green",
            title="🔴 POSITION ACTIVE",
            subtitle=f"Refresh in {INTERVAL_ACTIVE}s",
        )
        console.print(panel)

    def _display_eod(self) -> None:
        """Display EOD closing status."""
        dtm = display_time()
        pfx = "[SANDBOX] " if cfg.is_sandbox else ""
        daily_pnl = self.state.daily_pnl
        trades = self.state.trades_today
        daily_color = "green" if daily_pnl >= 0 else "red"

        pnl_record = store.get_daily_pnl()
        best = pnl_record.get("best_trade_pnl", 0) or 0 if pnl_record else 0
        worst = pnl_record.get("worst_trade_pnl", 0) or 0 if pnl_record else 0
        wins = pnl_record.get("winning_trades", 0) or 0 if pnl_record else 0
        losses = pnl_record.get("losing_trades", 0) or 0 if pnl_record else 0

        pos_status = "All positions closed" if not has_open_position() else "⚠️ Position still open!"

        lines = [
            f"  {pfx}🔔 EOD CLOSING — {dtm}",
            f"  ─────────────────────────────────────────────",
            f"  {pos_status}",
            f"  ─────────────────────────────────────────────",
            f"  Daily Summary:",
            f"  Trades: {trades}  |  W:{wins} L:{losses}"
            f"  |  P&L: [{daily_color}]${daily_pnl:+,.2f}[/{daily_color}]",
            f"  Best: [green]${best:+,.2f}[/green]"
            f"  |  Worst: [red]${worst:+,.2f}[/red]",
        ]

        panel = Panel(
            "\n".join(lines),
            border_style="yellow",
            title="End of Day",
            subtitle="Closing...",
        )
        console.print(panel)


# ══════════════════════════════════════════════════════════════════════════════
#  MAIN — Sandbox simulation
# ══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    import sys

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(name)-30s | %(levelname)-7s | %(message)s",
        datefmt="%H:%M:%S",
    )

    console.print("\n⚠️  [bold yellow]Trade Monitor — SANDBOX SIMULATION[/bold yellow]\n")

    if not cfg.is_sandbox:
        console.print(
            "[red]ERROR: ETRADE_ENV must be 'sandbox' to run this test.\n"
            "Set ETRADE_ENV=sandbox in .env or as env var.[/red]"
        )
        sys.exit(1)

    console.print(cfg.summary())

    # Clean slate
    store.init_db()
    store.reset_day()
    store.initialize_day()

    monitor = TradeMonitor()

    # ── Override intervals to 1s for fast simulation ─────────────
    # Must use globals() because when running as __main__, the module
    # globals are in __main__'s namespace, not trading.trade_monitor.
    globals()["INTERVAL_WATCHING"] = 1
    globals()["INTERVAL_ACTIVE"] = 1
    globals()["INTERVAL_EOD"] = 1

    # ── Simulation price path ────────────────────────────────────
    # Simulate: entry $10.00, stop $9.60, target $11.00
    # Price path: flat → rise to breakeven trigger → rise to trailing
    # → pullback → rise to target
    sim_prices = [
        10.00,   # cycle 1: initial — no stop change
        10.05,   # cycle 2: slight uptick
        10.25,   # cycle 3: breakeven trigger (unrealized $50 > $40)
        10.50,   # cycle 4: trailing trigger (unrealized $100 > $80)
        10.35,   # cycle 5: pullback (stop holds at trailing)
        10.60,   # cycle 6: recovery
        10.90,   # cycle 7: approaching target
        11.05,   # cycle 8: TARGET HIT → auto close
    ]
    price_idx = [0]  # mutable container for closure

    def sim_price_provider(ticker: str) -> float:
        idx = min(price_idx[0], len(sim_prices) - 1)
        p = sim_prices[idx]
        price_idx[0] += 1
        return p

    # Patch price provider
    monitor.price_provider.get_price = sim_price_provider

    # Post entry BEFORE starting so first cycle picks it up
    console.print("[bold cyan]Confirming trade: TSLA $10.00 / stop $9.60 / target $11.00[/bold cyan]\n")
    ok, msg = monitor.confirm_entry("TSLA", 10.00, 9.60, 11.00)
    console.print(f"  {'✅' if ok else '❌'} {msg}\n")

    # Start monitor (first cycle will immediately process pending_entry)
    console.print("[bold cyan]Starting monitor...[/bold cyan]\n")
    monitor.start()

    # Let the active cycles run through the price path
    # With 1s intervals, 8 price ticks ≈ 10-12 seconds
    for i in range(20):
        time_mod.sleep(1)
        state = monitor.get_state()
        if state.mode == "watching" and state.trades_today > 0:
            console.print("[green]✅ Trade completed! Position closed.[/green]\n")
            break

    time_mod.sleep(0.5)
    monitor.stop()

    # Final report
    console.print("\n[bold cyan]═══ Final Report ═══[/bold cyan]\n")
    console.print(order_manager.get_order_summary())
    report = store.daily_report()
    if report:
        console.print(report)
    console.print(f"[dim]Monitor ran with {len(sim_prices)} simulated price ticks[/dim]")
    console.print()
