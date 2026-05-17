"""
scanner/filters.py — Market Data Filtering

Applies risk and strategy criteria to a universe of tickers.
Uses config.py rules to determine which stocks are viable candidates.

Usage:
    from scanner.filters import run_filters
    results = run_filters(["AAPL", "MSFT", "TSLA"])
"""

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import List

import pytz

from config import cfg
from trading.etrade_client import ETradeClient

logger = logging.getLogger(__name__)

@dataclass
class FilterResult:
    passed: bool
    ticker: str
    price: float
    rvol: float
    spread: float
    gap_pct: float
    reject_reason: str


def calculate_rvol(volume: int, avg_volume: int) -> float:
    """
    Calculate relative volume (RVOL) based on time of day.
    Assumes standard market hours (09:30 to 16:00 ET, 390 mins).
    """
    if avg_volume <= 0:
        return 0.0

    now_et = datetime.now(pytz.timezone("US/Eastern"))
    open_time = now_et.replace(hour=9, minute=30, second=0, microsecond=0)
    
    # Minutes elapsed since market open
    elapsed_mins = (now_et - open_time).total_seconds() / 60.0
    
    if elapsed_mins <= 0:
        # Premarket: Just use raw volume vs average to prevent division by zero,
        # or assume 1 minute passed if we want extreme rvol mapping.
        # Typically premarket RVOL is calculated differently, but we'll use a 
        # small baseline fraction to allow passing the premarket minimums.
        elapsed_mins = 1.0  

    # Cap at 390 minutes (end of regular session)
    elapsed_mins = min(max(elapsed_mins, 1.0), 390.0)
    
    fraction_of_day = elapsed_mins / 390.0
    expected_volume = avg_volume * fraction_of_day
    
    if expected_volume <= 0:
        return 0.0
        
    return round(volume / expected_volume, 2)


def run_filters(tickers: List[str]) -> List[FilterResult]:
    """
    Fetch quotes and apply hard filters to a list of tickers.
    
    Args:
        tickers: List of ticker symbols to check.
        
    Returns:
        List of FilterResult objects for each ticker.
    """
    if not tickers:
        return []

    client = ETradeClient()
    if not client.is_authenticated():
        client.authenticate()

    logger.info(f"Running filters on {len(tickers)} tickers...")
    quotes = client.get_quotes(tickers)
    
    results: List[FilterResult] = []
    
    for quote in quotes:
        ticker = quote.get("symbol", "")
        price = quote.get("last_price", 0.0)
        volume = quote.get("volume", 0)
        avg_volume = quote.get("avg_volume", 0)
        spread = quote.get("spread", 0.0)
        prev_close = quote.get("prev_close", 0.0)
        
        # Calculate derived metrics
        gap_pct = ((price - prev_close) / prev_close) if prev_close > 0 else 0.0
        rvol = calculate_rvol(volume, avg_volume)
        
        # Start validation
        passed = False
        reason = ""
        
        if not (cfg.filter_price_min <= price <= cfg.filter_price_max):
            reason = f"Price {price} outside range [{cfg.filter_price_min}, {cfg.filter_price_max}]"
        elif avg_volume < cfg.filter_avg_volume_min:
            reason = f"Avg Vol {avg_volume:,} < {cfg.filter_avg_volume_min:,}"
        elif volume < cfg.filter_premarket_volume_min:
            reason = f"Vol {volume:,} < min {cfg.filter_premarket_volume_min:,}"
        elif spread > cfg.filter_spread_max:
            reason = f"Spread {spread} > {cfg.filter_spread_max}"
        elif rvol < cfg.filter_rvol_min:
            reason = f"RVOL {rvol} < {cfg.filter_rvol_min}"
        # TODO: Filter earnings
        # elif cfg.filter_exclude_earnings and has_earnings_today(ticker):
        #     reason = "Earnings today"
        elif gap_pct > 0 and gap_pct > cfg.filter_gap_up_max:
            reason = f"Gap Up {gap_pct:.1%} > {cfg.filter_gap_up_max:.1%}"
        elif gap_pct < 0 and abs(gap_pct) > cfg.filter_gap_down_max:
            reason = f"Gap Down {abs(gap_pct):.1%} > {cfg.filter_gap_down_max:.1%}"
        else:
            passed = True
            
        results.append(FilterResult(
            passed=passed,
            ticker=ticker,
            price=price,
            rvol=rvol,
            spread=spread,
            gap_pct=round(gap_pct, 4),
            reject_reason=reason
        ))
        
    return results


if __name__ == "__main__":
    from rich.console import Console
    from rich.table import Table

    logging.basicConfig(level=logging.WARNING)
    console = Console()
    
    test_tickers = ["AAPL", "MSFT", "TSLA"]
    console.print(f"\n[bold cyan]🧪 Testing Scanner Filters on: {', '.join(test_tickers)}[/bold cyan]\n")
    
    filter_results = run_filters(test_tickers)
    
    table = Table(title="Filter Results")
    table.add_column("Ticker", style="cyan")
    table.add_column("Passed", style="bold")
    table.add_column("Price", justify="right")
    table.add_column("Gap %", justify="right")
    table.add_column("RVOL", justify="right")
    table.add_column("Spread", justify="right")
    table.add_column("Reason", style="dim")
    
    for res in filter_results:
        status_color = "[green]✅ PASS[/green]" if res.passed else "[red]❌ FAIL[/red]"
        table.add_row(
            res.ticker,
            status_color,
            f"${res.price:.2f}",
            f"{res.gap_pct:.2%}",
            f"{res.rvol:.2f}",
            f"${res.spread:.2f}",
            res.reject_reason
        )
        
    console.print(table)
    console.print("\n")
