"""
strategy/signals.py — Technical Indicators & Signal Generation

This module calculates all technical indicators needed for trade decisions.
It is the foundation of the entire intelligence layer — scanner, patterns,
and core strategy all depend on it.

Data sources:
- Historical OHLCV: yfinance
- Real-time price/volume: etrade_client.py (handled by caller)
- Uses 'ta' library for technical indicators.
- Caches all data to avoid hammering APIs.
"""

import time
import logging
from dataclasses import dataclass, field
from datetime import datetime
import pandas as pd
import numpy as np
import yfinance as yf
import ta
from rich.console import Console
from rich.panel import Panel

from utils.market_hours import get_et_now, display_time

logger = logging.getLogger(__name__)


# ── Core Dataclass ────────────────────────────────────────────────────────────

@dataclass
class SignalSnapshot:
    ticker: str
    timestamp: str           # ET ISO timestamp
    price: float

    # VWAP
    vwap: float
    vwap_distance_pct: float # (price - vwap) / vwap
    price_vs_vwap: str       # 'above'/'below'/'at' (within 0.1%)

    # EMA stack
    ema9: float
    ema20: float
    ema50: float
    ema_alignment: str

    # RSI
    rsi: float
    rsi_zone: str

    # Volume & RVOL
    current_volume: int
    avg_volume_30d: int
    rvol: float              # current vol / expected vol at this time
    rvol_signal: str

    # ATR (14 period)
    atr: float
    atr_pct: float           # atr / price

    # ATR-based stop suggestions
    stop_tight: float        # entry - (atr * 0.5)
    stop_normal: float       # entry - (atr * 1.0)
    stop_wide: float         # entry - (atr * 1.5)

    # Key intraday levels
    day_high: float
    day_low: float
    premarket_high: float
    premarket_low: float
    prev_close: float
    gap_pct: float           # (open - prev_close) / prev_close

    # Signal summary
    bullish_factors: list[str] = field(default_factory=list)
    bearish_factors: list[str] = field(default_factory=list)
    signal_strength: int = 0
    signal_direction: str = 'neutral'


# ── Core Calculation Functions ────────────────────────────────────────────────

def calculate_vwap(df: pd.DataFrame) -> pd.Series:
    """
    Calculate intraday VWAP from 1-minute OHLCV bars.
    VWAP = cumsum(typical_price * volume) / cumsum(volume)
    typical_price = (high + low + close) / 3
    Reset at start of each trading day.
    """
    if df.empty or 'Volume' not in df.columns:
        return pd.Series(index=df.index, dtype=float)

    # Calculate typical price
    tp = (df['High'] + df['Low'] + df['Close']) / 3
    
    # Prevent division by zero
    vol = df['Volume'].replace(0, 1e-9)
    
    # Calculate group cumulative sums by date
    dates = df.index.tz_convert('US/Eastern').date if df.index.tzinfo else df.index.date
    df_temp = pd.DataFrame({'tp_v': tp * df['Volume'], 'v': vol})
    df_temp['date'] = dates
    
    grouped = df_temp.groupby('date')
    vwap = grouped['tp_v'].cumsum() / grouped['v'].cumsum()
    return vwap


def calculate_emas(closes: pd.Series) -> tuple[float, float, float]:
    """
    Return (ema9, ema20, ema50) for the latest bar.
    Require minimum 50 data points — raise ValueError if less.
    """
    if len(closes) < 50:
        raise ValueError("Requires minimum 50 data points for EMAs")
    
    ema9 = ta.trend.ema_indicator(closes, window=9, fillna=False).iloc[-1]
    ema20 = ta.trend.ema_indicator(closes, window=20, fillna=False).iloc[-1]
    ema50 = ta.trend.ema_indicator(closes, window=50, fillna=False).iloc[-1]
    
    if pd.isna(ema9) or pd.isna(ema20) or pd.isna(ema50):
        raise ValueError("NaN returned for EMAs")
        
    return float(ema9), float(ema20), float(ema50)


def calculate_rsi(closes: pd.Series, period: int = 14) -> float:
    """
    Standard RSI.
    Return latest value as float. Require minimum 15 data points.
    """
    if len(closes) <= period:
        raise ValueError(f"Requires minimum {period+1} data points for RSI")
    
    rsi = ta.momentum.RSIIndicator(closes, window=period, fillna=False).rsi().iloc[-1]
    if pd.isna(rsi):
        raise ValueError("NaN returned for RSI")
    return float(rsi)


