"""
data/store.py — SQLite Persistence Layer

Handles all database operations for the trading application.
Stores trades, daily P&L, scan results, and warnings.
All timestamps are strictly US/Eastern Time (ET).
"""

import sqlite3
import os
import logging
from contextlib import contextmanager
from typing import List, Dict, Optional, Any
from pathlib import Path

from rich.console import Console
from rich.table import Table

from config import cfg
from utils.market_hours import get_et_now, et_to_spain

logger = logging.getLogger(__name__)
console = Console()

# Ensure log directory exists
db_dir = Path(cfg.log_dir)
db_dir.mkdir(parents=True, exist_ok=True)
DB_PATH = str(db_dir / "trading.db")


@contextmanager
def get_db():
    """Context manager for SQLite database connection."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception as e:
        conn.rollback()
        logger.error(f"Database error: {e}")
        raise
    finally:
        conn.close()


def init_db() -> None:
    """Initialize database tables if they do not exist."""
    with get_db() as conn:
        cursor = conn.cursor()
        
        cursor.execute("""
        CREATE TABLE IF NOT EXISTS trades (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            date            TEXT NOT NULL,
            ticker          TEXT NOT NULL,
            direction       TEXT NOT NULL,
            entry_price     REAL NOT NULL,
            exit_price      REAL,
            shares          INTEGER NOT NULL,
            position_cost   REAL NOT NULL,
            stop_price      REAL NOT NULL,
            target_price    REAL NOT NULL,
            risk_amount     REAL NOT NULL,
            pnl             REAL,
            pnl_pct         REAL,
            status          TEXT NOT NULL,
            entry_time      TEXT NOT NULL,
            exit_time       TEXT,
            exit_reason     TEXT,
            catalyst        TEXT,
            score           INTEGER,
            notes           TEXT
        )
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS daily_pnl (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            date            TEXT NOT NULL UNIQUE,
            starting_budget REAL NOT NULL,
            ending_budget   REAL,
            total_trades    INTEGER DEFAULT 0,
            winning_trades  INTEGER DEFAULT 0,
            losing_trades   INTEGER DEFAULT 0,
            gross_pnl       REAL DEFAULT 0.0,
            best_trade_pnl  REAL,
            worst_trade_pnl REAL,
            win_rate        REAL,
            created_at      TEXT NOT NULL
        )
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS scan_results (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            date            TEXT NOT NULL,
            scan_time       TEXT NOT NULL,
            ticker          TEXT NOT NULL,
            rank            INTEGER,
            score           INTEGER,
            price           REAL,
            rvol            REAL,
            gap_pct         REAL,
            catalyst        TEXT,
            entry_zone_low  REAL,
            entry_zone_high REAL,
            stop_price      REAL,
            target_price    REAL,
            was_traded      INTEGER DEFAULT 0
        )
        """)

        cursor.execute("""
        CREATE TABLE IF NOT EXISTS warnings (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp       TEXT NOT NULL,
            level           TEXT NOT NULL,
            daily_pnl       REAL NOT NULL,
            message         TEXT NOT NULL,
            acknowledged    INTEGER DEFAULT 0
        )
        """)


# ── Trade Operations ──────────────────────────────────────────────────────────

def open_trade(ticker: str, direction: str, entry_price: float, shares: int, 
               position_cost: float, stop_price: float, target_price: float,
               risk_amount: float, catalyst: str, score: int) -> int:
    """Insert new trade, return trade id."""
    now_et = get_et_now()
    date_str = now_et.strftime('%Y-%m-%d')
    time_str = now_et.isoformat()
    
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO trades (
                date, ticker, direction, entry_price, shares, position_cost, 
                stop_price, target_price, risk_amount, status, entry_time, 
                catalyst, score
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            date_str, ticker, direction, entry_price, shares, position_cost,
            stop_price, target_price, risk_amount, 'open', time_str,
            catalyst, score
        ))
        return cursor.lastrowid


def _update_daily_pnl_stats(date_str: str, conn: sqlite3.Connection) -> None:
    """Recalculate and update daily_pnl stats for a specific date."""
    cursor = conn.cursor()
    cursor.execute("""
        SELECT pnl FROM trades WHERE date = ? AND status IN ('closed', 'stopped')
    """, (date_str,))
    
    trades = cursor.fetchall()
    total_trades = len(trades)
    
    if total_trades == 0:
        return
        
    pnls = [t['pnl'] for t in trades if t['pnl'] is not None]
    
    winning_trades = sum(1 for p in pnls if p > 0)
    losing_trades = sum(1 for p in pnls if p <= 0)
    gross_pnl = sum(pnls)
    best_trade_pnl = max(pnls) if pnls else 0.0
    worst_trade_pnl = min(pnls) if pnls else 0.0
    win_rate = winning_trades / total_trades if total_trades > 0 else 0.0
    
    cursor.execute("""
        UPDATE daily_pnl 
        SET total_trades = ?, winning_trades = ?, losing_trades = ?,
            gross_pnl = ?, best_trade_pnl = ?, worst_trade_pnl = ?,
            win_rate = ?, ending_budget = starting_budget + ?
        WHERE date = ?
    """, (
        total_trades, winning_trades, losing_trades, gross_pnl,
        best_trade_pnl, worst_trade_pnl, win_rate, gross_pnl, date_str
    ))


def close_trade(trade_id: int, exit_price: float, exit_reason: str) -> Dict[str, Any]:
    """
    Close trade, calculate P&L, update daily_pnl.
    Returns trade summary dict.
    """
    now_et = get_et_now()
    time_str = now_et.isoformat()
    
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM trades WHERE id = ?", (trade_id,))
        trade = cursor.fetchone()
        
        if not trade:
            raise ValueError(f"Trade {trade_id} not found.")
            
        if trade['status'] != 'open':
            raise ValueError(f"Trade {trade_id} is already {trade['status']}.")
            
        entry_price = trade['entry_price']
        shares = trade['shares']
        direction = trade['direction']
        
        if direction == 'long':
            pnl = (exit_price - entry_price) * shares
        else:
            pnl = (entry_price - exit_price) * shares
            
        pnl_pct = (pnl / cfg.budget) * 100
        
        # Determine specific close status based on reason if needed, 
        # but prompt says status = 'closed', 'stopped'
        status = 'stopped' if exit_reason == 'stop' else 'closed'
        
        cursor.execute("""
            UPDATE trades 
            SET exit_price = ?, pnl = ?, pnl_pct = ?, status = ?, 
                exit_time = ?, exit_reason = ?
            WHERE id = ?
        """, (exit_price, pnl, pnl_pct, status, time_str, exit_reason, trade_id))
        
        # Update daily metrics
        _update_daily_pnl_stats(trade['date'], conn)
        
        cursor.execute("SELECT * FROM trades WHERE id = ?", (trade_id,))
        updated_trade = dict(cursor.fetchone())
        return updated_trade


def update_stop(trade_id: int, new_stop: float) -> None:
    """Update stop price on an open trade."""
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("UPDATE trades SET stop_price = ? WHERE id = ?", (new_stop, trade_id))


def get_open_trade() -> Optional[Dict[str, Any]]:
    """Return the currently open trade or None."""
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM trades WHERE status = 'open' ORDER BY id DESC LIMIT 1")
        row = cursor.fetchone()
        return dict(row) if row else None


def get_trade(trade_id: int) -> Optional[Dict[str, Any]]:
    """Return a trade by id."""
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM trades WHERE id = ?", (trade_id,))
        row = cursor.fetchone()
        return dict(row) if row else None


# ── Daily P&L Operations ──────────────────────────────────────────────────────

def get_daily_pnl(date: str = None) -> Optional[Dict[str, Any]]:
    """Get P&L for a date (default today ET)."""
    if date is None:
        date = get_et_now().strftime('%Y-%m-%d')
        
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM daily_pnl WHERE date = ?", (date,))
        row = cursor.fetchone()
        return dict(row) if row else None


def get_daily_loss(date: str = None) -> float:
    """Return today's total P&L. Returns negative number if losing."""
    pnl_record = get_daily_pnl(date)
    if pnl_record and pnl_record['gross_pnl'] is not None:
        return float(pnl_record['gross_pnl'])
    return 0.0


