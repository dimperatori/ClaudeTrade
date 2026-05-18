"""
scanner/scoring.py — Phase 2 Scoring Engine
"""

import time
import logging
from dataclasses import dataclass
from typing import Optional

from rich.console import Console
from rich.table import Table
from rich.panel import Panel
from rich.progress import Progress, SpinnerColumn, TextColumn, BarColumn, TaskProgressColumn

from config import cfg
from strategy.signals import SignalSnapshot, get_quick_snapshot
from scanner.filters import FilterResult, FilterSummary
from data.web_scraper import TickerResearch, research_ticker
from utils.market_hours import get_et_now, display_time

logger = logging.getLogger(__name__)

# ── Core Dataclasses ──────────────────────────────────────────────────────────

@dataclass
class ScoreBreakdown:
    volume_score: int
    volume_reason: str
    setup_score: int
    setup_reason: str
    catalyst_score: int
    catalyst_reason: str
    rr_score: int
    rr_reason: str
    momentum_score: int
    momentum_reason: str
    total_score: int
    grade: str

@dataclass
class ScoredCandidate:
    ticker: str
    scored_at: str
    rank: int
    price: float
    gap_pct: float
    rvol: float
    float_shares_M: float
    avg_volume: int
    signals: SignalSnapshot
    research: TickerResearch
    breakdown: ScoreBreakdown
    entry_zone_low: float
    entry_zone_high: float
    suggested_stop: float
    suggested_target: float
    risk_reward: float
    position: dict
    has_catalyst: bool
    catalyst_description: str
    red_flags: list[str]

@dataclass
class ScoringRun:
    run_at: str
    candidates_in: int
    candidates_scored: int
    top_5: list[ScoredCandidate]
    all_results: list[ScoredCandidate]
    elapsed_seconds: float

# ── Scoring Dimensions ────────────────────────────────────────────────────────

def score_volume(rvol: float, premarket_volume: int, avg_volume: int) -> tuple[int, str]:
    rvol_score = 0
    reason = ""
    
    if rvol >= 5.0:
        rvol_score = 25
        reason = "Exceptional RVOL 5x+"
    elif rvol >= 3.0:
        rvol_score = 20
        reason = "Strong RVOL 3x+"
    elif rvol >= 2.0:
        rvol_score = 15
        reason = "Good RVOL 2x+"
    elif rvol >= 1.5:
        rvol_score = 8
        reason = "Elevated RVOL 1.5x+"
    else:
        rvol_score = 0
        reason = "RVOL < 1.5x"
        
    bonus = 0
    if avg_volume > 0:
        if premarket_volume > avg_volume * 0.5:
            bonus = 5
            reason += ", Heavy pre-market volume"
        elif premarket_volume > avg_volume * 0.3:
            bonus = 3
            reason += ", Active pre-market volume"
            
    return min(rvol_score + bonus, 25), reason


def score_setup(
    price: float, prev_close: float, gap_pct: float, 
    vwap: float, day_high_52w: Optional[float], signals: SignalSnapshot
) -> tuple[int, str]:
    score = 0
    reasons = []
    
    if 0.05 <= gap_pct <= 0.20:
        score += 8
        reasons.append("Clean gap up — tradeable")
    elif 0.20 < gap_pct <= 0.40:
        score += 4
        reasons.append("Large gap — overextended risk")
    elif -0.20 <= gap_pct <= -0.05:
        score += 6
        reasons.append("Clean gap down — short setup")
    else:
        score += 3
        reasons.append("No significant gap")
        
    if vwap > 0:
        dist = (price - vwap) / vwap
        if dist > 0.001:
            score += 7
            reasons.append("Above VWAP — bullish bias")
        elif abs(dist) <= 0.001:
            score += 4
            reasons.append("At VWAP — key level")
            
    if day_high_52w is not None and day_high_52w > 0:
        if abs(price - day_high_52w) / day_high_52w <= 0.02:
            score += 5
            reasons.append("Near 52-week high — breakout potential")
            
    if signals.premarket_high > 0 and abs(price - signals.premarket_high) / price <= 0.01:
        score += 3
        reasons.append("Testing pre-market high")
    if signals.premarket_low > 0 and abs(price - signals.premarket_low) / price <= 0.01:
        score += 2
        reasons.append("Pre-market low holding as support")
        
    return min(score, 20), " | ".join(reasons)


