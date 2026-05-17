"""
scanner — Pre-market stock scanning and ranking.

This package identifies the best day trading candidates each morning
by applying hard filters, scoring candidates, and running Claude AI
analysis for news and catalysts.

Modules:
    filters          — Phase 1: Hard universe filters (price, volume, spread)
    scoring          — Phase 2: Scoring engine (0-100 points)
    claude_analysis  — Phase 3: Claude news + catalyst analysis
"""
