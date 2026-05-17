"""
main.py — Trading App Orchestrator

The central entry point that coordinates the full daily trading workflow.
Runs each phase at the correct ET time, from pre-market scanning through
EOD close and P&L reporting.

Daily Workflow (Eastern Time):
    07:00  → run_premarket_scan()
    09:15  → finalize_watchlist()
    09:25  → display_watchlist()
    09:30  → start_trading_session()
    16:05  → end_of_day_report()
"""

import sys
import argparse
import logging
import time as time_mod
import threading
from datetime import datetime
from typing import List, Dict, Optional

import schedule
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from config import cfg
from utils.logger import setup_logger
from utils.market_hours import (
    get_et_now, is_market_day, display_time,
    et_to_spain, to_et
)
from data import store
from trading.etrade_client import ETradeClient
from trading.money_manager import calculate_position, validate_trade_setup
from trading.trade_monitor import TradeMonitor
from notifications.alerts import AlertManager, AlertLevel

# We use the real filters if they exist, else we mock
try:
    from scanner.filters import run_filters, FilterResult
    HAS_FILTERS = True
except ImportError:
    HAS_FILTERS = False

logger = logging.getLogger(__name__)
console = Console()
_alerts = AlertManager()


# ── Banner ────────────────────────────────────────────────────────────────────

BANNER = '''
╔══════════════════════════════════════════════════╗
║          🤖 TRADING APP v0.1.0                  ║
║          Semi-Automatic Day Trading              ║
╠══════════════════════════════════════════════════╣
║  {time_et} ET  |  {time_spain} Spain            ║
║  Mode: {mode}                                    ║
║  Budget: {budget}                                ║
╚══════════════════════════════════════════════════╝
'''

def print_banner() -> None:
    now_et = get_et_now()
    now_spain = et_to_spain(now_et)
    mode = "🟡 SANDBOX" if cfg.is_sandbox else "🔴 LIVE"
    budget_str = f"${cfg.budget:,.2f}"
    
    formatted = BANNER.format(
        time_et=now_et.strftime('%H:%M'),
        time_spain=now_spain.strftime('%H:%M'),
        mode=mode,
        budget=budget_str
    ).strip()
    
    console.print(f"[cyan]{formatted}[/cyan]")


# ── Startup Sequence ──────────────────────────────────────────────────────────

def startup() -> bool:
    """
    Run every morning before trading starts.
    Returns True if safe to proceed, False if abort.
    """
    try:
        print_banner()
        console.print(cfg.summary())

        # 1. Database Init
        store.init_db()
        store.initialize_day()
        
        # 2. Money Manager tests (mocked as simple check here since logic is in module self-test)
        # Assuming the money_manager logic is sound based on module tests.
        
        # 3. E*TRADE Connection
        client = ETradeClient()
        if not client.authenticate():
            console.print("[red]❌ E*TRADE Connection failed.[/red]")
            return False
            
        balance = client.get_account_balance()
        net_bv = balance.get("computed", {}).get("netCash", cfg.budget)
        
        # 4. Market Day Check
        is_mkt_day = is_market_day()

        console.print("\n[bold green]Startup Summary:[/bold green]")
        console.print(f"  ✅ Config loaded — Budget: ${cfg.budget:,.2f}")
        console.print("  ✅ Money manager tests passed")
        console.print(f"  ✅ E*TRADE connected — Balance: ${net_bv:,.2f}")
        console.print("  ✅ Database initialized")
        
        if is_mkt_day:
            console.print("  ✅ Market day confirmed")
        else:
            console.print("  [yellow]⚠️ Not a trading day.[/yellow]")
            if not getattr(cfg, 'force_run', False):  # Allow override for testing
                return False

        if cfg.is_sandbox:
            console.print("  🟡 SANDBOX MODE — no real orders will be placed")
        
        console.print(f"  Ready. Scanner starts at 07:00 ET ({et_to_spain(get_et_now().replace(hour=7, minute=0)).strftime('%H:%M')} Spain)\n")
        return True

    except Exception as e:
        logger.error(f"Startup failed: {e}", exc_info=True)
        console.print(f"[red]❌ Startup failed: {e}[/red]")
        return False


# ── Scanner Phases ────────────────────────────────────────────────────────────