def calculate_atr(df: pd.DataFrame, period: int = 14) -> float:
    """
    ATR = rolling average of true ranges.
    Return latest value as float.
    """
    if len(df) <= period:
        raise ValueError(f"Requires minimum {period+1} data points for ATR")
    
    atr = ta.volatility.AverageTrueRange(df['High'], df['Low'], df['Close'], window=period, fillna=False).average_true_range().iloc[-1]
    if pd.isna(atr):
        raise ValueError("NaN returned for ATR")
    return float(atr)


def calculate_rvol(
    ticker: str,
    current_volume: int,
    current_time: datetime,
    history_df: pd.DataFrame
) -> float:
    """
    Accurate RVOL = current_volume / avg_volume_by_this_time.
    We approximate by finding the fraction of the standard 390-minute trading day.
    """
    if history_df.empty:
        return 0.0
        
    avg_volume = history_df['Volume'].mean()
    if avg_volume <= 0:
        return 0.0

    # Minutes elapsed since market open
    open_time = current_time.replace(hour=9, minute=30, second=0, microsecond=0)
    elapsed_mins = (current_time - open_time).total_seconds() / 60.0
    
    if elapsed_mins <= 0:
        elapsed_mins = 1.0  # premarket fraction fallback

    elapsed_mins = min(max(elapsed_mins, 1.0), 390.0)
    fraction_of_day = elapsed_mins / 390.0
    expected_volume = avg_volume * fraction_of_day
    
    if expected_volume <= 0:
        return 0.0
        
    return round(current_volume / expected_volume, 2)


def get_premarket_data(ticker: str) -> dict:
    """
    Fetch pre-market OHLCV using yfinance with prepost=True.
    Returns zeros if data is unavailable.
    """
    res = {
        'premarket_high': 0.0,
        'premarket_low': 0.0,
        'premarket_volume': 0,
        'premarket_change_pct': 0.0
    }
    
    try:
        df = yf.download(ticker, period="1d", interval="1m", prepost=True, progress=False)
        if df.empty:
            return res
            
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.droplevel(1)
            
        df.index = df.index.tz_convert('US/Eastern')
        
        now_et = get_et_now()
        open_time = now_et.replace(hour=9, minute=30, second=0, microsecond=0)
        
        pre_df = df[(df.index.date == now_et.date()) & (df.index < open_time)]
        
        if not pre_df.empty:
            res['premarket_high'] = float(pre_df['High'].max())
            res['premarket_low'] = float(pre_df['Low'].min())
            res['premarket_volume'] = int(pre_df['Volume'].sum())
            
    except Exception as e:
        logger.debug(f"Error fetching premarket for {ticker}: {e}")
        
    return res


# ── Scoring Logic ─────────────────────────────────────────────────────────────

def _score_signals(
    price: float,
    vwap: float,
    ema_alignment: str,
    rsi: float,
    rvol: float,
    gap_pct: float
) -> tuple[int, list[str], list[str]]:
    """
    Returns (score, bullish_factors, bearish_factors).
    """
    score = 0
    bull_f = []
    bear_f = []
    
    # VWAP position (20 pts)
    if vwap > 0:
        dist = (price - vwap) / vwap
        if dist > 0.001:
            score += 20
            bull_f.append('Price above VWAP')
        elif abs(dist) <= 0.001:
            score += 10
            bull_f.append('Price at VWAP support')
        else:
            bear_f.append('Price below VWAP')

    # EMA alignment (25 pts)
    if ema_alignment == 'full_bull':
        score += 25
        bull_f.append('Full EMA bull stack aligned')
    elif ema_alignment == 'partial_bull':
        score += 15
        bull_f.append('Partial EMA alignment')
    elif ema_alignment == 'neutral':
        score += 5
        bear_f.append('EMAs choppy/mixed')
    elif ema_alignment == 'partial_bear':
        bear_f.append('Partial bearish EMA stack')
    elif ema_alignment == 'full_bear':
        bear_f.append('Full bearish EMA stack')
        
    # RSI zone (20 pts)
    if 45 <= rsi <= 65:
        score += 20
        bull_f.append('RSI healthy — room to run')
    elif 30 <= rsi < 45:
        score += 12
        bull_f.append('RSI recovering from oversold')
    elif 65 < rsi <= 75:
        score += 8
        bear_f.append('RSI overbought')
    elif rsi > 75:
        bear_f.append('RSI extreme — avoid entry')
    elif rsi < 30 and rsi > 0:
        score += 5
        bull_f.append('RSI oversold — reversal potential')
        
    # RVOL (20 pts)
    if rvol > 3.0:
        score += 20
        bull_f.append('Volume exceptional 3x+ average')
    elif rvol > 2.0:
        score += 15
        bull_f.append('Volume strong 2x average')
    elif rvol > 1.5:
        score += 10
        bull_f.append('Volume elevated 1.5x average')
    else:
        bear_f.append('Volume below average')
        
    # Gap quality (15 pts)
    if 0.05 <= gap_pct <= 0.20:
        score += 15
        bull_f.append('Clean gap up with catalyst')
    elif gap_pct > 0.20:
        score += 8
        bear_f.append('Gap overextended >20%')
    elif -0.20 <= gap_pct <= -0.05:
        score += 10
        bull_f.append('Gap down — short opportunity')
    else:
        score += 5
        
    return score, bull_f, bear_f


