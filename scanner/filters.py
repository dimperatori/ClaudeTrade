"""
scanner/filters.py — Phase 1 Scanner Filtering

Applies hard filter layer that eliminates stocks from the universe before scoring.
"""

import time
import logging
from dataclasses import dataclass
from typing import Optional

from rich.console import Console
from rich.table import Table
from rich.progress import Progress, SpinnerColumn, TextColumn, BarColumn, TaskProgressColumn

from config import cfg
from trading.etrade_client import ETradeClient
from data.web_scraper import get_finviz_data
from strategy.signals import calculate_rvol, global_cache, get_premarket_data
from utils.market_hours import get_et_now, display_time

logger = logging.getLogger(__name__)


# ── Core Dataclasses ──────────────────────────────────────────────────────────

@dataclass
class FilterResult:
    ticker: str
    passed: bool
    price: float
    
    avg_volume: int
    premarket_volume: int
    spread: float
    spread_pct: float
    rvol: float
    gap_pct: float
    float_shares_M: float
    has_earnings_today: bool
    
    reject_reason: str
    failed_filter: Optional[str]
    filtered_at: str

@dataclass
class FilterSummary:
    run_at: str
    total_candidates: int
    passed: int
    failed: int
    results: list[FilterResult]
    passed_tickers: list[str]
    elapsed_seconds: float


# ── Filter Rules ──────────────────────────────────────────────────────────────

FILTER_RULES = {
    'price_min': cfg.filter_price_min,
    'price_max': cfg.filter_price_max,
    'avg_daily_volume': cfg.filter_avg_volume_min,
    'premarket_volume': cfg.filter_premarket_volume_min,
    'spread_max': cfg.filter_spread_max,
    'rvol_min': cfg.filter_rvol_min,
    'exclude_earnings': cfg.filter_exclude_earnings,
    'gap_up_max': cfg.filter_gap_up_max,
    'gap_down_max': cfg.filter_gap_down_max,
}


# ── Caches and Globals ────────────────────────────────────────────────────────

# Cache web_scraper results during the run.
_scraper_cache = {}


# ── Core Functions ────────────────────────────────────────────────────────────

