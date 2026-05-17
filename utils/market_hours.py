"""
utils/market_hours.py — Market Hours & Timezone Utilities

CRITICAL: The developer is in Spain (CET/CEST timezone).
The app must always operate in US Eastern Time (ET) for all
market hours logic, regardless of the local system clock.

# Spain (CET)  = ET + 6 hours (winter)
# Spain (CEST) = ET + 6 hours (summer — Spain and US DST overlap is complex)
# NOTE: Spain and US do NOT change clocks on the same date.
# There are ~2 week windows per year where the offset is ET + 5h or ET + 7h.
# This is why we ALWAYS use pytz — never hardcode the offset.
"""

from datetime import datetime, time
import pytz
from rich.console import Console

from config import cfg

console = Console()

# Timezone Constants
ET_ZONE = pytz.timezone("US/Eastern")
SPAIN_ZONE = pytz.timezone("Europe/Madrid")

def _parse_time(time_str: str) -> time:
    """Parse 'HH:MM' string from config into datetime.time."""
    parts = time_str.split(":")
    return time(int(parts[0]), int(parts[1]))

# Market Session Times (ET)
MARKET_OPEN = time(9, 30)
MARKET_CLOSE = time(16, 0)
PREMARKET_START = time(7, 0)
EOD_SOFT_CLOSE = _parse_time(cfg.eod_close_start)
EOD_FORCE_CLOSE = _parse_time(cfg.eod_close_force)
SCAN_START = _parse_time(cfg.scan_start_time)

# ── Core Functions ────────────────────────────────────────────────────────────

def get_et_now() -> datetime:
    """Always returns current time in US/Eastern timezone."""
    return datetime.now(ET_ZONE)

def to_et(dt: datetime) -> datetime:
    """Convert any datetime to US/Eastern."""
    if dt.tzinfo is None:
        raise ValueError("Datetime must be timezone-aware")
    return dt.astimezone(ET_ZONE)

def spain_to_et(dt: datetime) -> datetime:
    """Convert Spain local time (Europe/Madrid) to ET."""
    if dt.tzinfo is None:
        dt = SPAIN_ZONE.localize(dt)
    return dt.astimezone(ET_ZONE)

def et_to_spain(dt: datetime) -> datetime:
    """Convert ET to Spain local time — for display to user."""
    if dt.tzinfo is None:
        dt = ET_ZONE.localize(dt)
    return dt.astimezone(SPAIN_ZONE)

def is_market_day() -> bool:
    """True if today is a weekday (basic check, no holiday calendar)."""
    # 0 = Monday, 4 = Friday
    return get_et_now().weekday() < 5

def is_market_open() -> bool:
    """True if US market is currently open (9:30–16:00 ET, weekdays)."""
    if not is_market_day():
        return False
    now_et = get_et_now().time()
    return MARKET_OPEN <= now_et < MARKET_CLOSE

def is_premarket() -> bool:
    """True if in pre-market window (07:00–09:30 ET)."""
    if not is_market_day():
        return False
    now_et = get_et_now().time()
    return PREMARKET_START <= now_et < MARKET_OPEN

def minutes_to_open() -> int:
    """Minutes until market opens. Negative if already open."""
    now_et = get_et_now()
    open_dt = now_et.replace(
        hour=MARKET_OPEN.hour, minute=MARKET_OPEN.minute, second=0, microsecond=0
    )
    diff = open_dt - now_et
    return int(diff.total_seconds() // 60)

def minutes_to_close() -> int:
    """Minutes until market closes. Negative if already closed."""
    now_et = get_et_now()
    close_dt = now_et.replace(
        hour=MARKET_CLOSE.hour, minute=MARKET_CLOSE.minute, second=0, microsecond=0
    )
    diff = close_dt - now_et
    return int(diff.total_seconds() // 60)

def should_run_scanner() -> bool:
    """True if current ET time is between scan start time and 09:30."""
    if not is_market_day():
        return False
    now_et = get_et_now().time()
    return SCAN_START <= now_et < MARKET_OPEN

def should_close_positions() -> bool:
    """True if current ET time is >= soft EOD close time."""
    if not is_market_day():
        return False
    now_et = get_et_now().time()
    return now_et >= EOD_SOFT_CLOSE and now_et < MARKET_CLOSE

def should_force_close() -> bool:
    """True if current ET time is >= hard EOD close time."""
    if not is_market_day():
        return False
    now_et = get_et_now().time()
    return now_et >= EOD_FORCE_CLOSE and now_et < MARKET_CLOSE

def display_time() -> str:
    """
    Returns human-readable dual time string for the developer.
    Example: '15:32 ET  |  21:32 Spain'
    Always show both so developer always knows what time it is in NY.
    """
    now_et = get_et_now()
    now_spain = et_to_spain(now_et)
    return f"{now_et.strftime('%H:%M')} ET  |  {now_spain.strftime('%H:%M')} Spain"

if __name__ == "__main__":
    from rich.table import Table

    now_et = get_et_now()
    now_spain = et_to_spain(now_et)

    console.print(f"\n[bold cyan]🕒 Market Timezone Status[/bold cyan]")
    
    # Time comparison table
    time_table = Table(show_header=True, header_style="bold magenta")
    time_table.add_column("Location")
    time_table.add_column("Current Time")
    time_table.add_column("Timezone")
    
    time_table.add_row("US/Eastern (Market)", now_et.strftime('%Y-%m-%d %H:%M:%S'), str(ET_ZONE))
    time_table.add_row("Spain (Developer)", now_spain.strftime('%Y-%m-%d %H:%M:%S'), str(SPAIN_ZONE))
    console.print(time_table)

    # Status flags
    status = []
    if is_market_open():
        status.append("[green]Market is OPEN[/green]")
    elif is_premarket():
        status.append("[yellow]Market is in PRE-MARKET[/yellow]")
    else:
        status.append("[red]Market is CLOSED[/red]")

    if not is_market_day():
        status.append("[red]Today is NOT a trading day[/red]")
        
    console.print(f"\n[bold]Current Status:[/bold] {' - '.join(status)}")
    console.print(f"Display Time String: [cyan]{display_time()}[/cyan]\n")

    # Metrics table
    metrics_table = Table(show_header=True, header_style="bold blue")
    metrics_table.add_column("Metric")
    metrics_table.add_column("Value")
    
    metrics_table.add_row("Minutes to open", str(minutes_to_open()))
    metrics_table.add_row("Minutes to close", str(minutes_to_close()))
    metrics_table.add_row("Should run scanner", str(should_run_scanner()))
    metrics_table.add_row("Should close positions", str(should_close_positions()))
    metrics_table.add_row("Should force close", str(should_force_close()))
    
    console.print(metrics_table)
    console.print()