# ── Caching System ────────────────────────────────────────────────────────────

class SignalCache:
    """
    In-memory cache with TTL.
    """
    def __init__(self):
        self.history_cache = {}
        self.intraday_cache = {}
        self.rvol_cache = {}
        
    def _get(self, cache_dict: dict, key: str):
        if key in cache_dict:
            data, expiry = cache_dict[key]
            if time.time() < expiry:
                return data
            else:
                del cache_dict[key]
        return None
        
    def get_history(self, ticker: str):
        return self._get(self.history_cache, ticker)
        
    def set_history(self, ticker: str, data: pd.DataFrame):
        self.history_cache[ticker] = (data, time.time() + 86400) # 24 hrs
        
    def get_intraday(self, ticker: str):
        return self._get(self.intraday_cache, ticker)
        
    def set_intraday(self, ticker: str, data: pd.DataFrame):
        self.intraday_cache[ticker] = (data, time.time() + 60) # 60 seconds
        
    def clear(self, ticker: str):
        self.history_cache.pop(ticker, None)
        self.intraday_cache.pop(ticker, None)
        self.rvol_cache.pop(ticker, None)
        
    def clear_all(self):
        self.history_cache.clear()
        self.intraday_cache.clear()
        self.rvol_cache.clear()

global_cache = SignalCache()


# ── Master Functions ──────────────────────────────────────────────────────────