def score_catalyst(research: TickerResearch) -> tuple[int, str]:
    headlines = " ".join(research.news_headlines).lower()
    
    type_score = 0
    reason = "Unknown catalyst"
    
    if any(k in headlines for k in ['fda', 'approval', 'clinical', 'trial', 'drug']):
        type_score = 20
        reason = "FDA approval — binary event"
    elif any(k in headlines for k in ['earnings', 'eps', 'revenue', 'beat', 'miss']):
        type_score = 20
        reason = "Earnings beat — strong catalyst"
    elif any(k in headlines for k in ['merger', 'acquisition', 'buyout', 'takeover']):
        type_score = 18
        reason = "M&A activity"
    elif any(k in headlines for k in ['contract', 'partnership', 'deal', 'agreement']):
        type_score = 15
        reason = "Major contract/partnership"
    elif any(k in headlines for k in ['upgrade', 'downgrade', 'price target', 'analyst']):
        type_score = 12
        reason = "Analyst upgrade/price target"
    elif any(k in headlines for k in ['sector', 'industry', 'market', 'rally']):
        type_score = 8
        reason = "Sector/market momentum"
    else:
        if len(research.news_headlines) > 0:
            type_score = 3
            reason = "Technical setup only — no news"
        else:
            type_score = 0
            reason = "No identifiable catalyst"
            
    age = research.news_age_hours
    mult = 1.0
    if age < 1: mult = 1.0
    elif age < 3: mult = 0.9
    elif age < 6: mult = 0.8
    elif age < 24: mult = 0.6
    else: mult = 0.3
    
    if len(research.news_headlines) == 0:
        mult = 0.3
        
    final_score = min(int(type_score * mult), 20)
    return final_score, reason


def score_risk_reward(entry_price: float, stop_price: float, target_price: float) -> tuple[int, str]:
    if entry_price == stop_price:
        return 0, "Invalid stops (entry == stop)"
        
    risk = abs(entry_price - stop_price)
    reward = abs(target_price - entry_price)
    
    rr = reward / risk if risk > 0 else 0
    
    if rr >= 3.0:
        return 20, f"3:1 R/R — excellent setup (rr={rr:.1f})"
    elif rr >= 2.5:
        return 16, f"2.5:1 R/R — strong setup (rr={rr:.1f})"
    elif rr >= 2.0:
        return 12, f"2:1 R/R — acceptable (rr={rr:.1f})"
    elif rr >= 1.5:
        return 6, f"1.5:1 R/R — minimum threshold (rr={rr:.1f})"
    else:
        return 0, f"R/R below minimum — skip (rr={rr:.1f})"


def score_momentum(signals: SignalSnapshot) -> tuple[int, str]:
    score = 0
    reasons = []
    
    if signals.ema_alignment == 'full_bull':
        score += 10
        reasons.append("Full EMA bull stack")
    elif signals.ema_alignment == 'partial_bull':
        score += 6
        reasons.append("Partial EMA alignment")
    elif signals.ema_alignment == 'neutral':
        score += 2
        reasons.append("EMAs neutral/choppy")
        
    rsi = signals.rsi
    if 45 <= rsi <= 65:
        score += 5
        reasons.append("RSI healthy momentum")
    elif 30 <= rsi < 45:
        score += 3
        reasons.append("RSI recovering")
    elif 65 < rsi <= 75:
        score += 1
        reasons.append("RSI extended")
    elif rsi > 75:
        score -= 3
        reasons.append("RSI extreme overbought")
    elif rsi < 30 and rsi > 0:
        score += 2
        reasons.append("RSI reversal setup")
        
    return max(0, min(score, 15)), " | ".join(reasons)


def detect_red_flags(ticker: str, price: float, gap_pct: float, float_shares_M: float, signals: SignalSnapshot, research: TickerResearch) -> list[str]:
    flags = []
    if gap_pct > 0.30:
        flags.append("⚠️ Gap >30% — extreme overextension risk")
    if float_shares_M > 0 and float_shares_M < 1.0:
        flags.append("⚠️ Micro float — extreme volatility")
    if signals.rsi > 80:
        flags.append("⚠️ RSI extreme — avoid chasing")
    if signals.atr_pct > 0.05:
        flags.append("⚠️ High ATR — wide stops needed")
    if research.news_age_hours >= 24 or len(research.news_headlines) == 0:
        flags.append("⚠️ No catalyst identified — technical only")
    if research.market_cap_M > 0 and research.market_cap_M < 50:
        flags.append("⚠️ Micro-cap — thin liquidity risk")
    return flags


def calculate_trade_setup(price: float, signals: SignalSnapshot) -> dict:
    low = price * 0.998
    high = price * 1.002
    
    stop = signals.stop_normal
    if stop < cfg.filter_price_min:
        stop = cfg.filter_price_min
        
    risk = max(high - stop, 0.01)
    target = high + (risk * 2.5)
    
    try:
        from trading.money_manager import calculate_position
        pos = calculate_position(high, stop)
        pos_dict = pos.__dict__
    except:
        pos_dict = {'shares': 0, 'position_cost': 0.0, 'actual_risk': 0.0, 'risk_pct': 0.0}
        
    return {
        'entry_zone_low': low,
        'entry_zone_high': high,
        'suggested_stop': stop,
        'suggested_target': target,
        'position': pos_dict
    }


