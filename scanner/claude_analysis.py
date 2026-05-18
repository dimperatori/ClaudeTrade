"""
scanner/claude_analysis.py — Phase 3: Claude News & Catalyst Analysis

Uses Claude Opus (cfg.llm_analysis_model) to perform deep analysis
of each candidate's news, catalysts, and market context. Adjusts
scores and identifies red flags.

Analysis includes:
    - Web search for news/catalyst per ticker
    - Catalyst score assignment
    - Broader market context (SPY direction, sector ETF)
    - Red flag detection (dilution, reverse splits, halt history)
    - Output ranked top 5 with entry zone, stop, target

Usage:
    from scanner.claude_analysis import ClaudeAnalyzer
    analyzer = ClaudeAnalyzer()
    result = analyzer.analyze(scored_candidates)
    analyzer.display_watchlist(result)

Dependencies:
    pip install anthropic yfinance rich
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import anthropic  # pip install anthropic

from config import cfg
from utils.logger import get_logger
from utils.market_hours import get_et_now, display_time, minutes_to_open
from data import store

logger = get_logger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
#  Dataclasses
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class CatalystAnalysis:
    """Claude's assessment of the news/catalyst for a single ticker."""

    ticker: str

    # News
    headlines: List[str] = field(default_factory=list)
    catalyst_type: str = "unknown"
    # Valid: earnings / fda / merger / contract / analyst /
    #        sector / technical / unknown
    catalyst_strength: str = "none"   # strong / moderate / weak / none
    catalyst_age_hours: float = 999.0
    catalyst_description: str = "No catalyst identified."

    # Market context
    sector_sentiment: str = "neutral"   # bullish / neutral / bearish
    spy_correlation: str = "unknown"    # with_market / independent / inverse

    # Risk flags
    red_flags: List[str] = field(default_factory=list)
    dilution_risk: bool = False
    halt_history: bool = False
    promotion_risk: bool = False

    # Refined trade setup
    refined_entry_low: float = 0.0
    refined_entry_high: float = 0.0
    refined_stop: float = 0.0
    refined_target: float = 0.0
    refined_rr: float = 0.0
    stop_rationale: str = ""
    target_rationale: str = ""

    # Score adjustment
    score_adjustment: int = 0         # clamped to -20 .. +10
    adjustment_reason: str = ""

    # Meta
    analysis_ok: bool = True
    error_message: str = ""
    tokens_used: int = 0
    cost_estimate_usd: float = 0.0


@dataclass
class WatchlistEntry:
    """Final watchlist entry shown to the trader at 09:25 ET."""

    rank: int
    ticker: str
    price: float

    # Scores
    base_score: int = 0
    claude_adjustment: int = 0
    final_score: int = 0
    grade: str = "D"

    # Signals summary
    signal_direction: str = "neutral"
    signal_strength: int = 0
    ema_alignment: str = "neutral"
    rsi: float = 50.0
    rvol: float = 0.0
    vwap_position: str = "at"

    # Catalyst
    catalyst_type: str = "unknown"
    catalyst_strength: str = "none"
    catalyst_description: str = ""
    catalyst_age_hours: float = 999.0

    # Trade setup (Claude-refined)
    entry_zone_low: float = 0.0
    entry_zone_high: float = 0.0
    stop_price: float = 0.0
    target_price: float = 0.0
    risk_reward: float = 0.0
    stop_rationale: str = ""
    target_rationale: str = ""

    # Position sizing
    shares: int = 0
    position_cost: float = 0.0
    actual_risk: float = 0.0
    risk_pct: float = 0.0

    # Flags
    red_flags: List[str] = field(default_factory=list)
    has_red_flags: bool = False

    analyzed_at: str = ""


@dataclass
class WatchlistResult:
    """Complete output of the claude_analysis phase."""

    generated_at: str = ""
    market_opens_in_minutes: int = 0
    spy_direction: str = "neutral"
    market_context: str = ""
    entries: List[WatchlistEntry] = field(default_factory=list)
    analysis_elapsed_seconds: float = 0.0
    total_api_cost_usd: float = 0.0


# ─────────────────────────────────────────────────────────────────────────────
#  Main Class
# ─────────────────────────────────────────────────────────────────────────────