def get_snapshot(
    ticker: str,
    price: float,
    intraday_df: pd.DataFrame,
    history_df: pd.DataFrame
) -> SignalSnapshot:
    """
    Calculate all indicators and return complete SignalSnapshot.
    Called by morning scanner — has full data available.
    """
    now_et = get_et_now()
    
    # Default snapshot for failure cases
    snap = SignalSnapshot(
        ticker=ticker, timestamp=now_et.isoformat(), price=price,
        vwap=0.0, vwap_distance_pct=0.0, price_vs_vwap='neutral',
        ema9=0.0, ema20=0.0, ema50=0.0, ema_alignment='neutral',
        rsi=0.0, rsi_zone='neutral',
        current_volume=0, avg_volume_30d=0, rvol=0.0, rvol_signal='normal',
        atr=0.0, atr_pct=0.0,
        stop_tight=0.0, stop_normal=0.0, stop_wide=0.0,
        day_high=price, day_low=price, premarket_high=0.0, premarket_low=0.0,
        prev_close=price, gap_pct=0.0,
        bullish_factors=[], bearish_factors=[], signal_strength=0, signal_direction='neutral'
    )
    
    try:
        if not history_df.empty:
            snap.avg_volume_30d = int(history_df['Volume'].mean())
            snap.prev_close = float(history_df['Close'].iloc[-1])
            if snap.prev_close > 0:
                snap.gap_pct = (price - snap.prev_close) / snap.prev_close

        if not intraday_df.empty:
            # Filter for today's data only
            today_et = now_et.date()
            if intraday_df.index.tzinfo is None:
                intraday_df.index = intraday_df.index.tz_localize('UTC').tz_convert('US/Eastern')
            else:
                intraday_df.index = intraday_df.index.tz_convert('US/Eastern')
                
            today_df = intraday_df[intraday_df.index.date == today_et]
            
            if price == 0.0:
                price = float(intraday_df['Close'].iloc[-1])
                snap.price = price
                
            if not today_df.empty:
                snap.current_volume = int(today_df['Volume'].sum())
                snap.day_high = float(today_df['High'].max())
                snap.day_low = float(today_df['Low'].min())
            else:
                # If no data for today yet, fallback
                snap.current_volume = 0
                snap.day_high = price
                snap.day_low = price
            
            vwaps = calculate_vwap(intraday_df)
            if not vwaps.empty and not pd.isna(vwaps.iloc[-1]):
                snap.vwap = float(vwaps.iloc[-1])
                if snap.vwap > 0:
                    snap.vwap_distance_pct = (price - snap.vwap) / snap.vwap
                    if snap.vwap_distance_pct > 0.001:
                        snap.price_vs_vwap = 'above'
                    elif snap.vwap_distance_pct < -0.001:
                        snap.price_vs_vwap = 'below'
                    else:
                        snap.price_vs_vwap = 'at'
                        
            try:
                snap.ema9, snap.ema20, snap.ema50 = calculate_emas(intraday_df['Close'])
                if price > snap.ema9 > snap.ema20 > snap.ema50:
                    snap.ema_alignment = 'full_bull'
                elif price > snap.ema9 > snap.ema20:
                    snap.ema_alignment = 'partial_bull'
                elif price < snap.ema9 < snap.ema20 < snap.ema50:
                    snap.ema_alignment = 'full_bear'
                elif price < snap.ema9 < snap.ema20:
                    snap.ema_alignment = 'partial_bear'
                else:
                    snap.ema_alignment = 'neutral'
            except ValueError:
                pass
                
            try:
                snap.rsi = calculate_rsi(intraday_df['Close'])
                if snap.rsi < 30: snap.rsi_zone = 'oversold'
                elif 30 <= snap.rsi < 45: snap.rsi_zone = 'recovering'
                elif 45 <= snap.rsi <= 65: snap.rsi_zone = 'healthy'
                elif 65 < snap.rsi <= 75: snap.rsi_zone = 'overbought'
                else: snap.rsi_zone = 'extreme'
            except ValueError:
                pass
                
            try:
                snap.atr = calculate_atr(intraday_df)
                if price > 0:
                    snap.atr_pct = snap.atr / price
                    snap.stop_tight = price - (snap.atr * 0.5)
                    snap.stop_normal = price - (snap.atr * 1.0)
                    snap.stop_wide = price - (snap.atr * 1.5)
            except ValueError:
                pass

        pm_data = get_premarket_data(ticker)
        snap.premarket_high = pm_data['premarket_high']
        snap.premarket_low = pm_data['premarket_low']
        snap.current_volume += pm_data['premarket_volume']
        
        if not history_df.empty:
            snap.rvol = calculate_rvol(ticker, snap.current_volume, now_et, history_df)
            if snap.rvol > 3.0: snap.rvol_signal = 'exceptional'
            elif snap.rvol > 2.0: snap.rvol_signal = 'strong'
            elif snap.rvol > 1.5: snap.rvol_signal = 'elevated'
            else: snap.rvol_signal = 'normal'
            
        score, bull_f, bear_f = _score_signals(
            price, snap.vwap, snap.ema_alignment, snap.rsi, snap.rvol, snap.gap_pct
        )
        snap.signal_strength = score
        snap.bullish_factors = bull_f
        snap.bearish_factors = bear_f
        
        if score >= 60 and 'bull' in snap.ema_alignment:
            snap.signal_direction = 'long'
        elif score >= 60 and 'bear' in snap.ema_alignment:
            snap.signal_direction = 'short'
        else:
            snap.signal_direction = 'neutral'
            
    except Exception as e:
        logger.error(f"Error calculating snapshot for {ticker}: {e}")
        
    return snap


def get_quick_snapshot(ticker: str, price: float) -> SignalSnapshot:
    """
    Faster version for live monitoring loop (every 15 sec).
    Fetches fresh intraday bars from yfinance. Uses cached 30-day history.
    """
    history_df = global_cache.get_history(ticker)
    if history_df is None:
        try:
            df = yf.download(ticker, period="30d", interval="1d", progress=False)
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = df.columns.droplevel(1)
            history_df = df
            global_cache.set_history(ticker, history_df)
        except Exception:
            history_df = pd.DataFrame()

    intraday_df = global_cache.get_intraday(ticker)
    if intraday_df is None:
        try:
            df = yf.download(ticker, period="1d", interval="1m", progress=False)
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = df.columns.droplevel(1)
            intraday_df = df
            global_cache.set_intraday(ticker, intraday_df)
        except Exception:
            intraday_df = pd.DataFrame()
            
    return get_snapshot(ticker, price, intraday_df, history_df)