def apply_filters(
    ticker: str,
    price: Optional[float] = None,
    client: Optional[ETradeClient] = None
) -> FilterResult:
    """
    Apply ALL hard filters to a single ticker. Stop at first failure.
    """
    now_et = get_et_now()
    
    res = FilterResult(
        ticker=ticker, passed=False, price=0.0,
        avg_volume=0, premarket_volume=0, spread=0.0, spread_pct=0.0,
        rvol=0.0, gap_pct=0.0, float_shares_M=0.0, has_earnings_today=False,
        reject_reason="", failed_filter=None, filtered_at=now_et.isoformat()
    )
    
    try:
        # 1. Fetch Quote Data
        if client is None:
            client = ETradeClient()
            if not client.is_authenticated():
                client.authenticate()
                
        quotes = client.get_quotes([ticker])
        if not quotes:
            res.failed_filter = 'data_unavailable'
            res.reject_reason = f"No quote data available for {ticker}"
            return res
            
        quote = quotes[0]
        res.price = quote.get('last_price', 0.0)
        res.spread = quote.get('spread', 0.0)
        res.spread_pct = (res.spread / res.price) if res.price > 0 else 0.0
        
        prev_close = quote.get('prev_close', 0.0)
        if prev_close > 0:
            res.gap_pct = (res.price - prev_close) / prev_close
            
        current_volume = quote.get('volume', 0)
        
        # Check 1: PRICE RANGE
        if res.price < cfg.filter_price_min:
            res.failed_filter = 'price_range'
            res.reject_reason = f"Price ${res.price:.2f} below min ${cfg.filter_price_min:.2f}"
            return res
        if res.price > cfg.filter_price_max:
            res.failed_filter = 'price_range'
            res.reject_reason = f"Price ${res.price:.2f} exceeds max ${cfg.filter_price_max:.2f}"
            return res
            
        # 2. Web Scraper Data (Earnings, Avg Volume)
        if ticker not in _scraper_cache:
            _scraper_cache[ticker] = get_finviz_data(ticker)
        web_data = _scraper_cache[ticker]
        
        res.avg_volume = web_data.get('avg_volume', 0)
        res.float_shares_M = web_data.get('float_shares_M', 0.0)
        res.has_earnings_today = web_data.get('has_earnings_today', False)
        
        # Check 2: EARNINGS TODAY
        if cfg.filter_exclude_earnings and res.has_earnings_today:
            res.failed_filter = 'earnings_today'
            res.reject_reason = "Earnings today — binary risk excluded"
            return res
            
        # Check 3: GAP CHECK
        if res.gap_pct > cfg.filter_gap_up_max:
            res.failed_filter = 'gap_too_large'
            res.reject_reason = f"Gap up {res.gap_pct:.1%} exceeds max {cfg.filter_gap_up_max:.1%}"
            return res
        if res.gap_pct < -cfg.filter_gap_down_max:
            res.failed_filter = 'gap_too_large'
            res.reject_reason = f"Gap down {res.gap_pct:.1%} exceeds max {-cfg.filter_gap_down_max:.1%}"
            return res
            
        # Check 4: AVG VOLUME
        if res.avg_volume < cfg.filter_avg_volume_min:
            res.failed_filter = 'avg_volume'
            res.reject_reason = f"Avg vol {res.avg_volume:,} below min {cfg.filter_avg_volume_min:,}"
            return res
            
        # 5. Premarket Volume
        pm_data = get_premarket_data(ticker)
        res.premarket_volume = pm_data.get('premarket_volume', 0)
        
        # Check 5: PREMARKET VOLUME
        if res.premarket_volume < cfg.filter_premarket_volume_min:
            res.failed_filter = 'premarket_volume'
            res.reject_reason = f"Pre-mkt vol {res.premarket_volume:,} below min {cfg.filter_premarket_volume_min:,}"
            return res
            
        # Check 6: SPREAD
        if res.spread > cfg.filter_spread_max:
            res.failed_filter = 'spread'
            res.reject_reason = f"Spread ${res.spread:.2f} exceeds max ${cfg.filter_spread_max:.2f}"
            return res
            
        # 7. RVOL Calculation
        import pandas as pd
        history_df = global_cache.get_history(ticker)
        if history_df is None:
            import yfinance as yf
            df = yf.download(ticker, period="30d", interval="1d", progress=False)
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = df.columns.droplevel(1)
            history_df = df
            global_cache.set_history(ticker, history_df)
            
        res.rvol = calculate_rvol(ticker, current_volume + res.premarket_volume, now_et, history_df)
        
        # Check 7: RVOL
        if res.rvol < cfg.filter_rvol_min:
            res.failed_filter = 'rvol'
            res.reject_reason = f"RVOL {res.rvol:.1f}x below minimum {cfg.filter_rvol_min:.1f}x"
            return res
            
        # ALL PASSED
        res.passed = True
        res.reject_reason = ""
        res.failed_filter = None
        
    except Exception as e:
        logger.warning(f"Data fetch error for {ticker}: {e}")
        res.failed_filter = 'data_unavailable'
        res.reject_reason = f"Exception during filter checks: {e}"
        
    return res


def run_filters(tickers: list[str]) -> FilterSummary:
    """
    Apply filters to all tickers.
    """
    start_time = time.time()
    
    client = ETradeClient()
    if not client.is_authenticated():
        try:
            client.authenticate()
        except Exception as e:
            logger.error(f"Failed to authenticate ETradeClient: {e}")
            
    results = []
    passed_tickers = []
    
    rule_str = (
        f"Filter rules: price ${cfg.filter_price_min}-${cfg.filter_price_max}, "
        f"avg_vol>{cfg.filter_avg_volume_min:,}, spread<${cfg.filter_spread_max}, "
        f"RVOL>{cfg.filter_rvol_min}x, no earnings: {cfg.filter_exclude_earnings}, "
        f"gap up<{cfg.filter_gap_up_max:.0%}, gap down<{cfg.filter_gap_down_max:.0%}"
    )
    logger.info(rule_str)
    
    console = Console()
    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        console=console
    ) as progress:
        
        task = progress.add_task("Filtering universe...", total=len(tickers))
        
        for ticker in tickers:
            res = apply_filters(ticker, client=client)
            results.append(res)
            
            progress.console.print(display_filter_result(res))
            
            if res.passed:
                passed_tickers.append(ticker)
                logger.info(f"PASS: {ticker}")
            else:
                logger.info(f"FAIL: {ticker} - {res.reject_reason}")
                
            progress.advance(task)
            
            # Rate limit respect
            time.sleep(0.5)

    elapsed = time.time() - start_time
    
    return FilterSummary(
        run_at=get_et_now().isoformat(),
        total_candidates=len(tickers),
        passed=len(passed_tickers),
        failed=len(tickers) - len(passed_tickers),
        results=results,
        passed_tickers=passed_tickers,
        elapsed_seconds=elapsed
    )