class ClaudeAnalyzer:
    """Uses Claude to analyze news, catalysts, and market context for candidates.

    This is the intelligence layer of the scanner — it enriches scored candidates
    with real-world news, identifies catalysts, detects red flags, and refines
    trade setups using key levels rather than mechanical ATR stops.
    """

    def __init__(self) -> None:
        """Initialize the Claude analyzer with Anthropic client."""
        self.client = anthropic.Anthropic(api_key=cfg.anthropic_api_key)
        self.model = cfg.llm_analysis_model
        self.max_tokens = cfg.llm_analysis_max_tokens
        self._market_context: Optional[Dict] = None

    # ─────────────────────────────────────────────────────────────────────
    #  Public API
    # ─────────────────────────────────────────────────────────────────────

    def analyze(self, scoring_run: Any) -> WatchlistResult:
        """Run Claude analysis on all top candidates and produce final watchlist.

        Args:
            scoring_run: A ``ScoringRun`` from ``scanner.scoring`` with
                         ``.top_5`` and ``.all_results`` attributes.

        Returns:
            WatchlistResult with entries sorted by final_score descending.
        """
        from rich.console import Console
        console = Console()

        start = time.time()

        # Fetch market context first (shared across all candidates)
        ctx = self._check_market_context()
        spy_direction = ctx["direction"]
        market_sentence = ctx["sentence"]

        candidates = getattr(scoring_run, "top_5", [])
        if not candidates:
            candidates = getattr(scoring_run, "all_results", [])[:cfg.watchlist_size]

        n = len(candidates)
        logger.info(f"Starting Claude analysis of {n} candidates")
        console.print(f"\n[bold]🤖 Claude Analysis — {display_time()}[/bold]")
        console.print(f"   Market: {market_sentence}")
        console.print(f"   Analysing {n} candidates using {self.model}\n")

        entries: List[WatchlistEntry] = []
        total_cost = 0.0

        for i, cand in enumerate(candidates, 1):
            console.print(
                f"   🤖 [{i}/{n}] Analysing {cand.ticker} "
                f"${cand.price:.2f}...",
                end=" ",
            )

            analysis = self._analyze_single(cand, market_sentence)
            total_cost += analysis.cost_estimate_usd

            entry = self._build_watchlist_entry(cand, analysis, rank=0)
            entries.append(entry)

            # Progress output
            if analysis.analysis_ok:
                adj_str = (
                    f"{analysis.score_adjustment:+d}"
                    if analysis.score_adjustment != 0
                    else "±0"
                )
                icon = "✅" if analysis.score_adjustment >= 0 else "⚠️ "
                console.print(
                    f"{icon} {analysis.catalyst_type} "
                    f"({analysis.catalyst_strength}) → "
                    f"score {entry.base_score}→{entry.final_score} ({adj_str})"
                )
            else:
                console.print(
                    f"[red]❌ Failed: {analysis.error_message}[/red]"
                )

            # Rate limit between API calls
            if i < n:
                time.sleep(1.0)

        # Sort by final_score descending and reassign ranks
        entries.sort(key=lambda e: e.final_score, reverse=True)
        for rank, entry in enumerate(entries, 1):
            entry.rank = rank

        entries = entries[: cfg.watchlist_size]
        elapsed = time.time() - start

        # Persist to store
        self._save_to_store(entries)

        result = WatchlistResult(
            generated_at=get_et_now().isoformat(),
            market_opens_in_minutes=minutes_to_open(),
            spy_direction=spy_direction,
            market_context=market_sentence,
            entries=entries,
            analysis_elapsed_seconds=round(elapsed, 1),
            total_api_cost_usd=round(total_cost, 4),
        )

        logger.info(
            f"Claude analysis complete — {n} candidates, "
            f"{elapsed:.1f}s, ~${total_cost:.3f}"
        )
        return result

    # ─────────────────────────────────────────────────────────────────────
    #  Single candidate analysis
    # ─────────────────────────────────────────────────────────────────────

    def _analyze_single(
        self, candidate: Any, market_context: str
    ) -> CatalystAnalysis:
        """Analyze a single candidate via Claude API with web search.

        Args:
            candidate: A ScoredCandidate from scanner.scoring.
            market_context: Human-readable market context sentence.

        Returns:
            CatalystAnalysis with all fields populated.
        """
        sig = getattr(candidate, "signals", None)
        res = getattr(candidate, "research", None)

        prompt = self._build_analysis_prompt(
            ticker=candidate.ticker,
            price=candidate.price,
            gap_pct=getattr(sig, "gap_pct", 0.0) if sig else 0.0,
            rvol=getattr(sig, "rvol", 0.0) if sig else 0.0,
            vwap=getattr(sig, "vwap", candidate.price) if sig else candidate.price,
            price_vs_vwap=getattr(sig, "price_vs_vwap", "at") if sig else "at",
            ema_alignment=getattr(sig, "ema_alignment", "neutral") if sig else "neutral",
            rsi=getattr(sig, "rsi", 50.0) if sig else 50.0,
            rsi_zone=getattr(sig, "rsi_zone", "healthy") if sig else "healthy",
            atr=getattr(sig, "atr", 0.0) if sig else 0.0,
            atr_pct=getattr(sig, "atr_pct", 0.0) if sig else 0.0,
            float_shares_M=getattr(res, "float_shares_M", 0.0) if res else 0.0,
            short_float_pct=getattr(res, "short_float_pct", 0.0) if res else 0.0,
            base_score=(
                candidate.breakdown.total_score
                if hasattr(candidate, "breakdown")
                else 0
            ),
            suggested_stop=getattr(candidate, "suggested_stop", 0.0),
            suggested_target=getattr(candidate, "suggested_target", 0.0),
            entry_zone_high=getattr(
                candidate, "entry_zone_high", candidate.price
            ),
            market_context=market_context,
        )

        for attempt in range(2):  # one retry on timeout
            try:
                logger.info(
                    f"Claude API call for {candidate.ticker} "
                    f"(attempt {attempt + 1}) model={self.model}"
                )
                response = self.client.messages.create(
                    model=self.model,
                    max_tokens=self.max_tokens,
                    tools=[
                        {"type": "web_search_20250305", "name": "web_search"}
                    ],
                    messages=[{"role": "user", "content": prompt}],
                )
                return self._parse_response(response, candidate.ticker, candidate.price)

            except anthropic.APITimeoutError:
                logger.warning(
                    f"Claude API timeout for {candidate.ticker} "
                    f"(attempt {attempt + 1})"
                )
                if attempt == 0:
                    time.sleep(2)
                    continue
                return self._default_analysis(
                    candidate.ticker, "API timeout after 2 attempts"
                )

            except anthropic.APIStatusError as exc:
                logger.error(f"Claude API error for {candidate.ticker}: {exc}")
                return self._default_analysis(
                    candidate.ticker, f"API error: {exc.status_code}"
                )

            except Exception as exc:
                logger.error(
                    f"Unexpected error analysing {candidate.ticker}: {exc}"
                )
                return self._default_analysis(candidate.ticker, str(exc))

        return self._default_analysis(candidate.ticker, "Exhausted retries")

    # ─────────────────────────────────────────────────────────────────────
    #  Prompt builder
    # ─────────────────────────────────────────────────────────────────────

    def _build_analysis_prompt(
        self,
        ticker: str,
        price: float,
        gap_pct: float,
        rvol: float,
        vwap: float,
        price_vs_vwap: str,
        ema_alignment: str,
        rsi: float,
        rsi_zone: str,
        atr: float,
        atr_pct: float,
        float_shares_M: float,
        short_float_pct: float,
        base_score: int,
        suggested_stop: float,
        suggested_target: float,
        entry_zone_high: float,
        market_context: str,
    ) -> str:
        """Build the structured prompt sent to Claude for each candidate."""
        now = get_et_now()
        date_str = now.strftime("%B %d, %Y")
        time_str = now.strftime("%H:%M ET")
        date_short = now.strftime("%Y-%m-%d")

        return f"""You are an expert day trader assistant analyzing a stock for a
semi-automatic trading system. Today is {date_str}. Current time: {time_str}.

STOCK TO ANALYZE: {ticker} at ${price:.2f}

CURRENT TECHNICAL DATA:
- Gap today: {gap_pct:+.1f}%
- RVOL: {rvol:.1f}x average volume
- VWAP: ${vwap:.2f} (price is {price_vs_vwap} VWAP)
- EMA alignment: {ema_alignment}
- RSI: {rsi:.1f} ({rsi_zone})
- ATR: ${atr:.2f} ({atr_pct:.1f}%)
- Float: {float_shares_M:.1f}M shares
- Short interest: {short_float_pct:.1f}%
- Pre-market scanner score: {base_score}/100

MARKET CONTEXT: {market_context}

BUDGET CONSTRAINTS:
- Max loss per trade: ${cfg.max_loss_per_trade:.2f}
- Max position size: ${cfg.max_position_usd:.2f}

YOUR TASKS:

1. SEARCH FOR NEWS: Search "{ticker} stock news today" and
   "{ticker} stock {date_short}".
   Find the PRIMARY catalyst driving today's move.

2. ASSESS CATALYST: Classify as ONE of:
   earnings / fda / merger / contract / analyst / sector / technical / unknown
   Rate strength: strong / moderate / weak / none

3. CHECK RED FLAGS: Search for any of:
   - Recent dilution or share offerings
   - Trading halt history (last 30 days)
   - Pump-and-dump promotion signals
   - SEC investigations or warnings

4. ASSESS MARKET CONTEXT:
   - Is {ticker} moving with or against the overall market?
   - Is the sector bullish or bearish today?

5. REFINE TRADE SETUP:
   Current mechanical setup:
     Entry ~${entry_zone_high:.2f}, Stop ${suggested_stop:.2f},
     Target ${suggested_target:.2f}

   Using news and KEY TECHNICAL LEVELS (support, resistance,
   pre-market high/low, VWAP, prior day levels):
   - Refine the entry zone
   - Place the stop at a KEY LEVEL, not just ATR
   - Place the target at a KEY RESISTANCE level
   - Recalculate risk/reward

6. SCORE ADJUSTMENT:
   Should the base score of {base_score}/100 be adjusted?
   - Strong confirmed catalyst: +5 to +10
   - Weak / no catalyst: -5 to -10
   - Red flags found: -10 to -20
   - Perfect setup alignment: +5
   Range: -20 to +10 only.

RESPOND IN THIS EXACT JSON FORMAT — no other text before or after the JSON:
{{
    "headlines": ["headline1", "headline2", "headline3"],
    "catalyst_type": "earnings",
    "catalyst_strength": "strong",
    "catalyst_age_hours": 2.5,
    "catalyst_description": "Beat EPS by 15%, revenue up 40% YoY",
    "sector_sentiment": "bullish",
    "spy_correlation": "independent",
    "red_flags": [],
    "dilution_risk": false,
    "halt_history": false,
    "promotion_risk": false,
    "refined_entry_low": 0.00,
    "refined_entry_high": 0.00,
    "refined_stop": 0.00,
    "refined_target": 0.00,
    "refined_rr": 0.0,
    "stop_rationale": "Pre-market low at $X — key support",
    "target_rationale": "Prior resistance at $X",
    "score_adjustment": 0,
    "adjustment_reason": "Reason for adjustment"
}}"""

    # ─────────────────────────────────────────────────────────────────────
    #  Response parsing
    # ─────────────────────────────────────────────────────────────────────

    def _parse_response(
        self, response: Any, ticker: str, price: float
    ) -> CatalystAnalysis:
        """Parse Claude's JSON response into a CatalystAnalysis.

        Extracts only text blocks from response (skipping tool_use and
        tool_result blocks), finds JSON, validates fields, and clamps
        score adjustments.
        """
        text = self._extract_text(response)
        data = self._extract_json(text)

        input_tokens = getattr(response.usage, "input_tokens", 0)
        output_tokens = getattr(response.usage, "output_tokens", 0)
        cost = self._estimate_cost(input_tokens, output_tokens)

        if data is None:
            logger.warning(
                f"Could not parse JSON from Claude response for {ticker}"
            )
            result = self._default_analysis(ticker, "JSON parse failure")
            result.tokens_used = input_tokens + output_tokens
            result.cost_estimate_usd = cost
            return result

        # Clamp score adjustment
        adj = max(-20, min(10, int(data.get("score_adjustment", 0))))

        # Validate refined R/R — force downgrade if below 1.5
        refined_rr = float(data.get("refined_rr", 0.0))
        if 0 < refined_rr < 1.5:
            adj = min(adj, -10)
            reason = data.get("adjustment_reason", "")
            data["adjustment_reason"] = (
                f"{reason} R/R {refined_rr:.1f} below 1.5 — forced downgrade."
            )

        # Detect red flags from structured fields
        red_flags = list(data.get("red_flags", []))
        red_flags = self._detect_red_flags(ticker, data, red_flags)

        return CatalystAnalysis(
            ticker=ticker,
            headlines=data.get("headlines", [])[:3],
            catalyst_type=data.get("catalyst_type", "unknown"),
            catalyst_strength=data.get("catalyst_strength", "none"),
            catalyst_age_hours=float(data.get("catalyst_age_hours", 999.0)),
            catalyst_description=data.get(
                "catalyst_description", "No catalyst identified."
            ),
            sector_sentiment=data.get("sector_sentiment", "neutral"),
            spy_correlation=data.get("spy_correlation", "unknown"),
            red_flags=red_flags,
            dilution_risk=bool(data.get("dilution_risk", False)),
            halt_history=bool(data.get("halt_history", False)),
            promotion_risk=bool(data.get("promotion_risk", False)),
            refined_entry_low=float(
                data.get("refined_entry_low", price * 0.998)
            ),
            refined_entry_high=float(
                data.get("refined_entry_high", price * 1.002)
            ),
            refined_stop=float(data.get("refined_stop", 0.0)),
            refined_target=float(data.get("refined_target", 0.0)),
            refined_rr=refined_rr,
            stop_rationale=data.get("stop_rationale", ""),
            target_rationale=data.get("target_rationale", ""),
            score_adjustment=adj,
            adjustment_reason=data.get("adjustment_reason", ""),
            analysis_ok=True,
            error_message="",
            tokens_used=input_tokens + output_tokens,
            cost_estimate_usd=cost,
        )

    def _extract_text(self, response: Any) -> str:
        """Pull only the text content blocks from a Claude response.

        Responses may contain text, tool_use, and tool_result blocks
        when web_search is enabled. Only text blocks matter for parsing.
        """
        parts: List[str] = []
        for block in response.content:
            if hasattr(block, "text") and block.type == "text":
                parts.append(block.text)
        return "\n".join(parts)

    def _extract_json(self, text: str) -> Optional[Dict]:
        """Find and parse the first JSON object in text.

        Handles markdown fences, preambles, and postambles gracefully.
        """
        # Strip markdown fences
        cleaned = re.sub(r"```(?:json)?\s*", "", text)
        cleaned = re.sub(r"```", "", cleaned)

        # Try direct parse
        try:
            return json.loads(cleaned.strip())
        except json.JSONDecodeError:
            pass

        # Find first { ... } block
        match = re.search(r"\{[\s\S]+\}", cleaned)
        if match:
            try:
                return json.loads(match.group())
            except json.JSONDecodeError:
                pass

        return None

    def _estimate_cost(self, input_tokens: int, output_tokens: int) -> float:
        """Rough cost estimate based on model pricing."""
        # Opus: ~$5/M input, ~$25/M output
        # Sonnet: ~$3/M input, ~$15/M output
        if "opus" in self.model.lower():
            return (input_tokens * 5.0 / 1_000_000) + (
                output_tokens * 25.0 / 1_000_000
            )
        return (input_tokens * 3.0 / 1_000_000) + (
            output_tokens * 15.0 / 1_000_000
        )

    def _default_analysis(
        self, ticker: str, reason: str
    ) -> CatalystAnalysis:
        """Return a safe default when Claude analysis fails."""
        logger.warning(f"Using default analysis for {ticker}: {reason}")
        return CatalystAnalysis(
            ticker=ticker,
            analysis_ok=False,
            error_message=reason,
            score_adjustment=0,
            adjustment_reason=f"Analysis failed: {reason}",
        )

    # ─────────────────────────────────────────────────────────────────────
    #  Market context
    # ─────────────────────────────────────────────────────────────────────

    def _check_market_context(self) -> Dict:
        """Check broader market context: SPY direction, QQQ, overall tone.

        Caches result so it's only fetched once per analysis run.

        Returns:
            Dict with 'direction' (bullish/neutral/bearish) and 'sentence'.
        """
        if self._market_context is not None:
            return self._market_context

        try:
            import yfinance as yf

            spy = yf.Ticker("SPY")
            qqq = yf.Ticker("QQQ")

            spy_hist = spy.history(period="2d")
            qqq_hist = qqq.history(period="2d")

            if len(spy_hist) < 2 or len(qqq_hist) < 2:
                self._market_context = {
                    "direction": "neutral",
                    "sentence": "Market context unavailable — insufficient data.",
                }
                return self._market_context

            spy_prev = spy_hist["Close"].iloc[-2]
            spy_last = spy_hist["Close"].iloc[-1]
            qqq_prev = qqq_hist["Close"].iloc[-2]
            qqq_last = qqq_hist["Close"].iloc[-1]

            spy_chg = ((spy_last - spy_prev) / spy_prev) * 100
            qqq_chg = ((qqq_last - qqq_prev) / qqq_prev) * 100

            if spy_chg > 0.3:
                direction = "bullish"
                sentence = (
                    f"SPY up {spy_chg:+.1f}%, QQQ {qqq_chg:+.1f}% — "
                    "bullish market tone."
                )
            elif spy_chg < -0.3:
                direction = "bearish"
                sentence = (
                    f"SPY down {spy_chg:+.1f}%, QQQ {qqq_chg:+.1f}% — "
                    "cautious market tone."
                )
            else:
                direction = "neutral"
                sentence = (
                    f"SPY flat {spy_chg:+.1f}%, QQQ {qqq_chg:+.1f}% — "
                    "stock-specific moves favoured."
                )

            logger.info(f"Market context: {sentence}")
            self._market_context = {
                "direction": direction,
                "sentence": sentence,
            }

        except Exception as exc:
            logger.warning(f"Market context fetch failed: {exc}")
            self._market_context = {
                "direction": "neutral",
                "sentence": "Market context unavailable.",
            }

        return self._market_context

    # ─────────────────────────────────────────────────────────────────────
    #  Red flag detection
    # ─────────────────────────────────────────────────────────────────────

    def _detect_red_flags(
        self, ticker: str, data: Dict, existing_flags: List[str]
    ) -> List[str]:
        """Detect red flags from Claude's structured response fields.

        Supplements any red_flags Claude already returned in the JSON
        with additional rule-based checks on the parsed fields.

        Args:
            ticker: Ticker symbol.
            data: Parsed JSON dict from Claude's response.
            existing_flags: Red flags already in Claude's response.

        Returns:
            Deduplicated list of all red flag descriptions.
        """
        flags = list(existing_flags)

        if data.get("dilution_risk", False):
            flag = f"⚠️  {ticker}: Dilution risk — recent share offering detected"
            if flag not in flags:
                flags.append(flag)

        if data.get("halt_history", False):
            flag = f"⚠️  {ticker}: Trading halt in last 30 days"
            if flag not in flags:
                flags.append(flag)

        if data.get("promotion_risk", False):
            flag = f"⚠️  {ticker}: Pump-and-dump promotion signals detected"
            if flag not in flags:
                flags.append(flag)

        # R/R too low after refinement
        refined_rr = float(data.get("refined_rr", 0.0))
        if 0 < refined_rr < 1.5:
            flag = f"⚠️  {ticker}: Refined R/R only {refined_rr:.1f}:1 — below minimum"
            if flag not in flags:
                flags.append(flag)

        # Catalyst is unknown — no identifiable reason for the move
        if data.get("catalyst_type") == "unknown":
            flag = f"⚠️  {ticker}: No identifiable catalyst — move may be noise"
            if flag not in flags:
                flags.append(flag)

        return flags

    # ─────────────────────────────────────────────────────────────────────
    #  Watchlist entry builder
    # ─────────────────────────────────────────────────────────────────────

    def _build_watchlist_entry(
        self,
        candidate: Any,
        analysis: CatalystAnalysis,
        rank: int,
    ) -> WatchlistEntry:
        """Merge a ScoredCandidate with CatalystAnalysis into a WatchlistEntry."""

        base_score = (
            candidate.breakdown.total_score
            if hasattr(candidate, "breakdown")
            else 0
        )
        adj = analysis.score_adjustment
        final = max(0, min(100, base_score + adj))

        # Claude-refined levels; fall back to scorer levels
        entry_low = (
            analysis.refined_entry_low
            if analysis.refined_entry_low > 0
            else getattr(candidate, "entry_zone_low", candidate.price * 0.998)
        )
        entry_high = (
            analysis.refined_entry_high
            if analysis.refined_entry_high > 0
            else getattr(candidate, "entry_zone_high", candidate.price * 1.002)
        )
        stop = (
            analysis.refined_stop
            if analysis.refined_stop > 0
            else getattr(candidate, "suggested_stop", 0.0)
        )
        target = (
            analysis.refined_target
            if analysis.refined_target > 0
            else getattr(candidate, "suggested_target", 0.0)
        )

        # Risk / reward
        risk = entry_high - stop if entry_high > stop else 0.01
        reward = target - entry_high if target > entry_high else 0.0
        rr = round(reward / risk, 1) if risk > 0 else 0.0

        # Position sizing from cfg
        try:
            pos = cfg.position_size(entry_price=entry_high, stop_price=stop)
        except (ValueError, ZeroDivisionError):
            pos = {
                "shares": 0,
                "cost": 0.0,
                "actual_risk": 0.0,
                "risk_pct": 0.0,
            }

        # Merge red flags from both sources
        red_flags = list(analysis.red_flags)
        if hasattr(candidate, "red_flags") and candidate.red_flags:
            for f in candidate.red_flags:
                if f not in red_flags:
                    red_flags.append(f)

        sig = getattr(candidate, "signals", None)

        return WatchlistEntry(
            rank=rank,
            ticker=candidate.ticker,
            price=candidate.price,
            base_score=base_score,
            claude_adjustment=adj,
            final_score=final,
            grade=self._compute_grade(final),
            signal_direction=getattr(sig, "signal_direction", "neutral") if sig else "neutral",
            signal_strength=getattr(sig, "signal_strength", 0) if sig else 0,
            ema_alignment=getattr(sig, "ema_alignment", "neutral") if sig else "neutral",
            rsi=getattr(sig, "rsi", 50.0) if sig else 50.0,
            rvol=getattr(sig, "rvol", 0.0) if sig else 0.0,
            vwap_position=getattr(sig, "price_vs_vwap", "at") if sig else "at",
            catalyst_type=analysis.catalyst_type,
            catalyst_strength=analysis.catalyst_strength,
            catalyst_description=analysis.catalyst_description,
            catalyst_age_hours=analysis.catalyst_age_hours,
            entry_zone_low=round(entry_low, 2),
            entry_zone_high=round(entry_high, 2),
            stop_price=round(stop, 2),
            target_price=round(target, 2),
            risk_reward=rr,
            stop_rationale=analysis.stop_rationale,
            target_rationale=analysis.target_rationale,
            shares=pos.get("shares", 0),
            position_cost=pos.get("cost", 0.0),
            actual_risk=pos.get("actual_risk", 0.0),
            risk_pct=pos.get("risk_pct", 0.0),
            red_flags=red_flags,
            has_red_flags=len(red_flags) > 0,
            analyzed_at=get_et_now().isoformat(),
        )

    @staticmethod
    def _compute_grade(score: int) -> str:
        """Map a 0–100 score to a letter grade."""
        if score >= 80:
            return "A"
        if score >= 65:
            return "B"
        if score >= 50:
            return "C"
        return "D"

    # ─────────────────────────────────────────────────────────────────────
    #  Persistence
    # ─────────────────────────────────────────────────────────────────────

    def _save_to_store(self, entries: List[WatchlistEntry]) -> None:
        """Save watchlist entries to data/store.py."""
        try:
            store_data = [
                {
                    "ticker": e.ticker,
                    "rank": e.rank,
                    "score": e.final_score,
                    "price": e.price,
                    "rvol": e.rvol,
                    "gap_pct": 0.0,
                    "catalyst": e.catalyst_description,
                    "entry_zone_low": e.entry_zone_low,
                    "entry_zone_high": e.entry_zone_high,
                    "stop_price": e.stop_price,
                    "target_price": e.target_price,
                }
                for e in entries
            ]
            store.save_scan_results(store_data)
            logger.info("Watchlist saved to store")
        except Exception as exc:
            logger.warning(f"Failed to save scan results: {exc}")

    # ─────────────────────────────────────────────────────────────────────
    #  Display
    # ─────────────────────────────────────────────────────────────────────

    def display_watchlist(self, result: WatchlistResult) -> None:
        """Render the final watchlist the trader sees at 09:25 ET."""
        from rich.console import Console
        from rich.panel import Panel

        console = Console()

        mins = result.market_opens_in_minutes
        if mins > 0:
            open_str = f"Market opens in {mins} min"
        elif mins >= -390:
            open_str = "Market is OPEN"
        else:
            open_str = "Market is CLOSED"

        header = (
            f"📊 TODAY'S WATCHLIST — "
            f"{get_et_now().strftime('%B %d, %Y')}\n"
            f"   {display_time()} — {open_str}\n"
            f"   {result.market_context}\n"
            f"   Budget: ${cfg.budget:,.2f}  |  "
            f"Max risk/trade: ${cfg.max_loss_per_trade:,.2f}"
        )
        console.print(Panel(header, style="bold cyan", expand=True))

        if not result.entries:
            console.print(
                "\n[yellow]  No candidates passed analysis.[/yellow]\n"
            )
            return

        for entry in result.entries:
            self._display_single_entry(console, entry)

        # Best setup recommendation
        best = result.entries[0]
        console.print(
            f"\n  💡 [bold]Best setup: #{best.rank} {best.ticker}[/bold] — "
            f"{best.catalyst_description}\n"
        )
        console.print(
            f"  To trade: [bold green]confirm {best.ticker} "
            f"{best.entry_zone_high:.2f} {best.stop_price:.2f} "
            f"{best.target_price:.2f}[/bold green]\n"
        )
        console.print(
            f"  [dim]Analysis: {result.analysis_elapsed_seconds:.1f}s "
            f"| API cost: ~${result.total_api_cost_usd:.3f}[/dim]\n"
        )

    def _display_single_entry(
        self, console: Any, entry: WatchlistEntry
    ) -> None:
        """Display a single watchlist entry with full detail."""

        # Direction styling
        if entry.signal_direction == "long":
            dir_icon, style = "🟢 LONG", "green"
        elif entry.signal_direction == "short":
            dir_icon, style = "🔴 SHORT", "red"
        else:
            dir_icon, style = "🟡 NEUTRAL", "yellow"

        grade_colors = {
            "A": "bold green",
            "B": "green",
            "C": "yellow",
            "D": "red",
        }
        gc = grade_colors.get(entry.grade, "white")

        lines = [
            f"  #{entry.rank}  [bold]{entry.ticker}[/bold]  "
            f"${entry.price:.2f}  "
            f"Score: [{gc}]{entry.final_score}/100 ({entry.grade})[/{gc}]  "
            f"[{style}]{dir_icon}[/{style}]",
        ]

        # Catalyst
        cat_icon = (
            "✅" if entry.catalyst_strength in ("strong", "moderate") else "⚠️ "
        )
        lines.append(f"      {cat_icon} Catalyst: {entry.catalyst_description}")
        if entry.catalyst_age_hours < 900:
            lines.append(
                f"      News age: {entry.catalyst_age_hours:.1f} hours"
            )

        lines.append("      " + "─" * 45)

        # Trade setup
        lines.append(
            f"      Entry : ${entry.entry_zone_low:.2f} – "
            f"${entry.entry_zone_high:.2f}"
        )
        lines.append(
            f"      Stop  : ${entry.stop_price:.2f}  "
            f"({entry.stop_rationale})"
        )
        lines.append(
            f"      Target: ${entry.target_price:.2f}  "
            f"({entry.target_rationale})"
        )
        lines.append(
            f"      R/R   : {entry.risk_reward:.1f}:1   "
            f"Shares: {entry.shares}  "
            f"Cost: ${entry.position_cost:,.2f}"
        )
        lines.append(
            f"      Risk  : ${entry.actual_risk:.2f} "
            f"({entry.risk_pct:.1f}% of budget)"
        )

        lines.append("      " + "─" * 45)

        # Signals
        lines.append(
            f"      VWAP:{entry.vwap_position.upper()}  "
            f"EMA:{entry.ema_alignment.upper().replace('_', ' ')}  "
            f"RSI:{entry.rsi:.0f}  "
            f"RVOL:{entry.rvol:.1f}x"
        )

        # Score breakdown
        adj_str = (
            f"{entry.claude_adjustment:+d}"
            if entry.claude_adjustment != 0
            else "±0"
        )
        lines.append(
            f"      Score: base {entry.base_score} {adj_str} "
            f"→ {entry.final_score}"
        )

        # Red flags
        if entry.has_red_flags:
            lines.append("")
            for flag in entry.red_flags:
                lines.append(f"      [bold red]{flag}[/bold red]")

        lines.append("")

        for line in lines:
            console.print(line)

    def _format_output(self, result: WatchlistResult) -> str:
        """Format watchlist as plain text per CLAUDE.md template.

        Returns the watchlist as a string for logging and file output,
        matching the spec format:
            #1  TICKER  $X.XX  Score: 87/100
                Catalyst : [description]
                ...
        """
        lines = [
            f"═══════════════════════════════════════════════",
            f"  📊 WATCHLIST — {get_et_now().strftime('%Y-%m-%d')} — "
            f"${cfg.budget:,.2f} budget",
            f"═══════════════════════════════════════════════",
            f"  Market: {result.market_context}",
            "",
        ]

        for entry in result.entries:
            lines.append(
                f"  #{entry.rank}  {entry.ticker}  ${entry.price:.2f}  "
                f"Score: {entry.final_score}/100 ({entry.grade})"
            )
            lines.append(f"      Catalyst : {entry.catalyst_description}")
            lines.append(
                f"      Setup    : {entry.ema_alignment}, "
                f"RSI {entry.rsi:.0f}, RVOL {entry.rvol:.1f}x"
            )
            lines.append(
                f"      Entry    : ${entry.entry_zone_low:.2f} – "
                f"${entry.entry_zone_high:.2f}"
            )
            lines.append(
                f"      Stop     : ${entry.stop_price:.2f}  "
                f"({entry.stop_rationale})"
            )
            lines.append(
                f"      Target   : ${entry.target_price:.2f}  "
                f"({entry.risk_reward:.1f}:1 R/R)"
            )
            lines.append(
                f"      Position : {entry.shares} shares, "
                f"${entry.position_cost:,.2f} cost, "
                f"${entry.actual_risk:.2f} risk"
            )
            if entry.has_red_flags:
                for flag in entry.red_flags:
                    lines.append(f"      ⚠️  {flag}")
            lines.append("")

        lines.append(f"═══════════════════════════════════════════════")
        return "\n".join(lines)

    # ─────────────────────────────────────────────────────────────────────
    #  Cost estimator
    # ─────────────────────────────────────────────────────────────────────

    @staticmethod
    def estimate_cost(n_candidates: int) -> str:
        """Estimate Claude API cost for an analysis run."""
        low = n_candidates * 0.03
        high = n_candidates * 0.08
        return (
            f"Estimated API cost: ~${low:.2f}–${high:.2f} "
            f"for {n_candidates} candidate(s) "
            f"using {cfg.llm_analysis_model}"
        )


