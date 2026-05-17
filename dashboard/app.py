"""
dashboard/app.py — Streamlit Trading Dashboard

Real-time dashboard for monitoring the trading app:
    - Morning watchlist with scores and analysis
    - Live P&L tracking and position monitoring
    - Trade history and daily reports
    - Configuration display

Launch:
    streamlit run dashboard/app.py

Usage:
    python main.py --dashboard
"""

import logging
from typing import List, Dict

import streamlit as st  # pip install streamlit
import pandas as pd     # pip install pandas

from config import cfg
from data.store import TradeStore

logger = logging.getLogger(__name__)


def main() -> None:
    """Main Streamlit app entry point."""
    st.set_page_config(
        page_title="Trading Dashboard",
        page_icon="📈",
        layout="wide",
    )

    st.title("📈 Day Trading Dashboard")
    st.caption(f"Budget: ${cfg.budget:,.2f} | "
               f"Mode: {'🟡 Sandbox' if cfg.is_sandbox else '🔴 Live'}")

    # ── Sidebar ───────────────────────────────────────────────
    _render_sidebar()

    # ── Main Content ──────────────────────────────────────────
    tab1, tab2, tab3, tab4 = st.tabs([
        "📋 Watchlist", "📊 Live P&L", "📜 Trade History", "⚙️ Config"
    ])

    with tab1:
        _render_watchlist()
    with tab2:
        _render_live_pnl()
    with tab3:
        _render_trade_history()
    with tab4:
        _render_config()


def _render_sidebar() -> None:
    """Render the dashboard sidebar."""
    # TODO: Implement sidebar with status indicators
    st.sidebar.header("Status")
    st.sidebar.metric("Daily P&L", "$0.00")
    pass


def _render_watchlist() -> None:
    """Render the morning watchlist with scores."""
    # TODO: Implement watchlist display
    st.header("Morning Watchlist")
    st.info("Run the scanner to populate the watchlist.")
    pass


def _render_live_pnl() -> None:
    """Render real-time P&L tracking."""
    # TODO: Implement live P&L display
    st.header("Live P&L")
    pass


def _render_trade_history() -> None:
    """Render trade history from SQLite."""
    # TODO: Implement trade history table
    st.header("Trade History")
    pass


def _render_config() -> None:
    """Render current configuration."""
    # TODO: Implement config display
    st.header("Configuration")
    st.code(cfg.summary())
    pass


if __name__ == "__main__":
    main()
