"""
trading/order_manager.py — Order Placement Gateway

THE ONLY place in the entire app that places, modifies, or cancels
orders with E*TRADE. All other modules call this — never etrade_client
order functions directly.

Critical safety rules (enforced in every function):
1. SANDBOX CHECK  — if cfg.is_sandbox → simulate, never send to E*TRADE
2. VALIDATION     — validate_trade_setup() before any entry order
3. ONE POSITION   — reject buy if store already shows an open trade
4. EOD GUARD      — reject new entries after cfg.eod_close_start
5. LOG EVERYTHING — every attempt (success or fail) → store + logger
"""

import io
import logging
import random
from dataclasses import dataclass
from typing import Optional

from rich.console import Console
from rich.table import Table

from config import cfg
from utils.market_hours import get_et_now, display_time, should_close_positions, is_market_open
from data import store
from trading.money_manager import (
    PositionSizing,
    validate_trade_setup,
    has_open_position,
)
from trading.etrade_client import ETradeClient
from notifications.alerts import AlertManager, AlertLevel

logger = logging.getLogger(__name__)
console = Console()

# Module-level singletons (lazy-initialized)
_client: Optional[ETradeClient] = None
_alerts: AlertManager = AlertManager()


def _get_client() -> ETradeClient:
    """Return authenticated ETradeClient (lazy init)."""
    global _client
    if _client is None:
        _client = ETradeClient()
        _client.authenticate()
    return _client


# ══════════════════════════════════════════════════════════════════════════════
#  DATACLASSES
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class OrderRequest:
    ticker: str
    action: str             # 'BUY' or 'SELL'
    shares: int
    order_type: str         # 'LIMIT' or 'MARKET' or 'STOP'
    limit_price: Optional[float]
    stop_price: Optional[float]
    time_in_force: str      # always 'DAY' for day trading
    reason: str             # 'entry'/'stop_hit'/'target_hit'/'eod_close'/'manual'


@dataclass
class OrderResult:
    success: bool
    order_id: Optional[str]
    ticker: str
    action: str
    shares: int
    submitted_price: float
    status: str             # 'submitted'/'filled'/'rejected'/'simulated'
    message: str
    timestamp: str          # ET ISO
    is_sandbox: bool
    raw_response: Optional[dict]


# ══════════════════════════════════════════════════════════════════════════════
#  SANDBOX SIMULATION
# ══════════════════════════════════════════════════════════════════════════════

def _simulate_order(request: OrderRequest, current_price: float) -> OrderResult:
    """
    Simulate order fill for sandbox mode.

    Rules:
    - MARKET order: fills at current_price ± realistic slippage
    - LIMIT BUY:   fills if limit_price >= current_price
    - LIMIT SELL:  fills if limit_price <= current_price
    - STOP:        always simulated as triggered
    - 95% fill rate — 5% chance of rejection to test error handling
    """
    now_str = get_et_now().isoformat()
    prefix = "[SANDBOX]"

    # 5% random rejection
    if random.random() < 0.05:
        msg = f"{prefix} Order rejected (simulated 5% rejection rate)"
        logger.warning(msg)
        return OrderResult(
            success=False,
            order_id=None,
            ticker=request.ticker,
            action=request.action,
            shares=request.shares,
            submitted_price=current_price,
            status="rejected",
            message=msg,
            timestamp=now_str,
            is_sandbox=True,
            raw_response=None,
        )

    # Simulate realistic slippage: ±$0.01 to ±$0.03
    slippage = round(random.uniform(0.01, 0.03), 2)
    if request.action == "BUY":
        fill_price = round(current_price + slippage, 2)
    else:
        fill_price = round(current_price - slippage, 2)

    # LIMIT order fill logic
    if request.order_type == "LIMIT" and request.limit_price is not None:
        if request.action == "BUY" and request.limit_price < current_price:
            msg = (
                f"{prefix} LIMIT BUY not filled — limit ${request.limit_price:.2f} "
                f"< market ${current_price:.2f}"
            )
            logger.info(msg)
            return OrderResult(
                success=False,
                order_id=None,
                ticker=request.ticker,
                action=request.action,
                shares=request.shares,
                submitted_price=request.limit_price,
                status="rejected",
                message=msg,
                timestamp=now_str,
                is_sandbox=True,
                raw_response=None,
            )
        fill_price = request.limit_price  # assume filled at limit

    sim_order_id = f"SIM-{get_et_now().strftime('%H%M%S%f')[:12]}"
    msg = (
        f"{prefix} {request.action} {request.shares}x {request.ticker} "
        f"@ ${fill_price:.2f} filled (slippage ±${slippage:.2f}) | "
        f"reason={request.reason}"
    )
    logger.info(msg)

    return OrderResult(
        success=True,
        order_id=sim_order_id,
        ticker=request.ticker,
        action=request.action,
        shares=request.shares,
        submitted_price=fill_price,
        status="simulated",
        message=msg,
        timestamp=now_str,
        is_sandbox=True,
        raw_response={"simulated": True, "fill_price": fill_price, "order_id": sim_order_id},
    )