# ─────────────────────────────────────────────────────────────────────────────
#  Main block — test with real API calls
# ─────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    from rich.console import Console
    from types import SimpleNamespace

    console = Console()

    console.print(f"\n[bold]Testing scanner/claude_analysis.py[/bold]")
    console.print(f"Time: {display_time()}\n")
    console.print(ClaudeAnalyzer.estimate_cost(2))
    console.print("[yellow]Note: This makes REAL Claude API calls.[/yellow]\n")

    # ── Build lightweight mock ScoredCandidates ───────────────────────

    def _make_mock(ticker: str) -> SimpleNamespace:
        """Build a minimal mock matching ScoredCandidate interface."""
        try:
            from strategy.signals import get_quick_snapshot

            snap = get_quick_snapshot(ticker, 0.0)
            price = snap.price
        except Exception:
            snap = None
            price = 100.0  # fallback

        return SimpleNamespace(
            ticker=ticker,
            price=price,
            signals=snap,
            research=SimpleNamespace(
                float_shares_M=0.0,
                short_float_pct=0.0,
            ),
            breakdown=SimpleNamespace(total_score=70),
            entry_zone_low=price * 0.998,
            entry_zone_high=price * 1.002,
            suggested_stop=price * 0.97,
            suggested_target=price * 1.05,
            red_flags=[],
        )

    test_tickers = ["TSLA", "NVDA"]
    mocks = [_make_mock(t) for t in test_tickers]

    mock_run = SimpleNamespace(
        top_5=mocks,
        all_results=mocks,
    )

    console.print(f"[bold]Analysing {len(test_tickers)} candidates...[/bold]\n")

    analyzer = ClaudeAnalyzer()
    result = analyzer.analyze(mock_run)
    analyzer.display_watchlist(result)

    # Also show plain text output
    console.print("\n[dim]Plain text format:[/dim]")
    console.print(analyzer._format_output(result))

    console.print(
        f"\n[green]claude_analysis.py test complete "
        f"({result.analysis_elapsed_seconds:.1f}s, "
        f"~${result.total_api_cost_usd:.3f})[/green]\n"
    )