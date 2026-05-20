"""
strategy/core.py — Core Trading Strategy

Combines technical signals (VWAP, EMA, RSI, RVOL) with candlestick patterns
to produce actionable trade decisions. This is the final decision layer that
runs before money_manager sizes the position and order_manager executes.

Outputs a TradeSignal for each ticker analyzed, containing:
    - signal: 'long' / 'short' / 'wait' / 'avoid'
    - confidence: 0-100
    - entry_zone: (low, high) suggested entry range
    - suggested_stop: based on ATR + key levels
    - suggested_target: based on R:R ratio + resistance
    - reasons: list of why this signal was generated
    - warnings: list of what could go wrong
    - red_flags: deal-breakers that force 'avoid'

Usage:
    from strategy.core import StrategyCore
    from strategy.signals import get_quick_snapshot
    from strategy.patterns import PatternDetector

    core = StrategyCore()
    signals = get_quick_snapshot('TSLA', 0.0)
    patterns = PatternDetector().detect(ohlcv_df, 'TSLA', vwap_series)
    signal = core.analyze('TSLA', signals, patterns)
    core.display_signal(signal)

Dependencies:
    strategy/signals.py, strategy/patterns.py, config.py
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, List, Optional, Tuple

from config import cfg
from utils.market_hours import get_et_now, display_time

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
#  Dataclasses
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class TradeSignal:
    """A complete actionable trade signal for a single ticker."""

    ticker: str
    generated_at: str                       # ET ISO timestamp

    # ── Core decision ────────────────────────────────────────
    signal: str                             # 'long' / 'short' / 'wait' / 'avoid'
    confidence: int                         # 0-100
    quality_grade: str                      # 'A' / 'B' / 'C' / 'D' / 'F'

    # ── Trade setup ──────────────────────────────────────────
    entry_zone_low: float
    entry_zone_high: float
    suggested_stop: float
    suggested_target: float
    risk_reward: float                      # (target - entry) / (entry - stop)
    stop_rationale: str
    target_rationale: str

    # ── Score components ─────────────────────────────────────
    signal_score: int                       # 0-100 from signals.py
    pattern_score: int                      # 0-100 from patterns.py
    combined_score: int                     # weighted combination

    # ── Reasoning ────────────────────────────────────────────
    reasons: List[str] = field(default_factory=list)      # bullish factors
    warnings: List[str] = field(default_factory=list)     # bearish factors
    red_flags: List[str] = field(default_factory=list)    # deal-breakers

    # ── Market data snapshot ─────────────────────────────────
    price: float = 0.0
    vwap: float = 0.0
    ema_alignment: str = ""
    rsi: float = 50.0
    rvol: float = 0.0

    # ── Position sizing (from cfg) ───────────────────────────
    shares: int = 0
    position_cost: float = 0.0
    actual_risk: float = 0.0
    risk_pct: float = 0.0


@dataclass
class AnalysisResult:
    """Batch analysis result for multiple tickers."""

    analyzed_at: str
    total_analyzed: int
    signals: List[TradeSignal]
    long_signals: List[TradeSignal] = field(default_factory=list)
    short_signals: List[TradeSignal] = field(default_factory=list)
    wait_signals: List[TradeSignal] = field(default_factory=list)
    avoid_signals: List[TradeSignal] = field(default_factory=list)
    best_signal: Optional[TradeSignal] = None


# ─────────────────────────────────────────────────────────────────────────────
#  Strategy Core
# ─────────────────────────────────────────────────────────────────────────────

class StrategyCore:
    """Core trading strategy — combines signals + patterns into decisions.

    This is the intelligence layer's final output before position sizing
    and order execution. It applies trading rules, weighs evidence, detects
    red flags, and produces an actionable TradeSignal.
    """

    def __init__(
        self,
        min_confidence: int = 60,
        min_rr_ratio: float = 1.5,
        signal_weight: float = 0.60,
        pattern_weight: float = 0.40,
        atr_stop_multiplier: float = 1.0,
        target_rr_multiple: float = 2.5,
    ) -> None:
        """Initialize the strategy core with tunable parameters.

        Args:
            min_confidence: Minimum combined score (0-100) for a trade signal.
            min_rr_ratio: Minimum risk/reward ratio for a valid trade.
            signal_weight: Weight given to signals.signal_strength (0-1).
            pattern_weight: Weight given to patterns.pattern_score (0-1).
            atr_stop_multiplier: ATR multiple for stop placement.
            target_rr_multiple: R/R multiple for default target placement.
        """
        self.min_confidence = min_confidence
        self.min_rr_ratio = min_rr_ratio
        self.signal_weight = signal_weight
        self.pattern_weight = pattern_weight
        self.atr_stop_multiplier = atr_stop_multiplier
        self.target_rr_multiple = target_rr_multiple

        # Normalize weights so they sum to 1.0
        total = signal_weight + pattern_weight
        if total > 0 and abs(total - 1.0) > 0.001:
            self.signal_weight = signal_weight / total
            self.pattern_weight = pattern_weight / total

    # ─────────────────────────────────────────────────────────────────────
    #  Public API
    # ─────────────────────────────────────────────────────────────────────

    def analyze(
        self,
        ticker: str,
        signals: Any,          # SignalSnapshot from signals.py
        patterns: Any,         # PatternSummary from patterns.py
    ) -> TradeSignal:
        """Analyze a ticker and produce an actionable trade signal.

        Args:
            ticker: Ticker symbol.
            signals: SignalSnapshot from strategy.signals.
            patterns: PatternSummary from strategy.patterns.

        Returns:
            TradeSignal with all decision components populated.
        """
        # ── Combine scores ────────────────────────────────────────────
        signal_score = int(getattr(signals, "signal_strength", 0))
        pattern_score = int(getattr(patterns, "pattern_score", 50))
        combined = self._combine_scores(signal_score, pattern_score)

        # ── Determine direction ───────────────────────────────────────
        sig_dir = getattr(signals, "signal_direction", "neutral")
        pat_dir = getattr(patterns, "net_signal", "neutral")
        direction = self._resolve_direction(sig_dir, pat_dir, combined)

        # ── Build reasoning ───────────────────────────────────────────
        reasons = self._build_reasons(signals, patterns, direction)
        warnings = self._build_warnings(signals, patterns, direction)
        red_flags = self._detect_red_flags(signals, patterns)

        # ── Trade setup calculation ───────────────────────────────────
        price = float(getattr(signals, "price", 0.0))
        entry_low, entry_high = self._calculate_entry_zone(
            price, signals, patterns, direction
        )
        stop = self._calculate_stop(
            entry_high, signals, patterns, direction
        )
        target = self._calculate_target(
            entry_high, stop, signals, patterns, direction
        )
        stop_rationale = self._stop_rationale(signals, patterns, stop, direction)
        target_rationale = self._target_rationale(signals, patterns, target, direction)

        # ── Risk/reward ───────────────────────────────────────────────
        risk = abs(entry_high - stop)
        reward = abs(target - entry_high)
        rr = round(reward / risk, 2) if risk > 0 else 0.0

        # ── Final decision ────────────────────────────────────────────
        signal_type, confidence = self._make_decision(
            direction=direction,
            combined_score=combined,
            rr_ratio=rr,
            red_flags=red_flags,
            warnings=warnings,
        )

        # ── Quality grade ─────────────────────────────────────────────
        grade = self._assign_grade(confidence, rr, red_flags)

        # ── Position sizing ───────────────────────────────────────────
        shares = 0
        cost = 0.0
        actual_risk = 0.0
        risk_pct = 0.0
        if signal_type == "long" and stop > 0 and entry_high > stop:
            try:
                pos = cfg.position_size(entry_price=entry_high, stop_price=stop)
                shares = pos.get("shares", 0)
                cost = pos.get("cost", 0.0)
                actual_risk = pos.get("actual_risk", 0.0)
                risk_pct = pos.get("risk_pct", 0.0)
            except (ValueError, ZeroDivisionError, AttributeError) as e:
                logger.warning(f"Position sizing failed for {ticker}: {e}")

        ts = TradeSignal(
            ticker=ticker,
            generated_at=get_et_now().isoformat(),
            signal=signal_type,
            confidence=confidence,
            quality_grade=grade,
            entry_zone_low=round(entry_low, 2),
            entry_zone_high=round(entry_high, 2),
            suggested_stop=round(stop, 2),
            suggested_target=round(target, 2),
            risk_reward=rr,
            stop_rationale=stop_rationale,
            target_rationale=target_rationale,
            signal_score=signal_score,
            pattern_score=pattern_score,
            combined_score=combined,
            reasons=reasons,
            warnings=warnings,
            red_flags=red_flags,
            price=price,
            vwap=float(getattr(signals, "vwap", 0.0)),
            ema_alignment=getattr(signals, "ema_alignment", ""),
            rsi=float(getattr(signals, "rsi", 50.0)),
            rvol=float(getattr(signals, "rvol", 0.0)),
            shares=shares,
            position_cost=cost,
            actual_risk=actual_risk,
            risk_pct=risk_pct,
        )

        logger.info(
            f"{ticker}: {signal_type.upper()} (conf={confidence}, "
            f"grade={grade}, RR={rr:.1f}:1, score={combined})"
        )
        return ts

    def analyze_batch(
        self,
        candidates: List[Tuple[str, Any, Any]],
    ) -> AnalysisResult:
        """Analyze multiple tickers in batch.

        Args:
            candidates: List of (ticker, SignalSnapshot, PatternSummary) tuples.

        Returns:
            AnalysisResult with categorized and sorted signals.
        """
        all_signals = []
        for ticker, sigs, pats in candidates:
            try:
                ts = self.analyze(ticker, sigs, pats)
                all_signals.append(ts)
            except Exception as e:
                logger.error(f"Failed to analyze {ticker}: {e}")

        # Categorize by signal type
        long_sigs = [s for s in all_signals if s.signal == "long"]
        short_sigs = [s for s in all_signals if s.signal == "short"]
        wait_sigs = [s for s in all_signals if s.signal == "wait"]
        avoid_sigs = [s for s in all_signals if s.signal == "avoid"]

        # Sort by confidence descending
        long_sigs.sort(key=lambda s: s.confidence, reverse=True)
        short_sigs.sort(key=lambda s: s.confidence, reverse=True)

        # Best overall signal (prefer longs since day trading)
        best = None
        if long_sigs:
            best = long_sigs[0]
        elif short_sigs:
            best = short_sigs[0]

        return AnalysisResult(
            analyzed_at=get_et_now().isoformat(),
            total_analyzed=len(candidates),
            signals=all_signals,
            long_signals=long_sigs,
            short_signals=short_sigs,
            wait_signals=wait_sigs,
            avoid_signals=avoid_sigs,
            best_signal=best,
        )

    # ─────────────────────────────────────────────────────────────────────
    #  Score combination
    # ─────────────────────────────────────────────────────────────────────

    def _combine_scores(self, signal_score: int, pattern_score: int) -> int:
        """Weighted combination of signal and pattern scores."""
        combined = (
            signal_score * self.signal_weight
            + pattern_score * self.pattern_weight
        )
        return int(round(combined))

    def _resolve_direction(
        self, sig_dir: str, pat_dir: str, combined: int
    ) -> str:
        """Resolve signal direction when signals and patterns disagree.

        Priority:
        1. Both agree → use that direction
        2. One is neutral → use the non-neutral one (if combined > 55)
        3. Conflict → 'neutral' (do not trade)
        """
        if sig_dir == pat_dir:
            return sig_dir

        if sig_dir == "neutral":
            return pat_dir if combined >= 55 else "neutral"

        if pat_dir == "neutral":
            return sig_dir if combined >= 55 else "neutral"

        # Direct conflict: bullish vs bearish
        logger.warning(
            f"Signal/pattern conflict: signals={sig_dir}, patterns={pat_dir} — "
            f"refusing to trade"
        )
        return "neutral"

    # ─────────────────────────────────────────────────────────────────────
    #  Reason builders
    # ─────────────────────────────────────────────────────────────────────

    def _build_reasons(
        self, signals: Any, patterns: Any, direction: str
    ) -> List[str]:
        """Build list of factors supporting the trade direction."""
        reasons = []

        # From signals
        if direction == "long" or direction == "bullish":
            if hasattr(signals, "bullish_factors"):
                reasons.extend(signals.bullish_factors[:4])
        elif direction == "short" or direction == "bearish":
            if hasattr(signals, "bearish_factors"):
                reasons.extend(signals.bearish_factors[:4])

        # From patterns — add strongest matching pattern
        if direction in ("long", "bullish") and hasattr(patterns, "strongest_bullish"):
            sb = patterns.strongest_bullish
            if sb:
                reasons.append(
                    f"{sb.name} pattern ({sb.confidence:.0%} confidence)"
                )

        if direction in ("short", "bearish") and hasattr(patterns, "strongest_bearish"):
            sb = patterns.strongest_bearish
            if sb:
                reasons.append(
                    f"{sb.name} pattern ({sb.confidence:.0%} confidence)"
                )

        # Pattern count context
        if hasattr(patterns, "bullish_patterns") and direction in ("long", "bullish"):
            n = len(patterns.bullish_patterns)
            if n >= 3:
                reasons.append(f"{n} bullish patterns detected — strong confluence")

        return reasons

    def _build_warnings(
        self, signals: Any, patterns: Any, direction: str
    ) -> List[str]:
        """Build list of warnings or counter-evidence."""
        warnings = []

        # Add opposite-direction factors as warnings
        if direction in ("long", "bullish"):
            if hasattr(signals, "bearish_factors"):
                warnings.extend(signals.bearish_factors[:3])
        elif direction in ("short", "bearish"):
            if hasattr(signals, "bullish_factors"):
                warnings.extend(signals.bullish_factors[:3])

        # RSI extremes
        rsi = getattr(signals, "rsi", 50.0)
        if rsi > 75 and direction in ("long", "bullish"):
            warnings.append(f"RSI {rsi:.1f} extreme — chasing risk")
        if rsi < 25 and direction in ("short", "bearish"):
            warnings.append(f"RSI {rsi:.1f} extreme oversold — reversal risk")

        # Counter patterns
        if direction in ("long", "bullish") and hasattr(patterns, "strongest_bearish"):
            sb = patterns.strongest_bearish
            if sb and sb.confidence >= 0.6:
                warnings.append(
                    f"Counter-signal: {sb.name} ({sb.confidence:.0%})"
                )

        if direction in ("short", "bearish") and hasattr(patterns, "strongest_bullish"):
            sb = patterns.strongest_bullish
            if sb and sb.confidence >= 0.6:
                warnings.append(
                    f"Counter-signal: {sb.name} ({sb.confidence:.0%})"
                )

        # ATR-based warnings
        atr_pct = getattr(signals, "atr_pct", 0.0)
        if atr_pct > 5.0:
            warnings.append(f"ATR {atr_pct:.1f}% — wide stops required")

        # Gap warnings
        gap_pct = getattr(signals, "gap_pct", 0.0)
        if abs(gap_pct) > 20:
            warnings.append(
                f"Gap {gap_pct:+.1f}% — overextension and gap-fill risk"
            )

        return warnings

    def _detect_red_flags(self, signals: Any, patterns: Any) -> List[str]:
        """Detect deal-breaker conditions that force an 'avoid' decision."""
        flags = []

        # Extreme RSI
        rsi = getattr(signals, "rsi", 50.0)
        if rsi > 85:
            flags.append(f"RSI {rsi:.1f} dangerously overbought")
        if rsi < 15:
            flags.append(f"RSI {rsi:.1f} dangerously oversold")

        # Massive gap
        gap_pct = getattr(signals, "gap_pct", 0.0)
        if abs(gap_pct) > 40:
            flags.append(f"Extreme gap {gap_pct:+.1f}% — too volatile")

        # Volume climax with exhaustion
        if hasattr(patterns, "bearish_patterns"):
            climax = next(
                (p for p in patterns.bearish_patterns
                 if p.pattern_id == "volume_climax" and p.confidence >= 0.6),
                None,
            )
            if climax:
                flags.append("Volume climax detected — exhaustion likely")

        # Below-minimum RVOL (no conviction in the move)
        rvol = getattr(signals, "rvol", 0.0)
        if rvol < 0.5 and rvol > 0:
            flags.append(f"RVOL {rvol:.1f}x — no volume conviction")

        return flags

    # ─────────────────────────────────────────────────────────────────────
    #  Trade setup calculation
    # ─────────────────────────────────────────────────────────────────────

    def _calculate_entry_zone(
        self,
        price: float,
        signals: Any,
        patterns: Any,
        direction: str,
    ) -> Tuple[float, float]:
        """Calculate the entry zone (low, high) for the trade.

        Default: ±0.2% around current price.
        For long: prefer entering near VWAP or recent support.
        """
        if price <= 0:
            return 0.0, 0.0

        low = price * 0.998
        high = price * 1.002

        # Long: if price is above VWAP, allow entries down to VWAP
        if direction in ("long", "bullish"):
            vwap = float(getattr(signals, "vwap", 0.0))
            if vwap > 0 and vwap < price:
                # Use VWAP as the lower entry bound (within reason)
                distance_pct = abs(price - vwap) / price
                if distance_pct < 0.005:  # within 0.5%
                    low = max(vwap, price * 0.995)

        return low, high

    def _calculate_stop(
        self,
        entry: float,
        signals: Any,
        patterns: Any,
        direction: str,
    ) -> float:
        """Calculate suggested stop level using ATR + key levels.

        Priority order for stop placement (long trades):
        1. Pre-market low (if within reasonable range)
        2. VWAP (if below entry)
        3. ATR-based mechanical stop
        """
        if entry <= 0:
            return 0.0

        atr = float(getattr(signals, "atr", 0.0))
        atr_stop = entry - (atr * self.atr_stop_multiplier)

        if direction not in ("long", "bullish"):
            # Short trade: stop above entry
            atr_stop = entry + (atr * self.atr_stop_multiplier)
            return atr_stop

        # Long trade — try to find a key level above ATR stop
        candidates = [atr_stop]

        # Pre-market low
        pm_low = float(getattr(signals, "premarket_low", 0.0))
        if pm_low > 0 and pm_low < entry and pm_low > entry * 0.95:
            candidates.append(pm_low * 0.999)  # just below pm low

        # Day low
        day_low = float(getattr(signals, "day_low", 0.0))
        if day_low > 0 and day_low < entry and day_low > entry * 0.95:
            candidates.append(day_low * 0.999)

        # VWAP (if below entry and within range)
        vwap = float(getattr(signals, "vwap", 0.0))
        if vwap > 0 and vwap < entry and vwap > entry * 0.97:
            candidates.append(vwap * 0.998)

        # Use the highest stop (tightest risk) among valid candidates
        valid = [c for c in candidates if c > 0 and c < entry]
        if valid:
            return max(valid)

        return atr_stop

    def _calculate_target(
        self,
        entry: float,
        stop: float,
        signals: Any,
        patterns: Any,
        direction: str,
    ) -> float:
        """Calculate target price based on R/R + resistance levels."""
        if entry <= 0 or stop <= 0:
            return 0.0

        risk = abs(entry - stop)
        if risk == 0:
            return 0.0

        # Default: target_rr_multiple × risk
        if direction in ("long", "bullish"):
            default_target = entry + (risk * self.target_rr_multiple)
        else:
            default_target = entry - (risk * self.target_rr_multiple)

        # For longs, check if there's a recent high that makes sense as target
        if direction in ("long", "bullish"):
            day_high = float(getattr(signals, "day_high", 0.0))
            pm_high = float(getattr(signals, "premarket_high", 0.0))
            candidates = [default_target]
            if day_high > entry:
                candidates.append(day_high)
            if pm_high > entry:
                candidates.append(pm_high)

            # Use the closest target above entry but require min RR
            min_target = entry + (risk * self.min_rr_ratio)
            valid = [c for c in candidates if c >= min_target]
            if valid:
                return min(valid)  # nearest valid target

        return default_target

    def _stop_rationale(
        self, signals: Any, patterns: Any, stop: float, direction: str
    ) -> str:
        """Generate human-readable explanation for the stop level."""
        if stop <= 0:
            return "No valid stop level"

        pm_low = float(getattr(signals, "premarket_low", 0.0))
        day_low = float(getattr(signals, "day_low", 0.0))
        vwap = float(getattr(signals, "vwap", 0.0))
        atr = float(getattr(signals, "atr", 0.0))

        tolerance = 0.01

        if pm_low > 0 and abs(stop - pm_low * 0.999) / pm_low < tolerance:
            return f"Below pre-market low ${pm_low:.2f}"
        if day_low > 0 and abs(stop - day_low * 0.999) / day_low < tolerance:
            return f"Below day low ${day_low:.2f}"
        if vwap > 0 and abs(stop - vwap * 0.998) / vwap < tolerance:
            return f"Below VWAP ${vwap:.2f}"
        if atr > 0:
            return f"ATR-based ({atr:.2f} × {self.atr_stop_multiplier})"
        return "Mechanical stop"

    def _target_rationale(
        self, signals: Any, patterns: Any, target: float, direction: str
    ) -> str:
        """Generate human-readable explanation for the target level."""
        if target <= 0:
            return "No valid target"

        day_high = float(getattr(signals, "day_high", 0.0))
        pm_high = float(getattr(signals, "premarket_high", 0.0))

        tolerance = 0.005

        if day_high > 0 and abs(target - day_high) / day_high < tolerance:
            return f"Day high resistance ${day_high:.2f}"
        if pm_high > 0 and abs(target - pm_high) / pm_high < tolerance:
            return f"Pre-market high ${pm_high:.2f}"
        return f"{self.target_rr_multiple:.1f}:1 R/R extension"

    # ─────────────────────────────────────────────────────────────────────
    #  Decision logic
    # ─────────────────────────────────────────────────────────────────────

    def _make_decision(
        self,
        direction: str,
        combined_score: int,
        rr_ratio: float,
        red_flags: List[str],
        warnings: List[str],
    ) -> Tuple[str, int]:
        """Make the final trade decision.

        Returns:
            (signal_type, confidence) where signal_type is one of:
            'long' / 'short' / 'wait' / 'avoid'
        """
        # Red flags → always avoid
        if red_flags:
            return "avoid", 0

        # Neutral direction → wait
        if direction == "neutral":
            return "wait", combined_score

        # Below minimum confidence → wait
        if combined_score < self.min_confidence:
            return "wait", combined_score

        # Below minimum R/R → wait (the setup isn't worth the risk)
        if rr_ratio < self.min_rr_ratio:
            return "wait", combined_score

        # Confidence reduction for warnings
        confidence = combined_score
        confidence -= min(15, len(warnings) * 3)
        confidence = max(0, min(100, confidence))

        # Final direction mapping
        if direction in ("long", "bullish"):
            return "long", confidence
        if direction in ("short", "bearish"):
            return "short", confidence

        return "wait", confidence

    def _assign_grade(
        self, confidence: int, rr: float, red_flags: List[str]
    ) -> str:
        """Assign a letter grade to the trade signal."""
        if red_flags:
            return "F"
        if confidence >= 85 and rr >= 2.5:
            return "A"
        if confidence >= 75 and rr >= 2.0:
            return "B"
        if confidence >= 60 and rr >= 1.5:
            return "C"
        if confidence >= 50:
            return "D"
        return "F"

    # ─────────────────────────────────────────────────────────────────────
    #  Display
    # ─────────────────────────────────────────────────────────────────────

    def display_signal(self, signal: TradeSignal) -> None:
        """Render a single trade signal with full detail."""
        from rich.console import Console
        from rich.panel import Panel

        console = Console()

        # Signal styling
        signal_styles = {
            "long": ("🟢 LONG", "bold green"),
            "short": ("🔴 SHORT", "bold red"),
            "wait": ("🟡 WAIT", "yellow"),
            "avoid": ("⛔ AVOID", "bold red on white"),
        }
        label, style = signal_styles.get(
            signal.signal, ("🟡 UNKNOWN", "yellow")
        )

        # Grade styling
        grade_styles = {
            "A": "bold green",
            "B": "green",
            "C": "yellow",
            "D": "orange1",
            "F": "bold red",
        }
        gs = grade_styles.get(signal.quality_grade, "white")

        header = (
            f"🎯 STRATEGY — {signal.ticker} ${signal.price:.2f}\n"
            f"   {display_time()}\n"
            f"   Decision: [{style}]{label}[/{style}]  "
            f"Confidence: {signal.confidence}/100  "
            f"Grade: [{gs}]{signal.quality_grade}[/{gs}]"
        )
        console.print(Panel(header, style="bold cyan", expand=True))

        # Trade setup
        if signal.signal in ("long", "short"):
            console.print(f"\n  [bold]TRADE SETUP[/bold]")
            console.print(
                f"    Entry  : ${signal.entry_zone_low:.2f} – "
                f"${signal.entry_zone_high:.2f}"
            )
            console.print(
                f"    Stop   : ${signal.suggested_stop:.2f}  "
                f"({signal.stop_rationale})"
            )
            console.print(
                f"    Target : ${signal.suggested_target:.2f}  "
                f"({signal.target_rationale})"
            )
            console.print(
                f"    R/R    : {signal.risk_reward:.1f}:1"
            )

            if signal.shares > 0:
                console.print(
                    f"    Shares : {signal.shares}  "
                    f"Cost: ${signal.position_cost:,.2f}  "
                    f"Risk: ${signal.actual_risk:.2f} "
                    f"({signal.risk_pct:.1f}%)"
                )

        # Score breakdown
        console.print(f"\n  [bold]SCORE BREAKDOWN[/bold]")
        console.print(
            f"    Signals: {signal.signal_score}/100 "
            f"(weight {self.signal_weight:.0%})"
        )
        console.print(
            f"    Patterns: {signal.pattern_score}/100 "
            f"(weight {self.pattern_weight:.0%})"
        )
        console.print(
            f"    Combined: [bold]{signal.combined_score}/100[/bold]"
        )

        # Market snapshot
        console.print(f"\n  [bold]MARKET SNAPSHOT[/bold]")
        console.print(
            f"    VWAP: ${signal.vwap:.2f}  "
            f"EMA: {signal.ema_alignment.upper().replace('_', ' ')}  "
            f"RSI: {signal.rsi:.0f}  "
            f"RVOL: {signal.rvol:.1f}x"
        )

        # Reasons
        if signal.reasons:
            console.print(f"\n  [bold green]✅ REASONS[/bold green]")
            for r in signal.reasons[:6]:
                console.print(f"    [green]•[/green] {r}")

        # Warnings
        if signal.warnings:
            console.print(f"\n  [bold yellow]⚠️  WARNINGS[/bold yellow]")
            for w in signal.warnings[:5]:
                console.print(f"    [yellow]•[/yellow] {w}")

        # Red flags
        if signal.red_flags:
            console.print(f"\n  [bold red]⛔ RED FLAGS[/bold red]")
            for f in signal.red_flags:
                console.print(f"    [bold red]•[/bold red] {f}")

        # Action prompt
        if signal.signal == "long":
            console.print(
                f"\n  [bold]To execute:[/bold] [green]confirm {signal.ticker} "
                f"{signal.entry_zone_high:.2f} {signal.suggested_stop:.2f} "
                f"{signal.suggested_target:.2f}[/green]\n"
            )
        elif signal.signal == "wait":
            console.print(
                f"\n  [yellow]Wait for setup to improve "
                f"(need confidence ≥{self.min_confidence}, "
                f"R/R ≥{self.min_rr_ratio:.1f}).[/yellow]\n"
            )
        elif signal.signal == "avoid":
            console.print(
                f"\n  [bold red]Do not trade — red flags present.[/bold red]\n"
            )
        else:
            console.print()

    def display_batch(self, result: AnalysisResult) -> None:
        """Render a batch analysis result with all signals."""
        from rich.console import Console
        from rich.table import Table
        from rich.panel import Panel

        console = Console()

        header = (
            f"🎯 STRATEGY ANALYSIS — {display_time()}\n"
            f"   Analyzed: {result.total_analyzed} tickers\n"
            f"   Longs: {len(result.long_signals)}  "
            f"Shorts: {len(result.short_signals)}  "
            f"Wait: {len(result.wait_signals)}  "
            f"Avoid: {len(result.avoid_signals)}"
        )
        console.print(Panel(header, style="bold cyan", expand=True))

        if not result.signals:
            console.print("\n  [dim]No signals generated.[/dim]\n")
            return

        # Summary table
        table = Table(show_header=True, header_style="bold")
        table.add_column("Ticker", style="bold")
        table.add_column("Signal")
        table.add_column("Grade")
        table.add_column("Conf", justify="right")
        table.add_column("RR", justify="right")
        table.add_column("Entry", justify="right")
        table.add_column("Stop", justify="right")
        table.add_column("Target", justify="right")

        # Sort: longs first (by confidence), then shorts, then wait, then avoid
        ordered = (
            result.long_signals
            + result.short_signals
            + result.wait_signals
            + result.avoid_signals
        )

        signal_colors = {
            "long": "green",
            "short": "red",
            "wait": "yellow",
            "avoid": "bold red",
        }

        for s in ordered:
            sc = signal_colors.get(s.signal, "white")
            table.add_row(
                s.ticker,
                f"[{sc}]{s.signal.upper()}[/{sc}]",
                s.quality_grade,
                str(s.confidence),
                f"{s.risk_reward:.1f}",
                f"${s.entry_zone_high:.2f}",
                f"${s.suggested_stop:.2f}",
                f"${s.suggested_target:.2f}",
            )

        console.print(table)

        # Highlight best signal
        if result.best_signal:
            best = result.best_signal
            console.print(
                f"\n  💡 [bold]Best signal: {best.ticker}[/bold] — "
                f"{best.signal.upper()} grade {best.quality_grade}, "
                f"confidence {best.confidence}/100, "
                f"R/R {best.risk_reward:.1f}:1"
            )
            if best.signal == "long":
                console.print(
                    f"  To execute: [green]confirm {best.ticker} "
                    f"{best.entry_zone_high:.2f} "
                    f"{best.suggested_stop:.2f} "
                    f"{best.suggested_target:.2f}[/green]\n"
                )
        else:
            console.print(
                "\n  [yellow]No trade-worthy signals — wait for better setups.[/yellow]\n"
            )


# ─────────────────────────────────────────────────────────────────────────────
#  Main block — test with real market data
# ─────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import sys
    from pathlib import Path

    # Ensure project root is on sys.path
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

    from rich.console import Console
    from utils.logger import setup_logger

    setup_logger()
    console = Console()

    console.print(f"\n[bold]Testing strategy/core.py[/bold]")
    console.print(f"Time: {display_time()}\n")

    core = StrategyCore()

    # Import the actual modules we'll feed data through
    try:
        from strategy.signals import get_quick_snapshot
        from strategy.patterns import PatternDetector, _flatten_columns
        import yfinance as yf
    except ImportError as e:
        console.print(f"[red]Missing dependency: {e}[/red]")
        sys.exit(1)

    test_tickers = ["TSLA", "AAPL", "NVDA"]
    detector = PatternDetector()
    candidates = []

    for ticker in test_tickers:
        console.print(f"[bold]Analyzing {ticker}...[/bold]")

        try:
            # Get signals
            signals = get_quick_snapshot(ticker, 0.0)

            # Get patterns
            data = yf.download(ticker, period="5d", interval="5m", progress=False)
            if data.empty:
                console.print(f"  [yellow]No data for {ticker}[/yellow]")
                continue

            data = _flatten_columns(data)

            # VWAP
            vwap_series = None
            try:
                tp = (data["high"] + data["low"] + data["close"]) / 3
                vwap_series = (tp * data["volume"]).cumsum() / data["volume"].cumsum()
            except Exception:
                pass

            patterns = detector.detect(data, ticker=ticker, vwap_series=vwap_series)

            candidates.append((ticker, signals, patterns))

        except Exception as e:
            console.print(f"  [red]Error analyzing {ticker}: {e}[/red]")

    if not candidates:
        console.print("[red]No candidates analyzed successfully.[/red]")
        sys.exit(1)

    # Run individual analysis on first ticker for detailed view
    console.print(f"\n[bold]Detailed signal for {candidates[0][0]}:[/bold]\n")
    first_signal = core.analyze(*candidates[0])
    core.display_signal(first_signal)

    # Run batch analysis
    console.print(f"\n[bold]Batch analysis summary:[/bold]\n")
    result = core.analyze_batch(candidates)
    core.display_batch(result)

    console.print(f"\n[green]core.py test complete[/green]\n")