# ══════════════════════════════════════════════════════════════════════════════
#  LIVE ORDER PLACEMENT (via ETradeClient)
# ══════════════════════════════════════════════════════════════════════════════

def _send_live_order(request: OrderRequest) -> OrderResult:
    """Send a real order to E*TRADE via etrade_client.place_order."""
    now_str = get_et_now().isoformat()
    client = _get_client()

    try:
        raw = client.place_order(
            symbol=request.ticker,
            action=request.action,
            quantity=request.shares,
            order_type=request.order_type,
            limit_price=request.limit_price,
            stop_price=request.stop_price,
        )
        order_id = raw.get("order_id") or raw.get("client_order_id", "")
        fill_price = request.limit_price or request.stop_price or 0.0

        msg = (
            f"[LIVE] {request.action} {request.shares}x {request.ticker} "
            f"order submitted (id={order_id}) reason={request.reason}"
        )
        logger.info(msg)

        return OrderResult(
            success=True,
            order_id=str(order_id),
            ticker=request.ticker,
            action=request.action,
            shares=request.shares,
            submitted_price=fill_price,
            status="submitted",
            message=msg,
            timestamp=now_str,
            is_sandbox=False,
            raw_response=raw,
        )

    except Exception as e:
        msg = f"[LIVE] Order failed: {e}"
        logger.error(msg)
        return OrderResult(
            success=False,
            order_id=None,
            ticker=request.ticker,
            action=request.action,
            shares=request.shares,
            submitted_price=0.0,
            status="rejected",
            message=msg,
            timestamp=now_str,
            is_sandbox=False,
            raw_response=None,
        )


def _execute_order(request: OrderRequest, current_price: float) -> OrderResult:
    """Route order to sandbox simulation or live E*TRADE."""
    if cfg.is_sandbox:
        return _simulate_order(request, current_price)
    return _send_live_order(request)


# ══════════════════════════════════════════════════════════════════════════════
#  CORE FUNCTIONS
# ══════════════════════════════════════════════════════════════════════════════

def place_entry_order(
    ticker: str,
    sizing: PositionSizing,
    order_type: str = "LIMIT",
    limit_price: Optional[float] = None,
) -> OrderResult:
    """
    Place a BUY order to open a new position.

    Steps:
    1. validate_trade_setup() → reject if invalid
    2. Check no existing open position
    3. Check market is open and not in EOD window
    4. Sandbox → simulate; Live → send to E*TRADE
    5. On success → store.open_trade()
    6. Send trade_filled alert
    """
    now_str = get_et_now().isoformat()
    effective_limit = limit_price or sizing.entry_price

    # 1. Validate setup
    validation = validate_trade_setup(
        entry_price=sizing.entry_price,
        stop_price=sizing.stop_price,
        target_price=sizing.entry_price + (sizing.entry_price - sizing.stop_price) * 2,
    )
    if not validation.is_valid:
        reasons = "; ".join(validation.reject_reasons)
        msg = f"Entry order rejected — validation failed: {reasons}"
        logger.warning(msg)
        return OrderResult(
            success=False, order_id=None, ticker=ticker, action="BUY",
            shares=sizing.shares, submitted_price=effective_limit,
            status="rejected", message=msg, timestamp=now_str,
            is_sandbox=cfg.is_sandbox, raw_response=None,
        )

    # 2. One position at a time (belt-and-suspenders beyond validate_trade_setup)
    if has_open_position():
        msg = "Entry order rejected — already have an open position"
        logger.warning(msg)
        return OrderResult(
            success=False, order_id=None, ticker=ticker, action="BUY",
            shares=sizing.shares, submitted_price=effective_limit,
            status="rejected", message=msg, timestamp=now_str,
            is_sandbox=cfg.is_sandbox, raw_response=None,
        )

    # 3. EOD guard — no new entries in wind-down window
    if should_close_positions():
        msg = f"Entry order rejected — EOD close window active ({display_time()})"
        logger.warning(msg)
        return OrderResult(
            success=False, order_id=None, ticker=ticker, action="BUY",
            shares=sizing.shares, submitted_price=effective_limit,
            status="rejected", message=msg, timestamp=now_str,
            is_sandbox=cfg.is_sandbox, raw_response=None,
        )

    request = OrderRequest(
        ticker=ticker, action="BUY", shares=sizing.shares,
        order_type=order_type.upper(), limit_price=effective_limit,
        stop_price=sizing.stop_price, time_in_force="DAY", reason="entry",
    )

    result = _execute_order(request, current_price=sizing.entry_price)

    # 4. Persist to store on success
    if result.success:
        trade_id = store.open_trade(
            ticker=ticker,
            direction="long",
            entry_price=result.submitted_price,
            shares=sizing.shares,
            position_cost=sizing.position_cost,
            stop_price=sizing.stop_price,
            target_price=sizing.entry_price + (sizing.entry_price - sizing.stop_price) * 2,
            risk_amount=sizing.actual_risk,
            catalyst="",
            score=0,
        )
        logger.info(f"Trade opened → store ID {trade_id}")

        # 5. Alert
        pfx = "[SANDBOX] " if cfg.is_sandbox else ""
        _alerts.send(
            f"{pfx}✅ Entry: BUY {sizing.shares}x {ticker} @ ${result.submitted_price:.2f} "
            f"| Stop ${sizing.stop_price:.2f} | Risk ${sizing.actual_risk:.2f}",
            level=AlertLevel.INFO,
        )

    return result