def score_candidate(ticker: str, filter_result: FilterResult) -> Optional[ScoredCandidate]:
    try:
        signals = get_quick_snapshot(ticker, filter_result.price)
        research = research_ticker(ticker)
        
        v_score, v_reason = score_volume(filter_result.rvol, filter_result.premarket_volume, filter_result.avg_volume)
        s_score, s_reason = score_setup(filter_result.price, signals.prev_close, filter_result.gap_pct, signals.vwap, None, signals)
        c_score, c_reason = score_catalyst(research)
        
        setup = calculate_trade_setup(filter_result.price, signals)
        rr_score, rr_reason = score_risk_reward(setup['entry_zone_high'], setup['suggested_stop'], setup['suggested_target'])
        
        m_score, m_reason = score_momentum(signals)
        
        total = v_score + s_score + c_score + rr_score + m_score
        
        if total >= 80: grade = 'A'
        elif total >= 65: grade = 'B'
        elif total >= 50: grade = 'C'
        else: grade = 'D'
        
        breakdown = ScoreBreakdown(
            volume_score=v_score, volume_reason=v_reason,
            setup_score=s_score, setup_reason=s_reason,
            catalyst_score=c_score, catalyst_reason=c_reason,
            rr_score=rr_score, rr_reason=rr_reason,
            momentum_score=m_score, momentum_reason=m_reason,
            total_score=total, grade=grade
        )
        
        flags = detect_red_flags(ticker, filter_result.price, filter_result.gap_pct, filter_result.float_shares_M, signals, research)
        has_cat = research.news_age_hours < 3 and len(research.news_headlines) > 0
        cat_desc = c_reason
        
        return ScoredCandidate(
            ticker=ticker, scored_at=get_et_now().isoformat(), rank=0,
            price=filter_result.price, gap_pct=filter_result.gap_pct, rvol=filter_result.rvol,
            float_shares_M=filter_result.float_shares_M, avg_volume=filter_result.avg_volume,
            signals=signals, research=research, breakdown=breakdown,
            entry_zone_low=setup['entry_zone_low'], entry_zone_high=setup['entry_zone_high'],
            suggested_stop=setup['suggested_stop'], suggested_target=setup['suggested_target'],
            risk_reward=2.5, position=setup['position'],
            has_catalyst=has_cat, catalyst_description=cat_desc, red_flags=flags
        )
    except Exception as e:
        logger.error(f"Error scoring candidate {ticker}: {e}")
        return None


def score_all(filter_summary: FilterSummary) -> ScoringRun:
    start_time = time.time()
    candidates = []
    
    console = Console()
    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        console=console
    ) as progress:
        task = progress.add_task("Scoring candidates...", total=len(filter_summary.passed_tickers))
        
        for ticker in filter_summary.passed_tickers:
            res = next((r for r in filter_summary.results if r.ticker == ticker), None)
            if res:
                sc = score_candidate(ticker, res)
                if sc:
                    candidates.append(sc)
                    bd = sc.breakdown
                    msg = f"  📊 {ticker}: Volume {bd.volume_score}/25 | Setup {bd.setup_score}/20 | Catalyst {bd.catalyst_score}/20 | RR {bd.rr_score}/20 | Momentum {bd.momentum_score}/15 Total: {bd.total_score}/100 ({bd.grade})"
                    progress.console.print(msg)
                    logger.info(msg)
            progress.advance(task)
            time.sleep(0.1)

    candidates.sort(key=lambda x: x.breakdown.total_score, reverse=True)
    
    for i, c in enumerate(candidates):
        c.rank = i + 1
        
    top_5 = candidates[:5]
    elapsed = time.time() - start_time
    
    return ScoringRun(
        run_at=get_et_now().isoformat(),
        candidates_in=len(filter_summary.passed_tickers),
        candidates_scored=len(candidates),
        top_5=top_5,
        all_results=candidates,
        elapsed_seconds=elapsed
    )

# ── Display Functions ─────────────────────────────────────────────────────────