# ── Display Functions ─────────────────────────────────────────────────────────

def display_filter_result(result: FilterResult) -> str:
    """
    Single line summary for progress display during scan.
    """
    if result.passed:
        return f"  ✅ {result.ticker:<5} ${result.price:<7.2f} RVOL:{result.rvol:<4.1f}x  Spread:${result.spread:<4.2f}  → [green]PASS[/green]"
    else:
        return f"  ❌ {result.ticker:<5} ${result.price:<7.2f} {result.reject_reason} → [dim red]FAIL[/dim red]"


def display_filter_summary(summary: FilterSummary) -> None:
    """
    Rich table showing full filter results.
    """
    console = Console()
    
    time_str = summary.run_at.split('T')[1][:5]
    spain_time = display_time().split('|')[1].strip() if '|' in display_time() else ""
    
    table = Table(title=f"🔍 FILTER RESULTS — {time_str} ET | {spain_time}", show_lines=False)
    table.add_column("Ticker", style="bold")
    table.add_column("Result")
    table.add_column("Price", justify="right")
    table.add_column("RVOL", justify="right")
    table.add_column("Spread", justify="right")
    table.add_column("Reason", style="dim")
    
    for res in summary.results:
        if res.passed:
            table.add_row(
                f"[green]{res.ticker}[/green]", 
                "[green]✅ PASS[/green]", 
                f"${res.price:.2f}", 
                f"{res.rvol:.1f}x", 
                f"${res.spread:.2f}", 
                ""
            )
        else:
            table.add_row(
                f"[dim]{res.ticker}[/dim]", 
                "[dim red]❌ FAIL[/dim red]", 
                f"${res.price:.2f}", 
                f"{res.rvol:.1f}x", 
                f"${res.spread:.2f}", 
                res.failed_filter.replace('_', ' ').title() if res.failed_filter else "Unknown"
            )
            
    console.print(table)
    console.print(f"  [green]✅ Passed: {summary.passed}[/green]   [red]❌ Failed: {summary.failed}[/red]")
    console.print(f"  [bold]Advancing to scoring:[/bold] {' '.join(summary.passed_tickers)}")


def get_failure_breakdown(summary: FilterSummary) -> dict:
    """
    Return count of failures per filter type.
    """
    breakdown = {}
    for res in summary.results:
        if not res.passed and res.failed_filter:
            breakdown[res.failed_filter] = breakdown.get(res.failed_filter, 0) + 1
    return breakdown


# ── Testing ───────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    test_universe = [
        'TSLA',   # should pass — liquid, active
        'NVDA',   # should pass — liquid, active  
        'AAPL',   # may fail — price check
        'AMZN',   # should fail — price too high
        'GME',    # interesting — check spread/volume
        'AMC',    # interesting — check all filters
        'SPY',    # should fail — price too high
        'SNDL',   # low price — check volume
        'PLTR',   # borderline — check spread
        'AMD',    # should pass — liquid, active
    ]
    
    print(f"Running filter test — {display_time()}")
    print(f"Active filters: {FILTER_RULES}")
    
    summary = run_filters(test_universe)
    display_filter_summary(summary)
    
    breakdown = get_failure_breakdown(summary)
    print(f"\nFailure breakdown: {breakdown}")
    print(f"Advancing to scoring: {summary.passed_tickers}")