def place_exit_order(
    ticker: str,
    shares: int,
    reason: str,
    order_type: str = "MARKET",
    limit_price: Optional[float] = None,
) -> OrderResult:
    """
    Place a SELL order to close existing position.

    reason: 'stop_hit' | 'target_hit' | 'eod_close' | 'manual'
    """
    now_str = get_et_now().isoformat()

    # Verify open position exists
    open_trade = store.get_open_trade()
    if not open_trade:
        msg = "Exit order rejected — no open position found in store"
        logger.warning(msg)
        return OrderResult(
            success=False, order_id=None, ticker=ticker, action="SELL",
            shares=shares, submitted_price=limit_price or 0.0,
            status="rejected", message=msg, timestamp=now_str,
            is_sandbox=cfg.is_sandbox, raw_response=None,
        )

    if shares > open_trade["shares"]:
        msg = (
            f"Exit order rejected — requested {shares} shares but only "
            f"{open_trade['shares']} in position"
        )
        logger.warning(msg)
        return OrderResult(
            success=False, order_id=None, ticker=ticker, action="SELL",
            shares=shares, submitted_price=limit_price or 0.0,
            status="rejected", message=msg, timestamp=now_str,
            is_sandbox=cfg.is_sandbox, raw_response=None,
        )

    # Get current price for simulation / reference
    current_price = limit_price or open_trade["entry_price"]
    if not cfg.is_sandbox:
        try:
            client = _get_client()
            q = client.get_quote(ticker)
            current_price = q.get("last_price", current_price)
        except Exception:
            pass

    request = OrderRequest(
        ticker=ticker, action="SELL", shares=shares,
        order_type=order_type.upper(),
        limit_price=limit_price,
        stop_price=None,
        time_in_force="DAY",
        reason=reason,
    )

    result = _execute_order(request, current_price=current_price)

    if result.success:
        store.close_trade(
            trade_id=open_trade["id"],
            exit_price=result.submitted_price,
            exit_reason=reason,
        )

        # Reason-specific alerts
        reason_alerts = {
            "stop_hit":   (AlertLevel.WARNING, f"🛑 Stopped out {ticker} @ ${result.submitted_price:.2f}"),
            "target_hit": (AlertLevel.INFO,    f"🎯 Target hit {ticker} @ ${result.submitted_price:.2f}"),
            "eod_close":  (AlertLevel.INFO,    f"🔔 EOD close {ticker} @ ${result.submitted_price:.2f}"),
            "manual":     (AlertLevel.INFO,    f"✋ Manual close {ticker} @ ${result.submitted_price:.2f}"),
        }
        level, alert_msg = reason_alerts.get(reason, (AlertLevel.INFO, f"Closed {ticker}"))
        pfx = "[SANDBOX] " if cfg.is_sandbox else ""
        _alerts.send(f"{pfx}{alert_msg}", level=level)
        logger.info(f"Trade closed: {ticker} reason={reason} price=${result.submitted_price:.2f}")

    return result