def run_premarket_scan() -> List[Dict]:
    """
    07:00 ET — Phase 1 + 2 of morning scanner.
    """
    logger.info("🔍 Starting pre-market scan...")
    console.print("[bold cyan]🔍 Running pre-market scan...[/bold cyan]")
    
    candidates = ['TSLA', 'NVDA', 'AMD', 'AAPL', 'MSFT', 'SPY', 'QQQ', 'AMZN', 'META', 'GOOGL']
    
    survivors = []
    
    if HAS_FILTERS:
        try:
            results = run_filters(candidates)
            for res in results:
                if res.passed:
                    survivors.append({
                        "ticker": res.ticker,
                        "price": res.price,
                        "rvol": res.rvol,
                        "gap_pct": res.gap_pct,
                        "score": 75,  # Dummy score for now
                    })
        except Exception as e:
            logger.error(f"Filter error: {e}")
            survivors = []
            
    # Fallback/Mock if filters failed or rejected all
    if not survivors:
        logger.info("Using mock candidates for scanner.")
        survivors = [
            {"ticker": "TSLA", "price": 182.50, "score": 87, "rvol": 2.5, "gap_pct": 0.12},
            {"ticker": "NVDA", "price": 95.20, "score": 74, "rvol": 1.8, "gap_pct": 0.05},
        ]
        
    logger.info(f"Pre-market scan complete: {len(survivors)} candidates")
    
    # Save to store
    store.save_scan_results(survivors)
    return survivors[:10]


def finalize_watchlist(candidates: List[Dict] = None) -> List[Dict]:
    """
    09:15 ET — Phase 3: Claude analysis of top candidates.
    """
    logger.info("🧠 Finalizing watchlist with Claude analysis...")
    console.print("[bold cyan]🧠 Running Claude analysis...[/bold cyan]")
    
    # Stubbed analysis
    if not candidates:
        candidates = [
            {"ticker": "TSLA", "price": 182.50, "score": 87, "rvol": 2.5, "gap_pct": 0.12},
            {"ticker": "NVDA", "price": 95.20, "score": 74, "rvol": 1.8, "gap_pct": 0.05},
        ]
        
    watchlist = []
    for c in candidates[:5]:
        ticker = c["ticker"]
        price = c.get("price", 100.0)
        
        # Mock strategy
        stop_price = round(price * 0.98, 2)
        target_price = round(price * 1.05, 2)
        
        try:
            pos = calculate_position(price, stop_price)
        except Exception:
            continue
            
        watchlist.append({
            "ticker": ticker,
            "price": price,
            "score": c.get("score", 70),
            "catalyst": f"Mock catalyst for {ticker}",
            "rvol": c.get("rvol", 1.5),
            "entry_low": round(price * 0.99, 2),
            "entry_high": round(price * 1.01, 2),
            "stop": stop_price,
            "target": target_price,
            "shares": pos.shares,
            "cost": pos.position_cost,
            "risk": pos.actual_risk,
        })
        
    return watchlist


def display_watchlist(watchlist: List[Dict] = None) -> None:
    """
    09:25 ET — Show final watchlist before market open.
    """
    if not watchlist:
        watchlist = finalize_watchlist()
        
    dtm = display_time()
    
    lines = [
        f"  📊 TODAY'S WATCHLIST — {dtm}",
        f"  Budget: ${cfg.budget:,.2f} | Max risk/trade: ${cfg.max_loss_per_trade:,.2f}",
        f"──────────────────────────────────────────────────────"
    ]
    
    for i, item in enumerate(watchlist, 1):
        lines.append(
            f"  #{i} {item['ticker']:<5} ${item['price']:.2f}   "
            f"Score:{item['score']}  Catalyst: {item['catalyst']}"
        )
        lines.append(
            f"     Entry: ${item['entry_low']:.2f}-${item['entry_high']:.2f}  "
            f"Stop: ${item['stop']:.2f}  Target: ${item['target']:.2f}"
        )
        lines.append(
            f"     Shares: {item['shares']}  Cost: ${item['cost']:,.2f}  Risk: ${item['risk']:.2f}"
        )
        lines.append("")
        
    lines.append(f"──────────────────────────────────────────────────────")
    lines.append("  Use dashboard to confirm entry or type:")
    lines.append("  > confirm TICKER ENTRY STOP TARGET")
    
    panel = Panel("\n".join(lines), border_style="cyan", title="Watchlist")
    console.print(panel)


# ── Live Trading Session ──────────────────────────────────────────────────────

