"""
strategy/patterns.py — Candlestick Pattern Detection

Detects common candlestick patterns used as entry confirmation signals
for day trading. Patterns are grouped into bullish (long entry),
bearish (short entry or exit warning), and reversal categories.

Patterns detected (bullish):
    - Bullish engulfing
    - Hammer / inverted hammer
    - Morning star (3-candle reversal)
    - Bull flag / consolidation after breakout
    - VWAP bounce (price touches VWAP and reverses up)
    - Inside bar breakout (compression → expansion)
    - Double bottom

Patterns detected (bearish / exit warning):
    - Bearish engulfing
    - Shooting star
    - Evening star (3-candle reversal)
    - Bear flag
    - VWAP rejection (price fails at VWAP from below)
    - Doji at resistance
    - Volume climax (exhaustion move)

Uses custom detection logic with configurable tolerances.

Usage:
    from strategy.patterns import PatternDetector
    detector = PatternDetector()
    patterns = detector.detect(ohlcv_df)
    detector.display_patterns(patterns)

Dependencies:
    pip install pandas numpy rich yfinance
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, List, Optional

import numpy as np   # pip install numpy
import pandas as pd  # pip install pandas

from config import cfg
from utils.market_hours import get_et_now, display_time

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
#  Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _flatten_columns(df: pd.DataFrame) -> pd.DataFrame:
    """Flatten yfinance MultiIndex columns to simple lowercase strings.

    Newer versions of yfinance return MultiIndex columns like
    ('Close', 'TSLA') instead of 'Close'. This helper normalises
    them so the rest of the code can use plain string names.
    """
    if isinstance(df.columns, pd.MultiIndex):
        df = df.copy()
        df.columns = df.columns.get_level_values(0)
    df.columns = [str(c).lower().strip() for c in df.columns]
    return df


# ─────────────────────────────────────────────────────────────────────────────
#  Dataclasses
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class PatternMatch:
    """A single detected candlestick or price-action pattern."""

    name: str                   # human-readable: "Bullish Engulfing"
    pattern_id: str             # machine key:    "bullish_engulfing"
    type: str                   # 'bullish' / 'bearish' / 'reversal_warning'
    confidence: float           # 0.0 – 1.0
    bar_index: int              # index in the DataFrame where pattern ends
    bar_time: str               # timestamp of the bar (if available)
    description: str            # one-line human explanation
    trading_implication: str    # 'entry_long' / 'entry_short' /
                                # 'tighten_stop' / 'take_profit' / 'watch'


@dataclass
class PatternSummary:
    """Summary of all patterns detected in an OHLCV dataset."""

    ticker: str
    detected_at: str            # ET ISO timestamp
    total_patterns: int
    bullish_patterns: List[PatternMatch] = field(default_factory=list)
    bearish_patterns: List[PatternMatch] = field(default_factory=list)
    strongest_bullish: Optional[PatternMatch] = None
    strongest_bearish: Optional[PatternMatch] = None
    net_signal: str = "neutral"  # 'bullish' / 'bearish' / 'neutral'
    net_confidence: float = 0.0  # -1.0 (bearish) to +1.0 (bullish)
    pattern_score: int = 0       # 0-100 contribution to overall signal


# ─────────────────────────────────────────────────────────────────────────────
#  Pattern Detector
# ─────────────────────────────────────────────────────────────────────────────

class PatternDetector:
    """Detects candlestick and price action patterns for entry confirmation.

    The detector operates on OHLCV DataFrames and returns structured
    PatternMatch objects with confidence scores and trading implications.
    All thresholds are configurable to adapt to different volatility regimes.
    """

    def __init__(
        self,
        body_ratio_threshold: float = 0.6,
        shadow_ratio_threshold: float = 2.0,
        doji_threshold: float = 0.1,
        engulfing_min_ratio: float = 1.2,
        flag_lookback: int = 10,
        flag_consolidation_bars: int = 4,
        vwap_tolerance_pct: float = 0.3,
        volume_climax_multiplier: float = 3.0,
        inside_bar_max_range_ratio: float = 0.6,
    ) -> None:
        """Initialize the pattern detector with tunable parameters.

        Args:
            body_ratio_threshold: Min body-to-range ratio for "strong" candle.
            shadow_ratio_threshold: Min lower-shadow-to-body ratio for hammer.
            doji_threshold: Max body-to-range ratio to qualify as doji.
            engulfing_min_ratio: Min ratio of engulfing body to engulfed body.
            flag_lookback: Bars to look back for the flagpole.
            flag_consolidation_bars: Min bars in the flag consolidation.
            vwap_tolerance_pct: % distance from VWAP to count as "touching".
            volume_climax_multiplier: Volume vs avg to flag exhaustion.
            inside_bar_max_range_ratio: Max inner/outer range for inside bar.
        """
        self.body_ratio_threshold = body_ratio_threshold
        self.shadow_ratio_threshold = shadow_ratio_threshold
        self.doji_threshold = doji_threshold
        self.engulfing_min_ratio = engulfing_min_ratio
        self.flag_lookback = flag_lookback
        self.flag_consolidation_bars = flag_consolidation_bars
        self.vwap_tolerance_pct = vwap_tolerance_pct
        self.volume_climax_multiplier = volume_climax_multiplier
        self.inside_bar_max_range_ratio = inside_bar_max_range_ratio

    # ─────────────────────────────────────────────────────────────────────
    #  Public API
    # ─────────────────────────────────────────────────────────────────────

    def detect(
        self,
        df: pd.DataFrame,
        ticker: str = "",
        vwap_series: Optional[pd.Series] = None,
    ) -> PatternSummary:
        """Detect all patterns in the given OHLCV data.

        Args:
            df: DataFrame with columns: open, high, low, close, volume.
                Column names are case-insensitive and MultiIndex-safe.
            ticker: Ticker symbol for labelling.
            vwap_series: Optional VWAP series aligned with df index.
                         Required for VWAP bounce/rejection detection.

        Returns:
            PatternSummary with all detected patterns categorised.
        """
        if df is None or df.empty or len(df) < 3:
            logger.warning(f"Insufficient data for pattern detection ({ticker})")
            return PatternSummary(
                ticker=ticker,
                detected_at=get_et_now().isoformat(),
                total_patterns=0,
            )

        # Flatten MultiIndex columns and normalise names
        df = _flatten_columns(df.copy())

        required = {"open", "high", "low", "close", "volume"}
        missing = required - set(df.columns)
        if missing:
            logger.error(f"Missing columns for pattern detection: {missing}")
            return PatternSummary(
                ticker=ticker,
                detected_at=get_et_now().isoformat(),
                total_patterns=0,
            )

        # Pre-compute helper columns
        df = self._prepare(df)

        all_patterns: List[PatternMatch] = []

        # ── Bullish detectors ─────────────────────────────────────────
        all_patterns.extend(self._detect_bullish_engulfing(df))
        all_patterns.extend(self._detect_hammer(df))
        all_patterns.extend(self._detect_morning_star(df))
        all_patterns.extend(self._detect_bull_flag(df))
        all_patterns.extend(self._detect_inside_bar_breakout(df))
        all_patterns.extend(self._detect_double_bottom(df))

        # ── Bearish / warning detectors ───────────────────────────────
        all_patterns.extend(self._detect_bearish_engulfing(df))
        all_patterns.extend(self._detect_shooting_star(df))
        all_patterns.extend(self._detect_evening_star(df))
        all_patterns.extend(self._detect_bear_flag(df))
        all_patterns.extend(self._detect_doji_at_resistance(df))
        all_patterns.extend(self._detect_volume_climax(df))

        # ── VWAP patterns (only if series provided) ───────────────────
        if vwap_series is not None and len(vwap_series) == len(df):
            all_patterns.extend(self._detect_vwap_bounce(df, vwap_series))
            all_patterns.extend(self._detect_vwap_rejection(df, vwap_series))

        # ── Categorise ────────────────────────────────────────────────
        bullish = [p for p in all_patterns if p.type == "bullish"]
        bearish = [
            p for p in all_patterns
            if p.type in ("bearish", "reversal_warning")
        ]

        strongest_bull = max(bullish, key=lambda p: p.confidence, default=None)
        strongest_bear = max(bearish, key=lambda p: p.confidence, default=None)

        # Net signal
        bull_score = sum(p.confidence for p in bullish)
        bear_score = sum(p.confidence for p in bearish)
        total = bull_score + bear_score
        net_conf = round((bull_score - bear_score) / total, 2) if total > 0 else 0.0

        if net_conf > 0.2:
            net_signal = "bullish"
        elif net_conf < -0.2:
            net_signal = "bearish"
        else:
            net_signal = "neutral"

        pattern_score = self._calculate_pattern_score(bullish, bearish)

        summary = PatternSummary(
            ticker=ticker,
            detected_at=get_et_now().isoformat(),
            total_patterns=len(all_patterns),
            bullish_patterns=bullish,
            bearish_patterns=bearish,
            strongest_bullish=strongest_bull,
            strongest_bearish=strongest_bear,
            net_signal=net_signal,
            net_confidence=net_conf,
            pattern_score=pattern_score,
        )

        logger.info(
            f"{ticker} patterns: {len(bullish)} bullish, "
            f"{len(bearish)} bearish, net={net_signal} "
            f"({net_conf:+.2f}), score={pattern_score}"
        )
        return summary

    # ─────────────────────────────────────────────────────────────────────
    #  Preparation
    # ─────────────────────────────────────────────────────────────────────

    def _prepare(self, df: pd.DataFrame) -> pd.DataFrame:
        """Add helper columns used by multiple detectors."""
        o = df["open"]
        h = df["high"]
        l = df["low"]
        c = df["close"]

        df = df.copy()
        df["body"] = (c - o).abs()
        df["range"] = h - l
        df["body_ratio"] = np.where(
            df["range"] > 0, df["body"] / df["range"], 0.0
        )
        df["upper_shadow"] = np.where(c >= o, h - c, h - o)
        df["lower_shadow"] = np.where(c >= o, o - l, c - l)
        df["is_green"] = c >= o
        df["is_red"] = c < o
        df["avg_volume"] = df["volume"].rolling(20, min_periods=5).mean()

        return df

    def _bar_time_str(self, df: pd.DataFrame, idx: int) -> str:
        """Extract timestamp string from a bar index."""
        try:
            return str(df.index[idx])
        except (IndexError, TypeError):
            return str(idx)

    def _vol_confirmed(self, df: pd.DataFrame, i: int, mult: float = 1.5) -> bool:
        """True if bar i has volume >= mult × 20-bar average."""
        avg = df["avg_volume"].iloc[i]
        return (
            pd.notna(avg)
            and avg > 0
            and df["volume"].iloc[i] >= avg * mult
        )

    # ─────────────────────────────────────────────────────────────────────
    #  Bullish Patterns
    # ─────────────────────────────────────────────────────────────────────

    def _detect_bullish_engulfing(self, df: pd.DataFrame) -> List[PatternMatch]:
        """Red candle followed by a larger green candle that fully engulfs it."""
        results = []
        for i in range(1, len(df)):
            if not (df["is_red"].iloc[i - 1] and df["is_green"].iloc[i]):
                continue

            prev_body = df["body"].iloc[i - 1]
            if prev_body == 0:
                continue

            engulfs = (
                df["close"].iloc[i] > df["open"].iloc[i - 1]
                and df["open"].iloc[i] < df["close"].iloc[i - 1]
            )
            if not engulfs:
                continue

            ratio = df["body"].iloc[i] / prev_body
            if ratio < self.engulfing_min_ratio:
                continue

            confidence = min(1.0, 0.55 + (ratio - 1.2) * 0.15
                             + (0.10 if self._vol_confirmed(df, i) else 0.0))

            results.append(PatternMatch(
                name="Bullish Engulfing",
                pattern_id="bullish_engulfing",
                type="bullish",
                confidence=round(confidence, 2),
                bar_index=i,
                bar_time=self._bar_time_str(df, i),
                description=f"Green candle engulfs prior red ({ratio:.1f}x body)",
                trading_implication="entry_long",
            ))
        return results

    def _detect_hammer(self, df: pd.DataFrame) -> List[PatternMatch]:
        """Hammer (long lower shadow) and inverted hammer after a decline."""
        results = []
        for i in range(2, len(df)):
            body = df["body"].iloc[i]
            rng = df["range"].iloc[i]
            if rng == 0 or body == 0:
                continue

            ls = df["lower_shadow"].iloc[i]
            us = df["upper_shadow"].iloc[i]
            prior_decline = df["close"].iloc[i - 1] < df["close"].iloc[i - 2]

            # Hammer
            if (
                ls >= body * self.shadow_ratio_threshold
                and us < body * 0.5
                and prior_decline
            ):
                conf = min(1.0, 0.50 + (ls / body - 2) * 0.10)
                results.append(PatternMatch(
                    name="Hammer",
                    pattern_id="hammer",
                    type="bullish",
                    confidence=round(conf, 2),
                    bar_index=i,
                    bar_time=self._bar_time_str(df, i),
                    description=f"Lower shadow {ls/body:.1f}x body — rejection of lows",
                    trading_implication="entry_long",
                ))

            # Inverted hammer
            if (
                us >= body * self.shadow_ratio_threshold
                and ls < body * 0.5
                and prior_decline
            ):
                conf = min(1.0, 0.45 + (us / body - 2) * 0.10)
                results.append(PatternMatch(
                    name="Inverted Hammer",
                    pattern_id="inverted_hammer",
                    type="bullish",
                    confidence=round(conf, 2),
                    bar_index=i,
                    bar_time=self._bar_time_str(df, i),
                    description=f"Upper shadow {us/body:.1f}x body — buying pressure",
                    trading_implication="watch",
                ))
        return results

    def _detect_morning_star(self, df: pd.DataFrame) -> List[PatternMatch]:
        """3-candle bullish reversal: large red → small body → large green."""
        results = []
        for i in range(2, len(df)):
            b1_ok = df["is_red"].iloc[i - 2] and df["body_ratio"].iloc[i - 2] >= self.body_ratio_threshold
            b2_ok = df["body_ratio"].iloc[i - 1] <= 0.3
            b3_ok = df["is_green"].iloc[i] and df["body_ratio"].iloc[i] >= self.body_ratio_threshold
            if not (b1_ok and b2_ok and b3_ok):
                continue

            b1_mid = (df["open"].iloc[i - 2] + df["close"].iloc[i - 2]) / 2
            if df["close"].iloc[i] < b1_mid:
                continue

            conf = 0.65 + (0.15 if self._vol_confirmed(df, i) else 0.0)
            results.append(PatternMatch(
                name="Morning Star",
                pattern_id="morning_star",
                type="bullish",
                confidence=round(min(1.0, conf), 2),
                bar_index=i,
                bar_time=self._bar_time_str(df, i),
                description="3-candle bullish reversal — strong recovery",
                trading_implication="entry_long",
            ))
        return results

    def _detect_bull_flag(self, df: pd.DataFrame) -> List[PatternMatch]:
        """Sharp rally (flagpole) + tight consolidation + breakout above flag high."""
        results = []
        lb = self.flag_lookback
        cb = self.flag_consolidation_bars
        if len(df) < lb + cb + 1:
            return results

        for i in range(lb + cb, len(df)):
            ps, pe = i - lb - cb, i - cb
            pole_low = df["low"].iloc[ps:pe].min()
            pole_high = df["high"].iloc[ps:pe].max()
            pole_range = pole_high - pole_low
            if pole_low == 0 or pole_range / pole_low < 0.03:
                continue

            consol = df.iloc[pe:i]
            consol_range = consol["high"].max() - consol["low"].min()
            if consol_range > pole_range * 0.5:
                continue

            consol_high = consol["high"].max()
            if df["close"].iloc[i] <= consol_high or not df["is_green"].iloc[i]:
                continue

            tightness = 1.0 - (consol_range / pole_range)
            conf = min(1.0, 0.60
                       + (0.15 if self._vol_confirmed(df, i) else 0.0)
                       + tightness * 0.15)

            results.append(PatternMatch(
                name="Bull Flag Breakout",
                pattern_id="bull_flag",
                type="bullish",
                confidence=round(conf, 2),
                bar_index=i,
                bar_time=self._bar_time_str(df, i),
                description=(
                    f"Pole +{pole_range/pole_low*100:.1f}%, "
                    f"breakout above ${consol_high:.2f}"
                ),
                trading_implication="entry_long",
            ))
        return results

    def _detect_vwap_bounce(
        self, df: pd.DataFrame, vwap: pd.Series
    ) -> List[PatternMatch]:
        """Price dips to VWAP and closes back above it — bullish continuation."""
        results = []
        tol = self.vwap_tolerance_pct / 100.0
        for i in range(1, len(df)):
            v = vwap.iloc[i]
            if pd.isna(v) or v == 0:
                continue
            low_near = abs(df["low"].iloc[i] - v) / v <= tol
            close_above = df["close"].iloc[i] > v
            was_above = (
                df["close"].iloc[i - 1] > vwap.iloc[i - 1]
                if pd.notna(vwap.iloc[i - 1]) else False
            )
            if not (low_near and close_above and was_above):
                continue

            conf = min(1.0, 0.55
                       + (0.10 if df["is_green"].iloc[i] else 0.0)
                       + (0.10 if self._vol_confirmed(df, i, 1.2) else 0.0))

            results.append(PatternMatch(
                name="VWAP Bounce",
                pattern_id="vwap_bounce",
                type="bullish",
                confidence=round(conf, 2),
                bar_index=i,
                bar_time=self._bar_time_str(df, i),
                description=f"Dipped to VWAP (${v:.2f}) and bounced",
                trading_implication="entry_long",
            ))
        return results

    def _detect_inside_bar_breakout(self, df: pd.DataFrame) -> List[PatternMatch]:
        """Compression (bar fits inside prior bar) followed by breakout."""
        results = []
        for i in range(2, len(df)):
            oh = df["high"].iloc[i - 2]
            ol = df["low"].iloc[i - 2]
            ih = df["high"].iloc[i - 1]
            il = df["low"].iloc[i - 1]
            outer_range = oh - ol
            if outer_range == 0:
                continue
            inner_range = ih - il
            is_inside = (
                ih <= oh and il >= ol
                and inner_range / outer_range <= self.inside_bar_max_range_ratio
            )
            if not is_inside:
                continue
            if df["close"].iloc[i] > oh and df["is_green"].iloc[i]:
                conf = min(1.0, 0.55
                           + (0.15 if self._vol_confirmed(df, i, 1.3) else 0.0))
                results.append(PatternMatch(
                    name="Inside Bar Breakout",
                    pattern_id="inside_bar_breakout",
                    type="bullish",
                    confidence=round(conf, 2),
                    bar_index=i,
                    bar_time=self._bar_time_str(df, i),
                    description=f"Compression then breakout above ${oh:.2f}",
                    trading_implication="entry_long",
                ))
        return results

    def _detect_double_bottom(self, df: pd.DataFrame) -> List[PatternMatch]:
        """Two lows at similar level with a bounce between them."""
        results = []
        if len(df) < 10:
            return results
        window = min(20, len(df) - 1)

        for i in range(window, len(df)):
            segment = df.iloc[i - window: i + 1]
            lows = segment["low"].values
            try:
                min1_pos = int(np.argmin(lows))
            except Exception:
                continue
            if min1_pos < 3 or min1_pos > window - 3:
                continue
            first_low = lows[min1_pos]
            if first_low == 0:
                continue

            for j in range(min1_pos + 3, len(lows)):
                if abs(lows[j] - first_low) / first_low <= 0.02:
                    between_high = segment["high"].iloc[min1_pos:j].max()
                    if (between_high - first_low) / first_low >= 0.01:
                        if df["close"].iloc[i] > between_high:
                            results.append(PatternMatch(
                                name="Double Bottom",
                                pattern_id="double_bottom",
                                type="bullish",
                                confidence=0.60,
                                bar_index=i,
                                bar_time=self._bar_time_str(df, i),
                                description=(
                                    f"Two lows near ${first_low:.2f}, "
                                    f"breakout above ${between_high:.2f}"
                                ),
                                trading_implication="entry_long",
                            ))
                    break
        return results

    # ─────────────────────────────────────────────────────────────────────
    #  Bearish / Warning Patterns
    # ─────────────────────────────────────────────────────────────────────

    def _detect_bearish_engulfing(self, df: pd.DataFrame) -> List[PatternMatch]:
        """Green candle followed by a larger red candle that fully engulfs it."""
        results = []
        for i in range(1, len(df)):
            if not (df["is_green"].iloc[i - 1] and df["is_red"].iloc[i]):
                continue
            prev_body = df["body"].iloc[i - 1]
            if prev_body == 0:
                continue
            engulfs = (
                df["open"].iloc[i] > df["close"].iloc[i - 1]
                and df["close"].iloc[i] < df["open"].iloc[i - 1]
            )
            if not engulfs:
                continue
            ratio = df["body"].iloc[i] / prev_body
            if ratio < self.engulfing_min_ratio:
                continue
            conf = min(1.0, 0.55 + (ratio - 1.2) * 0.15
                       + (0.10 if self._vol_confirmed(df, i) else 0.0))
            results.append(PatternMatch(
                name="Bearish Engulfing",
                pattern_id="bearish_engulfing",
                type="bearish",
                confidence=round(conf, 2),
                bar_index=i,
                bar_time=self._bar_time_str(df, i),
                description=f"Red candle engulfs prior green ({ratio:.1f}x body)",
                trading_implication="tighten_stop",
            ))
        return results

    def _detect_shooting_star(self, df: pd.DataFrame) -> List[PatternMatch]:
        """Long upper shadow after an advance — rejection of higher prices."""
        results = []
        for i in range(2, len(df)):
            body = df["body"].iloc[i]
            rng = df["range"].iloc[i]
            if rng == 0 or body == 0:
                continue
            us = df["upper_shadow"].iloc[i]
            ls = df["lower_shadow"].iloc[i]
            prior_advance = df["close"].iloc[i - 1] > df["close"].iloc[i - 2]
            if (
                us >= body * self.shadow_ratio_threshold
                and ls < body * 0.5
                and prior_advance
            ):
                conf = min(1.0, 0.50 + (us / body - 2) * 0.10)
                results.append(PatternMatch(
                    name="Shooting Star",
                    pattern_id="shooting_star",
                    type="reversal_warning",
                    confidence=round(conf, 2),
                    bar_index=i,
                    bar_time=self._bar_time_str(df, i),
                    description=f"Upper shadow {us/body:.1f}x body after advance",
                    trading_implication="tighten_stop",
                ))
        return results

    def _detect_evening_star(self, df: pd.DataFrame) -> List[PatternMatch]:
        """3-candle bearish reversal: large green → small body → large red."""
        results = []
        for i in range(2, len(df)):
            b1_ok = df["is_green"].iloc[i - 2] and df["body_ratio"].iloc[i - 2] >= self.body_ratio_threshold
            b2_ok = df["body_ratio"].iloc[i - 1] <= 0.3
            b3_ok = df["is_red"].iloc[i] and df["body_ratio"].iloc[i] >= self.body_ratio_threshold
            if not (b1_ok and b2_ok and b3_ok):
                continue
            b1_mid = (df["open"].iloc[i - 2] + df["close"].iloc[i - 2]) / 2
            if df["close"].iloc[i] > b1_mid:
                continue
            conf = 0.65 + (0.15 if self._vol_confirmed(df, i) else 0.0)
            results.append(PatternMatch(
                name="Evening Star",
                pattern_id="evening_star",
                type="bearish",
                confidence=round(min(1.0, conf), 2),
                bar_index=i,
                bar_time=self._bar_time_str(df, i),
                description="3-candle bearish reversal — weakness emerging",
                trading_implication="tighten_stop",
            ))
        return results

    def _detect_bear_flag(self, df: pd.DataFrame) -> List[PatternMatch]:
        """Sharp decline + tight consolidation + breakdown below flag low."""
        results = []
        lb = self.flag_lookback
        cb = self.flag_consolidation_bars
        if len(df) < lb + cb + 1:
            return results

        for i in range(lb + cb, len(df)):
            ps, pe = i - lb - cb, i - cb
            pole_high = df["high"].iloc[ps:pe].max()
            pole_low = df["low"].iloc[ps:pe].min()
            pole_range = pole_high - pole_low
            if pole_high == 0 or pole_range / pole_high < 0.03:
                continue
            consol = df.iloc[pe:i]
            consol_range = consol["high"].max() - consol["low"].min()
            if consol_range > pole_range * 0.5:
                continue
            consol_low = consol["low"].min()
            if df["close"].iloc[i] >= consol_low or not df["is_red"].iloc[i]:
                continue
            conf = min(1.0, 0.55
                       + (0.15 if self._vol_confirmed(df, i) else 0.0))
            results.append(PatternMatch(
                name="Bear Flag Breakdown",
                pattern_id="bear_flag",
                type="bearish",
                confidence=round(conf, 2),
                bar_index=i,
                bar_time=self._bar_time_str(df, i),
                description=f"Breakdown below flag low ${consol_low:.2f}",
                trading_implication="entry_short",
            ))
        return results

    def _detect_vwap_rejection(
        self, df: pd.DataFrame, vwap: pd.Series
    ) -> List[PatternMatch]:
        """Price approaches VWAP from below but fails to close above it."""
        results = []
        tol = self.vwap_tolerance_pct / 100.0
        for i in range(1, len(df)):
            v = vwap.iloc[i]
            if pd.isna(v) or v == 0:
                continue
            high_near = abs(df["high"].iloc[i] - v) / v <= tol
            close_below = df["close"].iloc[i] < v
            was_below = (
                df["close"].iloc[i - 1] < vwap.iloc[i - 1]
                if pd.notna(vwap.iloc[i - 1]) else False
            )
            if not (high_near and close_below and was_below):
                continue
            conf = 0.50 + (0.10 if df["is_red"].iloc[i] else 0.0)
            results.append(PatternMatch(
                name="VWAP Rejection",
                pattern_id="vwap_rejection",
                type="bearish",
                confidence=round(min(1.0, conf), 2),
                bar_index=i,
                bar_time=self._bar_time_str(df, i),
                description=f"Failed to reclaim VWAP (${v:.2f})",
                trading_implication="tighten_stop",
            ))
        return results

    def _detect_doji_at_resistance(self, df: pd.DataFrame) -> List[PatternMatch]:
        """Very small body candle near the rolling high — indecision at resistance."""
        results = []
        for i in range(5, len(df)):
            if df["body_ratio"].iloc[i] > self.doji_threshold:
                continue
            lookback = min(20, i)
            recent_high = df["high"].iloc[i - lookback: i + 1].max()
            if df["high"].iloc[i] < recent_high * 0.995:
                continue
            if df["close"].iloc[i - 1] <= df["close"].iloc[i - 3]:
                continue
            results.append(PatternMatch(
                name="Doji at Resistance",
                pattern_id="doji_resistance",
                type="reversal_warning",
                confidence=0.45,
                bar_index=i,
                bar_time=self._bar_time_str(df, i),
                description=f"Doji indecision near high ${recent_high:.2f}",
                trading_implication="tighten_stop",
            ))
        return results

    def _detect_volume_climax(self, df: pd.DataFrame) -> List[PatternMatch]:
        """Extreme volume spike — possible exhaustion of the current move."""
        results = []
        for i in range(1, len(df)):
            avg = df["avg_volume"].iloc[i]
            if pd.isna(avg) or avg == 0:
                continue
            ratio = df["volume"].iloc[i] / avg
            if ratio < self.volume_climax_multiplier:
                continue
            upper_wick_pct = (
                df["upper_shadow"].iloc[i] / df["range"].iloc[i]
                if df["range"].iloc[i] > 0 else 0
            )
            implication = "take_profit" if upper_wick_pct > 0.3 else "watch"
            conf = round(min(1.0, 0.40 + (ratio - 3) * 0.10), 2)
            results.append(PatternMatch(
                name="Volume Climax",
                pattern_id="volume_climax",
                type="reversal_warning",
                confidence=conf,
                bar_index=i,
                bar_time=self._bar_time_str(df, i),
                description=f"Volume {ratio:.1f}x average — possible exhaustion",
                trading_implication=implication,
            ))
        return results

    # ─────────────────────────────────────────────────────────────────────
    #  Scoring
    # ─────────────────────────────────────────────────────────────────────

    def _calculate_pattern_score(
        self,
        bullish: List[PatternMatch],
        bearish: List[PatternMatch],
    ) -> int:
        """0-100 pattern score for scanner integration.

        Recent patterns (last 5 bars) receive a 50% recency bonus.
        """
        if not bullish and not bearish:
            return 50  # neutral baseline

        bull_sum = sum(p.confidence for p in bullish)
        bear_sum = sum(p.confidence for p in bearish)

        if bullish:
            max_idx = max(p.bar_index for p in bullish)
            for p in bullish:
                if max_idx - p.bar_index <= 5:
                    bull_sum += p.confidence * 0.5

        if bearish:
            max_idx = max(p.bar_index for p in bearish)
            for p in bearish:
                if max_idx - p.bar_index <= 5:
                    bear_sum += p.confidence * 0.5

        net = bull_sum - bear_sum
        score = int(50 + (net / 3.0) * 50)
        return max(0, min(100, score))

    # ─────────────────────────────────────────────────────────────────────
    #  Display
    # ─────────────────────────────────────────────────────────────────────

    def display_patterns(self, summary: PatternSummary) -> None:
        """Render detected patterns as a rich table."""
        from rich.console import Console
        from rich.panel import Panel
        from rich.table import Table

        console = Console()

        signal_styles = {
            "bullish": ("🟢 BULLISH", "green"),
            "bearish": ("🔴 BEARISH", "red"),
            "neutral": ("🟡 NEUTRAL", "yellow"),
        }
        label, style = signal_styles.get(summary.net_signal, ("🟡 NEUTRAL", "yellow"))

        header = (
            f"📐 PATTERNS — {summary.ticker} — {display_time()}\n"
            f"   Signal: [{style}]{label}[/{style}]  "
            f"Confidence: {summary.net_confidence:+.2f}  "
            f"Score: {summary.pattern_score}/100\n"
            f"   Found: {len(summary.bullish_patterns)} bullish, "
            f"{len(summary.bearish_patterns)} bearish"
        )
        console.print(Panel(header, style="bold cyan", expand=True))

        if summary.total_patterns == 0:
            console.print("   [dim]No patterns detected.[/dim]\n")
            return

        table = Table(show_header=True, header_style="bold")
        table.add_column("Pattern", style="bold")
        table.add_column("Type")
        table.add_column("Conf", justify="right")
        table.add_column("Action")
        table.add_column("Description")

        all_p = sorted(
            summary.bullish_patterns + summary.bearish_patterns,
            key=lambda p: p.confidence,
            reverse=True,
        )
        for p in all_p[:10]:
            ts = "green" if p.type == "bullish" else "red"
            table.add_row(
                p.name,
                f"[{ts}]{p.type}[/{ts}]",
                f"{p.confidence:.0%}",
                p.trading_implication,
                p.description,
            )
        console.print(table)

        if summary.strongest_bullish:
            p = summary.strongest_bullish
            console.print(
                f"\n   Strongest bullish: [green]{p.name}[/green] "
                f"({p.confidence:.0%}) — {p.description}"
            )
        if summary.strongest_bearish:
            p = summary.strongest_bearish
            console.print(
                f"   Strongest bearish: [red]{p.name}[/red] "
                f"({p.confidence:.0%}) — {p.description}"
            )
        console.print()


# ─────────────────────────────────────────────────────────────────────────────
#  Main block
# ─────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import sys
    from pathlib import Path

    # Ensure project root is on sys.path when running directly
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

    from rich.console import Console
    from utils.logger import setup_logger

    setup_logger()
    console = Console()

    console.print(f"\n[bold]Testing strategy/patterns.py[/bold]")
    console.print(f"Time: {display_time()}\n")

    detector = PatternDetector()

    for ticker in ["TSLA", "AAPL", "NVDA"]:
        console.print(f"[bold]Detecting patterns for {ticker}...[/bold]")
        try:
            import yfinance as yf

            # Download 5-min bars for last 5 days
            data = yf.download(ticker, period="5d", interval="5m", progress=False)

            if data.empty:
                console.print(f"  [yellow]No data returned for {ticker}[/yellow]\n")
                continue

            # ── KEY FIX: flatten MultiIndex columns ───────────────────
            data = _flatten_columns(data)

            # Compute VWAP
            vwap_series = None
            try:
                tp = (data["high"] + data["low"] + data["close"]) / 3
                vwap_series = (tp * data["volume"]).cumsum() / data["volume"].cumsum()
            except Exception as vwap_err:
                console.print(f"  [dim]VWAP skipped: {vwap_err}[/dim]")

            summary = detector.detect(data, ticker=ticker, vwap_series=vwap_series)
            detector.display_patterns(summary)

        except Exception as e:
            console.print(f"  [red]Error for {ticker}: {e}[/red]\n")

    console.print("[green]patterns.py test complete[/green]\n")