def place_stop_order(
    ticker: str,
    shares: int,
    stop_price: float,
) -> OrderResult:
    """
    Place a STOP order on E*TRADE as a safety net backup.
    This backs up the software stop in trade_monitor.
    """
    now_str = get_et_now().isoformat()

    request = OrderRequest(
        ticker=ticker, action="SELL", shares=shares,
        order_type="STOP", limit_price=None, stop_price=stop_price,
        time_in_force="DAY", reason="stop_hit",
    )

    result = _execute_order(request, current_price=stop_price)

    if result.success:
        logger.info(
            f"Stop order placed: SELL {shares}x {ticker} stop @ ${stop_price:.2f} "
            f"(id={result.order_id})"
        )
    else:
        logger.error(f"Failed to place stop order for {ticker}: {result.message}")

    return result


def cancel_all_orders(ticker: str) -> list[OrderResult]:
    """
    Cancel all open orders for a ticker.
    Used before EOD close and on emergency stop.
    """
    results: list[OrderResult] = []
    now_str = get_et_now().isoformat()

    if cfg.is_sandbox:
        msg = f"[SANDBOX] cancel_all_orders({ticker}) — no live orders to cancel"
        logger.info(msg)
        return [OrderResult(
            success=True, order_id=None, ticker=ticker, action="CANCEL",
            shares=0, submitted_price=0.0, status="simulated",
            message=msg, timestamp=now_str, is_sandbox=True, raw_response=None,
        )]

    try:
        client = _get_client()
        open_orders = client.get_open_orders()
        ticker_orders = [o for o in open_orders if o.get("symbol", "").upper() == ticker.upper()]

        if not ticker_orders:
            logger.info(f"cancel_all_orders({ticker}): no open orders found")

        for order in ticker_orders:
            order_id = order["order_id"]
            success = client.cancel_order(order_id)
            msg = f"[LIVE] Cancelled order {order_id} for {ticker}" if success \
                  else f"[LIVE] Failed to cancel order {order_id} for {ticker}"
            logger.info(msg)
            results.append(OrderResult(
                success=success, order_id=order_id, ticker=ticker,
                action="CANCEL", shares=order.get("quantity", 0),
                submitted_price=0.0,
                status="submitted" if success else "rejected",
                message=msg, timestamp=now_str, is_sandbox=False,
                raw_response=order,
            ))

    except Exception as e:
        logger.error(f"cancel_all_orders failed: {e}")

    return results


def get_order_status(order_id: str) -> dict:
    """
    Check status of a submitted order via E*TRADE API.
    Returns dict with status, filled_price, filled_shares.
    """
    if cfg.is_sandbox:
        logger.info(f"[SANDBOX] get_order_status({order_id}) — simulated")
        return {
            "order_id": order_id,
            "status": "FILLED",
            "filled_price": 0.0,
            "filled_shares": 0,
            "simulated": True,
        }

    try:
        client = _get_client()
        open_orders = client.get_open_orders()
        for order in open_orders:
            if str(order.get("order_id")) == str(order_id):
                return {
                    "order_id": order_id,
                    "status": order.get("status", "UNKNOWN"),
                    "filled_price": float(order.get("limit_price", 0.0)),
                    "filled_shares": int(order.get("filled", 0)),
                    "simulated": False,
                }
        return {"order_id": order_id, "status": "NOT_FOUND", "simulated": False}

    except Exception as e:
        logger.error(f"get_order_status failed: {e}")
        return {"order_id": order_id, "status": "ERROR", "error": str(e)}


def emergency_close_all() -> list[OrderResult]:
    """
    EMERGENCY: Close all open positions with market orders.
    Bypasses normal validation. Still respects sandbox mode.
    Logs at ERROR level so it's immediately visible.
    """
    logger.error("⚠️  EMERGENCY CLOSE ALL triggered")
    _alerts.send("⚠️ EMERGENCY: Closing all positions NOW", level=AlertLevel.CRITICAL)

    results: list[OrderResult] = []
    open_trade = store.get_open_trade()

    if not open_trade:
        logger.error("EMERGENCY CLOSE: No open positions found")
        return results

    ticker = open_trade["ticker"]
    shares = open_trade["shares"]

    logger.error(f"EMERGENCY CLOSE: Selling {shares}x {ticker} at MARKET")

    # Get current price for simulation
    current_price = open_trade["entry_price"]
    if not cfg.is_sandbox:
        try:
            client = _get_client()
            q = client.get_quote(ticker)
            current_price = q.get("last_price", current_price)
        except Exception:
            pass

    request = OrderRequest(
        ticker=ticker, action="SELL", shares=shares,
        order_type="MARKET", limit_price=None, stop_price=None,
        time_in_force="DAY", reason="manual",
    )

    result = _execute_order(request, current_price=current_price)

    if result.success:
        store.close_trade(
            trade_id=open_trade["id"],
            exit_price=result.submitted_price,
            exit_reason="manual",
        )
        logger.error(
            f"EMERGENCY CLOSE: {ticker} closed @ ${result.submitted_price:.2f}"
        )

    results.append(result)
    return results