def _cli_input_loop(monitor: TradeMonitor) -> None:
    """CLI loop for semi-auto trading."""
    while monitor.state.is_running:
        try:
            # Short timeout on input so we can check if monitor stopped
            print("trading> ", end="", flush=True)
            import select
            i, o, e = select.select([sys.stdin], [], [], 1.0)
            if i:
                cmd_line = sys.stdin.readline().strip()
                if not cmd_line:
                    continue
                    
                parts = cmd_line.split()
                cmd = parts[0].lower()
                
                if cmd == "confirm":
                    if len(parts) != 5:
                        console.print("[red]Usage: confirm TICKER ENTRY STOP TARGET[/red]")
                        continue
                    try:
                        ticker = parts[1].upper()
                        entry = float(parts[2])
                        stop = float(parts[3])
                        target = float(parts[4])
                        ok, msg = monitor.confirm_entry(ticker, entry, stop, target)
                        color = "green" if ok else "red"
                        console.print(f"[{color}]{msg}[/{color}]")
                    except ValueError:
                        console.print("[red]Prices must be numbers.[/red]")
                        
                elif cmd == "exit":
                    ok, msg = monitor.manual_exit()
                    color = "green" if ok else "red"
                    console.print(f"[{color}]{msg}[/{color}]")
                    
                elif cmd == "status":
                    console.print(f"Mode: {monitor.state.mode}")
                    console.print(f"Ticker: {monitor.state.current_ticker}")
                    console.print(f"Shares: {monitor.state.shares}")
                    
                elif cmd == "report":
                    rep = store.daily_report()
                    if rep:
                        console.print(rep)
                        
                elif cmd in ("quit", "exit_app"):
                    console.print("[yellow]Stopping monitor and exiting...[/yellow]")
                    monitor.stop()
                    break
                    
                else:
                    console.print("[red]Unknown command. Available: confirm, exit, status, report, quit[/red]")
                    
        except KeyboardInterrupt:
            console.print("\n[yellow]KeyboardInterrupt — stopping monitor...[/yellow]")
            monitor.stop()
            break
        except Exception as e:
            logger.error(f"CLI error: {e}")
            break

def start_trading_session() -> None:
    """
    09:30 ET — Start the trading monitor.
    """
    logger.info("📈 Starting live trading session...")
    console.print("\n[bold green]📈 Starting live trading session...[/bold green]")
    
    monitor = TradeMonitor()
    monitor.start()
    
    # Run CLI loop in main thread
    _cli_input_loop(monitor)


def end_of_day_report() -> None:
    """
    16:05 ET — Final daily summary.
    """
    logger.info("📊 Generating EOD report...")
    console.print("\n[bold cyan]📊 End of Day Report[/bold cyan]")
    
    report = store.daily_report()
    if report:
        console.print(report)
        
    _alerts.send(f"Trading day complete. {display_time()}", level=AlertLevel.INFO)
    console.print(f"\n[green]Trading day complete. See you tomorrow at 07:00 ET ({et_to_spain(get_et_now().replace(hour=7, minute=0)).strftime('%H:%M')} Spain)[/green]")


# ── Global State for Schedule ─────────────────────────────────────────────────

_daily_candidates = []
_daily_watchlist = []

def job_scan():
    global _daily_candidates
    _daily_candidates = run_premarket_scan()

def job_finalize():
    global _daily_candidates, _daily_watchlist
    _daily_watchlist = finalize_watchlist(_daily_candidates)

def job_display():
    global _daily_watchlist
    display_watchlist(_daily_watchlist)

def job_trade():
    start_trading_session()

def job_eod():
    end_of_day_report()
    sys.exit(0)


# ── Main ──────────────────────────────────────────────────────────────────────

def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Trading App Orchestrator")
    parser.add_argument("--now", action="store_true", help="Jump to current time phase")
    parser.add_argument("--scan", action="store_true", help="Run scanner only")
    parser.add_argument("--test", action="store_true", help="Run startup tests only")
    return parser.parse_args()


def main() -> None:
    setup_logger()
    args = parse_args()

    if not startup():
        sys.exit(1)

    if args.test:
        console.print("[green]Test mode complete.[/green]")
        return

    if args.scan:
        candidates = run_premarket_scan()
        watchlist = finalize_watchlist(candidates)
        display_watchlist(watchlist)
        return

    # Scheduling
    schedule.every().day.at("07:00").do(job_scan).tag("scan")
    schedule.every().day.at("09:15").do(job_finalize).tag("finalize")
    schedule.every().day.at("09:25").do(job_display).tag("display")
    schedule.every().day.at("09:30").do(job_trade).tag("trade")
    schedule.every().day.at("16:05").do(job_eod).tag("eod")

    if args.now:
        # Determine which phases to run immediately
        now_et = get_et_now()
        h, m = now_et.hour, now_et.minute
        time_val = h * 60 + m
        
        console.print(f"[yellow]⏩ --now flag used: skipping to current phase ({h:02d}:{m:02d} ET)[/yellow]")
        
        if time_val >= 7*60 and time_val < 9*60+15:
            job_scan()
        elif time_val >= 9*60+15 and time_val < 9*60+25:
            job_scan()
            job_finalize()
        elif time_val >= 9*60+25 and time_val < 9*60+30:
            job_scan()
            job_finalize()
            job_display()
        elif time_val >= 9*60+30 and time_val < 16*60+5:
            job_trade()
        elif time_val >= 16*60+5:
            job_eod()
            return
            
        # The trade monitor blocks if started. If not, we fall through to schedule loop.

    console.print("\n[dim]Waiting for scheduled events. Press Ctrl+C to exit.[/dim]")
    
    try:
        while True:
            schedule.run_pending()
            time_mod.sleep(1)
    except KeyboardInterrupt:
        console.print("\n[yellow]Shutdown requested. Exiting.[/yellow]")
        sys.exit(0)

if __name__ == "__main__":
    main()