def display_scoring_run(run: ScoringRun) -> None:
    console = Console()
    time_str = run.run_at.split('T')[1][:5]
    spain_time = display_time().split('|')[1].strip() if '|' in display_time() else ""
    
    table = Table(title=f"📊 SCORING RESULTS — {time_str} ET | {spain_time}")
    table.add_column("RANK", justify="right", style="cyan")
    table.add_column("TICKER", style="bold")
    table.add_column("SCORE", justify="right")
    table.add_column("GRADE", justify="center")
    table.add_column("CATALYST")
    
    for c in run.top_5:
        grade_color = "green" if c.breakdown.grade in ['A', 'B'] else "yellow"
        table.add_row(
            f"#{c.rank}",
            c.ticker,
            f"{c.breakdown.total_score}/100",
            f"[{grade_color}]{c.breakdown.grade}[/{grade_color}]",
            c.catalyst_description
        )
        
    console.print(table)
    console.print("  [bold]Advancing top 5 to Claude analysis phase[/bold]")


def display_candidate_detail(candidate: ScoredCandidate) -> None:
    console = Console()
    bd = candidate.breakdown
    time_str = candidate.scored_at.split('T')[1][:5]
    spain_time = display_time().split('|')[1].strip() if '|' in display_time() else ""
    
    lines = [
        f"  [bold]SCORING[/bold]         │  [bold]TRADE SETUP[/bold]",
        f"  Volume:  {bd.volume_score:2}/25  │  Entry:  ${candidate.entry_zone_low:.2f} – ${candidate.entry_zone_high:.2f}",
        f"  Setup:   {bd.setup_score:2}/20  │  Stop:   ${candidate.suggested_stop:.2f}  (ATR)",
        f"  Catalyst:{bd.catalyst_score:2}/20  │  Target: ${candidate.suggested_target:.2f}  (2.5:1)",
        f"  R/R:     {bd.rr_score:2}/20  │  Shares: {candidate.position.get('shares', 0)}",
        f"  Momentum:{bd.momentum_score:2}/15  │  Cost:   ${candidate.position.get('position_cost', 0.0):.2f}",
        f"  ─────────────── │  Risk:   ${candidate.position.get('actual_risk', 0.0):.2f}  ({candidate.position.get('risk_pct', 0.0):.1f}%)",
        f"  Total:   {bd.total_score}/100 │",
        f"├──────────────────┴──────────────────────────────────┤",
        f"  [bold]SIGNALS[/bold]",
        f"  VWAP: ${candidate.signals.vwap:.2f} {'↑ ABOVE' if candidate.signals.price_vs_vwap=='above' else '↓ BELOW'}  EMA: {candidate.signals.ema_alignment.replace('_', ' ').upper()}",
        f"  RSI: {candidate.signals.rsi:.1f} {candidate.signals.rsi_zone.upper()}  RVOL: {candidate.rvol:.1f}x {candidate.signals.rvol_signal.upper()}",
        f"├─────────────────────────────────────────────────────┤",
        f"  [bold]CATALYST:[/bold] {candidate.catalyst_description}",
        f"  News age: {candidate.research.news_age_hours:.1f} hours"
    ]
    
    if candidate.red_flags:
        lines.append("├─────────────────────────────────────────────────────┤")
        lines.append("  [red]⚠️  Red flags:[/red]")
        for f in candidate.red_flags:
            lines.append(f"  [red]• {f}[/red]")
            
    grade_color = "green" if bd.grade in ['A', 'B'] else "yellow"
    
    panel = Panel("\n".join(lines),
                  title=f"#{candidate.rank} {candidate.ticker}  ${candidate.price:.2f}  Score: {bd.total_score}/100 ([{grade_color}]{bd.grade}[/{grade_color}]) — {time_str} ET | {spain_time}",
                  border_style="cyan")
    console.print(panel)


if __name__ == "__main__":
    mock_passed = ['TSLA', 'NVDA', 'AMD']
    mock_summary = FilterSummary(
        run_at=get_et_now().isoformat(),
        total_candidates=10, passed=3, failed=7, results=[
            FilterResult('TSLA', True, 182.50, 5000000, 100000, 0.05, 0.0, 2.5, 0.06, 100.0, False, '', None, get_et_now().isoformat()),
            FilterResult('NVDA', True, 95.20, 8000000, 200000, 0.02, 0.0, 3.2, 0.12, 100.0, False, '', None, get_et_now().isoformat()),
            FilterResult('AMD', True, 110.50, 4000000, 50000, 0.03, 0.0, 1.8, 0.02, 100.0, False, '', None, get_et_now().isoformat())
        ],
        passed_tickers=mock_passed,
        elapsed_seconds=8.3
    )
    
    print(f"Testing scanner/scoring.py — {display_time()}")
    run = score_all(mock_summary)
    display_scoring_run(run)
    
    if run.top_5:
        print("\nTop candidate detail:")
        display_candidate_detail(run.top_5[0])