# ── Display ───────────────────────────────────────────────────────────────────

def display_snapshot(snap: SignalSnapshot) -> None:
    """
    Rich panel — show after every scanner result and on demand.
    """
    c = Console()
    
    sig_color = "green" if snap.signal_direction == "long" else "red" if snap.signal_direction == "short" else "yellow"
    vwap_color = "green" if snap.price_vs_vwap == "above" else "red" if snap.price_vs_vwap == "below" else "yellow"
    vwap_icon = "↑" if snap.price_vs_vwap == "above" else "↓" if snap.price_vs_vwap == "below" else "↔"
    
    # Text building
    lines = [
        f"  [bold]VWAP[/bold]   : ${snap.vwap:.2f}  [{vwap_color}]{vwap_icon} {snap.price_vs_vwap.upper()} ({snap.vwap_distance_pct:+.1%})[/{vwap_color}]",
        f"  [bold]EMA[/bold]    : 9,20,50  [{'green' if 'bull' in snap.ema_alignment else 'red' if 'bear' in snap.ema_alignment else 'yellow'}]{snap.ema_alignment.upper()}[/]",
        f"  [bold]RSI[/bold]    : {snap.rsi:.1f}     [{'green' if snap.rsi_zone == 'healthy' else 'yellow'}]{snap.rsi_zone.upper()}[/]",
        f"  [bold]RVOL[/bold]   : {snap.rvol:.1f}x     [{'green' if snap.rvol >= 1.5 else 'yellow'}]{snap.rvol_signal.upper()}[/]",
        f"  [bold]Gap[/bold]    : {snap.gap_pct:+.1%}    [{'green' if snap.gap_pct >= 0.05 else 'yellow'}][/]",
        "├─────────────────────────────────────────────────┤",
        f"  [bold]Signal[/bold] : [{sig_color}]{snap.signal_direction.upper():<7}[/{sig_color}] Strength: {snap.signal_strength}/100",
        "├─────────────────────────────────────────────────┤",
    ]
    
    for f in snap.bullish_factors:
        lines.append(f"  [green]✅ {f}[/green]")
    for f in snap.bearish_factors:
        lines.append(f"  [red]❌ {f}[/red]")
        
    if not snap.bullish_factors and not snap.bearish_factors:
        lines.append("  [dim]No strong factors[/dim]")
        
    lines.append("├─────────────────────────────────────────────────┤")
    lines.append(f"  [bold]ATR[/bold]: ${snap.atr:.2f} ({snap.atr_pct:.1%})")
    lines.append(f"  [bold]Stops[/bold]: Tight ${snap.stop_tight:.2f}  Normal ${snap.stop_normal:.2f}  Wide ${snap.stop_wide:.2f}")
    lines.append(f"  [bold]Day range[/bold]: ${snap.day_low:.2f} – ${snap.day_high:.2f}")
    lines.append(f"  [bold]Pre-mkt[/bold]:   ${snap.premarket_low:.2f} – ${snap.premarket_high:.2f}")
    
    time_et = snap.timestamp.split('T')[1][:5]
    
    panel = Panel("\n".join(lines), 
                  title=f"📊 SIGNALS — {snap.ticker} ${snap.price:.2f} — {time_et} ET",
                  border_style=sig_color,
                  expand=False)
    c.print(panel)


# ── Testing ───────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    console = Console()
    test_tickers = ['TSLA', 'AAPL', 'NVDA']

    console.print(f"\n[bold]Testing strategy/signals.py[/bold]")
    console.print(f"Time: {display_time()}\n")

    for ticker in test_tickers:
        console.print(f"Fetching signals for {ticker}...")
        try:
            snap = get_quick_snapshot(ticker, 0.0)
            display_snapshot(snap)
        except Exception as e:
            console.print(f"[red]Error for {ticker}: {e}[/red]")

    console.print("\n[green]signals.py test complete[/green]")
