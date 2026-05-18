import yfinance as yf
from datetime import datetime
import pandas as pd
import logging

logger = logging.getLogger(__name__)

def get_finviz_data(ticker: str) -> dict:
    """
    Fallback implementation using yfinance since FinViz scraping is not fully implemented.
    Returns:
        dict with:
        - avg_volume: int
        - float_shares_M: float
        - has_earnings_today: bool
    """
    res = {
        'avg_volume': 0,
        'float_shares_M': 0.0,
        'has_earnings_today': False
    }
    
    try:
        t = yf.Ticker(ticker)
        info = t.info
        
        # Avg volume (try 10-day then regular)
        avg_vol = info.get('averageVolume10days') or info.get('averageVolume') or 0
        res['avg_volume'] = int(avg_vol)
        
        # Float shares
        float_shares = info.get('floatShares') or 0
        res['float_shares_M'] = float_shares / 1_000_000.0
        
        # Earnings today - check if next earnings date is today
        cal = t.calendar
        if isinstance(cal, pd.DataFrame) and not cal.empty and 'Earnings Date' in cal.columns:
            next_date = cal['Earnings Date'].iloc[0]
            if isinstance(next_date, pd.Timestamp) or isinstance(next_date, datetime):
                # We check if it matches today
                from utils.market_hours import get_et_now
                today = get_et_now().date()
                if next_date.date() == today:
                    res['has_earnings_today'] = True
                    
    except Exception as e:
        logger.debug(f"Error fetching web data for {ticker}: {e}")
        
    return res

from dataclasses import dataclass, field
from typing import List

@dataclass
class TickerResearch:
    ticker: str
    news_headlines: List[str] = field(default_factory=list)
    news_age_hours: float = 24.0
    market_cap_M: float = 0.0

def research_ticker(ticker: str) -> TickerResearch:
    """Mock research_ticker for scoring.py"""
    res = TickerResearch(ticker=ticker)
    try:
        t = yf.Ticker(ticker)
        info = t.info
        res.market_cap_M = info.get('marketCap', 0) / 1_000_000.0
        # mock news based on some typical keywords
        res.news_headlines = ["earnings beat", "analyst upgrade"]
        res.news_age_hours = 2.0
    except:
        pass
    return res