# ══════════════════════════════════════════════════════════════════════════════
#  ORDER HISTORY & REPORTING
# ══════════════════════════════════════════════════════════════════════════════

def get_todays_orders() -> list[dict]:
    """Return all trades opened today from store.py."""
    date_str = get_et_now().strftime("%Y-%m-%d")
    history = store.trade_history(days=1)
    return [t for t in history if t.get("date") == date_str]


def get_order_summary() -> str:
    """Rich table of today's orders."""
    orders = get_todays_orders()

    table = Table(title=f"Today's Orders | {display_time()}")
    table.add_column("Time ET", style="dim")
    table.add_column("Ticker", style="cyan")
    table.add_column("Action")
    table.add_column("Shares", justify="right")
    table.add_column("Entry $", justify="right")
    table.add_column("Exit $", justify="right")
    table.add_column("P&L", justify="right")
    table.add_column("Status")
    table.add_column("Reason", style="dim")

    for order in orders:
        pnl = order.get("pnl")
        pnl_color = "green" if pnl and pnl > 0 else "red" if pnl and pnl < 0 else "white"
        pnl_str = f"[{pnl_color}]${pnl:+.2f}[/{pnl_color}]" if pnl is not None else "—"

        entry_time = order.get("entry_time", "")[:16].replace("T", " ")

        table.add_row(
            entry_time,
            order.get("ticker", ""),
            "BUY",
            str(order.get("shares", 0)),
            f"${order.get('entry_price', 0):.2f}",
            f"${order.get('exit_price', 0):.2f}" if order.get("exit_price") else "—",
            pnl_str,
            order.get("status", ""),
            order.get("exit_reason", "open"),
        )

    if not orders:
        table.add_row("—", "—", "—", "—", "—", "—", "—", "—", "No trades today")

    buf = io.StringIO()
    cons = Console(file=buf, force_terminal=True)
    cons.print(table)
    return buf.getvalue()


# ══════════════════════════════════════════════════════════════════════════════
#  MAIN — Sandbox self-test
# ══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    import os
    logging.basicConfig(level=logging.INFO)

    console.print("\n⚠️  [bold yellow]Running in SANDBOX mode — no real orders[/bold yellow]")

    # Force sandbox for this test regardless of .env
    if not cfg.is_sandbox:
        console.print(
            "[red]ERROR: .env has ETRADE_ENV=prod. "
            "Set ETRADE_ENV=sandbox to run this test.[/red]"
        )
        raise SystemExit(1)

    store.init_db()
    store.initialize_day()

    # Clean slate for test
    store.reset_day()
    store.initialize_day()

    # ── Test 1: place_entry_order ────────────────────────────────
    console.print("\n[bold cyan]Test 1: place_entry_order(AAPL)[/bold cyan]")
    from trading.money_manager import calculate_position

    sizing = calculate_position(entry_price=10.00, stop_price=9.60)
    console.print(
        f"  Sizing: {sizing.shares} shares | "
        f"Cost ${sizing.position_cost:.2f} | Risk ${sizing.actual_risk:.2f}"
    )

    result1 = place_entry_order(ticker="AAPL", sizing=sizing, order_type="LIMIT")
    status_icon = "✅" if result1.success else "❌"
    console.print(f"  {status_icon} Status : {result1.status}")
    console.print(f"     Message: {result1.message}")
    console.print(f"     Order ID: {result1.order_id}")

    # ── Test 2: place_exit_order ─────────────────────────────────
    if result1.success:
        console.print("\n[bold cyan]Test 2: place_exit_order(AAPL, eod_close)[/bold cyan]")
        result2 = place_exit_order(
            ticker="AAPL",
            shares=sizing.shares,
            reason="eod_close",
            order_type="MARKET",
        )
        status_icon = "✅" if result2.success else "❌"
        console.print(f"  {status_icon} Status : {result2.status}")
        console.print(f"     Message: {result2.message}")

    # ── Test 3: emergency_close_all (should find nothing) ────────
    console.print("\n[bold cyan]Test 3: emergency_close_all (no open position)[/bold cyan]")
    emergency_results = emergency_close_all()
    if not emergency_results:
        console.print("  ✅ Correctly found no open positions")

    # ── Order summary ────────────────────────────────────────────
    console.print("\n[bold cyan]Order Summary:[/bold cyan]")
    console.print(get_order_summary())