def initialize_day() -> None:
    """Create daily_pnl record for today if it doesn't exist."""
    now_et = get_et_now()
    date_str = now_et.strftime('%Y-%m-%d')
    time_str = now_et.isoformat()
    
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM daily_pnl WHERE date = ?", (date_str,))
        if not cursor.fetchone():
            cursor.execute("""
                INSERT INTO daily_pnl (date, starting_budget, ending_budget, created_at)
                VALUES (?, ?, ?, ?)
            """, (date_str, cfg.budget, cfg.budget, time_str))


# ── Scanner Operations ────────────────────────────────────────────────────────

def save_scan_results(results: List[Dict[str, Any]]) -> None:
    """Save top 5 scanner results for today."""
    now_et = get_et_now()
    date_str = now_et.strftime('%Y-%m-%d')
    time_str = now_et.isoformat()
    
    with get_db() as conn:
        cursor = conn.cursor()
        for idx, res in enumerate(results[:5]):
            cursor.execute("""
                INSERT INTO scan_results (
                    date, scan_time, ticker, rank, score, price, rvol, gap_pct,
                    catalyst, entry_zone_low, entry_zone_high, stop_price, target_price
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                date_str, time_str, res.get('ticker'), idx + 1, res.get('score'),
                res.get('price'), res.get('rvol'), res.get('gap_pct'),
                res.get('catalyst'), res.get('entry_zone_low'), res.get('entry_zone_high'),
                res.get('stop_price'), res.get('target_price')
            ))


def mark_ticker_traded(ticker: str, date: str = None) -> None:
    """Mark a scan result as actually traded."""
    if date is None:
        date = get_et_now().strftime('%Y-%m-%d')
        
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            UPDATE scan_results SET was_traded = 1 
            WHERE ticker = ? AND date = ?
        """, (ticker, date))


# ── Warning Operations ────────────────────────────────────────────────────────

def log_warning(level: str, daily_pnl: float, message: str) -> None:
    """Log a daily loss warning."""
    time_str = get_et_now().isoformat()
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO warnings (timestamp, level, daily_pnl, message)
            VALUES (?, ?, ?, ?)
        """, (time_str, level, daily_pnl, message))


# ── Reporting ─────────────────────────────────────────────────────────────────

def daily_report(date: str = None) -> str:
    """Generate formatted daily P&L report string."""
    now_et = get_et_now()
    now_spain = et_to_spain(now_et)
    
    if date is None:
        date = now_et.strftime('%Y-%m-%d')
        
    pnl_record = get_daily_pnl(date)
    if not pnl_record:
        return f"[yellow]No P&L data found for {date}[/yellow]"
        
    table = Table(
        title=f"Daily P&L Report: {date} (ET) | {now_spain.strftime('%Y-%m-%d')} (Spain)", 
        show_header=False
    )
    
    table.add_column("Metric", style="cyan")
    table.add_column("Value", style="bold")
    
    gross_pnl = pnl_record['gross_pnl']
    pnl_color = "green" if gross_pnl > 0 else "red" if gross_pnl < 0 else "white"
    
    table.add_row("Starting Budget", f"${pnl_record['starting_budget']:,.2f}")
    table.add_row("Ending Budget", f"${pnl_record['ending_budget']:,.2f}")
    table.add_row("Gross P&L", f"[{pnl_color}]${gross_pnl:,.2f}[/{pnl_color}]")
    table.add_row("Total Trades", str(pnl_record['total_trades']))
    table.add_row("Winning Trades", f"[green]{pnl_record['winning_trades']}[/green]")
    table.add_row("Losing Trades", f"[red]{pnl_record['losing_trades']}[/red]")
    win_rate = pnl_record['win_rate'] or 0.0
    table.add_row("Win Rate", f"{win_rate * 100:.1f}%")
    table.add_row("Best Trade", f"[green]${pnl_record['best_trade_pnl'] or 0.0:,.2f}[/green]")
    table.add_row("Worst Trade", f"[red]${pnl_record['worst_trade_pnl'] or 0.0:,.2f}[/red]")

    from rich.console import Console
    import io
    cons = Console(file=io.StringIO(), force_terminal=True)
    cons.print(table)
    return cons.file.getvalue()


def trade_history(days: int = 30) -> List[Dict[str, Any]]:
    """Return last N days of trades."""
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT * FROM trades 
            WHERE date >= date('now', ?)
            ORDER BY id DESC
        """, (f"-{days} days",))
        return [dict(row) for row in cursor.fetchall()]


def reset_day(date: str = None) -> None:
    """Testing utility: deletes today's records."""
    if date is None:
        date = get_et_now().strftime('%Y-%m-%d')
        
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM trades WHERE date = ?", (date,))
        cursor.execute("DELETE FROM daily_pnl WHERE date = ?", (date,))
        cursor.execute("DELETE FROM scan_results WHERE date = ?", (date,))


if __name__ == "__main__":
    console.print("[bold cyan]Initializing Database...[/bold cyan]")
    init_db()
    initialize_day()
    
    # Show report
    console.print(daily_report())
    
    # Show last 5 trades
    history = trade_history(days=1)
    if history:
        trades_table = Table(title="Recent Trades")
        trades_table.add_column("ID", style="dim")
        trades_table.add_column("Ticker", style="cyan")
        trades_table.add_column("Direction")
        trades_table.add_column("Entry")
        trades_table.add_column("Exit")
        trades_table.add_column("P&L")
        trades_table.add_column("Status")
        
        for t in history[:5]:
            pnl_color = "green" if t['pnl'] and t['pnl'] > 0 else "red" if t['pnl'] and t['pnl'] < 0 else "white"
            trades_table.add_row(
                str(t['id']),
                t['ticker'],
                t['direction'],
                f"${t['entry_price']:.2f}",
                f"${t['exit_price']:.2f}" if t['exit_price'] else "-",
                f"[{pnl_color}]${t['pnl']:.2f}[/{pnl_color}]" if t['pnl'] else "-",
                t['status']
            )
        console.print(trades_table)
    else:
        console.print("[dim]No trades logged for today yet.[/dim]")
    
    console.print(f"\n[dim]Database path: {DB_PATH}[/dim]")
