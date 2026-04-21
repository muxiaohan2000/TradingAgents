"""
tests/test_screener_unit.py — Unit tests for PositionScreener

Covers TC-040 through TC-044 in TEST_PLAN.md.
All tests are offline (no yfinance / HTTP calls).
"""

from __future__ import annotations

import datetime
import os
import sys
import unittest
from dataclasses import dataclass
from unittest.mock import patch

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from aegis.screener import PositionScreener, ScreenerResult


def _make_screener(**overrides) -> PositionScreener:
    """
    Build a PositionScreener with all config sourced from config.yaml but
    allow per-test overrides via attribute assignment.
    """
    s = PositionScreener()
    for k, v in overrides.items():
        setattr(s, k, v)
    return s


def _make_result(ticker: str, rel_vol: float, div_yield: float = 0.0,
                 avg_vol_20: float = 200_000.0, pct_above_sma: float = 0.05) -> ScreenerResult:
    return ScreenerResult(
        ticker=ticker,
        name=ticker,
        price=100.0,
        market_cap=1_000_000_000,
        relative_volume=rel_vol,
        drop_from_high_pct=0.20,
        sma_value=95.0,
        sma_slope=0.5,
        dividend_yield=div_yield,
        pct_above_sma=pct_above_sma,
        avg_vol_20=avg_vol_20,
    )


# ─────────────────────────────────────────────────────────────────────────────
# TC-040 — Holiday gate
# ─────────────────────────────────────────────────────────────────────────────

class TestScreenerHolidayGate(unittest.TestCase):

    def test_any_market_open_today_returns_false_on_christmas(self):
        """TC-040a: _any_market_open_today() returns False on Christmas 2025."""
        screener = _make_screener()
        with patch("aegis.screener.dt") as mock_dt_module:
            mock_dt_module.date.today.return_value = datetime.date(2025, 12, 25)
            result = screener._any_market_open_today()
        self.assertFalse(result)

    def test_any_market_open_today_returns_true_on_normal_weekday(self):
        """TC-040b: _any_market_open_today() returns True on a normal Tuesday."""
        screener = _make_screener()
        with patch("aegis.screener.dt") as mock_dt_module:
            mock_dt_module.date.today.return_value = datetime.date(2026, 4, 7)
            result = screener._any_market_open_today()
        self.assertTrue(result)

    def test_run_returns_empty_list_on_holiday(self):
        """TC-040c: run() returns [] when _any_market_open_today() is False."""
        screener = _make_screener()
        with patch.object(screener, "_any_market_open_today", return_value=False):
            results = screener.run()
        self.assertEqual(results, [])


# ─────────────────────────────────────────────────────────────────────────────
# TC-041 — Empty universe
# ─────────────────────────────────────────────────────────────────────────────

class TestScreenerEmptyUniverse(unittest.TestCase):

    def test_run_returns_empty_list_on_empty_universe(self):
        """TC-041: run() returns [] when _load_universe returns no tickers."""
        screener = _make_screener()
        with patch.object(screener, "_any_market_open_today", return_value=True), \
             patch("aegis.screener._load_universe", return_value=[]):
            results = screener.run()
        self.assertEqual(results, [])


# ─────────────────────────────────────────────────────────────────────────────
# TC-042 — max_results
# ─────────────────────────────────────────────────────────────────────────────

class TestScreenerMaxResults(unittest.TestCase):

    def test_max_results_caps_output(self):
        """TC-042: Only max_results=3 returned even when 10 candidates qualify."""
        screener = _make_screener(max_results=3)
        # 10 mock candidates
        candidates = [_make_result(f"T{i}", rel_vol=float(i + 1)) for i in range(10)]

        ranked = screener._rank_candidates(candidates)
        self.assertEqual(len(ranked), 3)

    def test_max_results_matches_config(self):
        """max_results reads from config.yaml."""
        import yaml
        import pathlib
        cfg_path = pathlib.Path(__file__).parents[1] / "config.yaml"
        expected = yaml.safe_load(cfg_path.read_text())["screener"]["max_results"]
        screener = _make_screener()
        self.assertEqual(screener.max_results, expected)


# ─────────────────────────────────────────────────────────────────────────────
# TC-043 — Ranking
# ─────────────────────────────────────────────────────────────────────────────

class TestScreenerRanking(unittest.TestCase):

    def test_ranked_by_relative_volume_descending(self):
        """TC-043: Results sorted by score descending; higher rel_vol → higher score
        when all other signals are equal."""
        screener = _make_screener(max_results=10)
        candidates = [
            _make_result("LOW", rel_vol=1.5),
            _make_result("HIGH", rel_vol=4.2),
            _make_result("MID", rel_vol=2.8),
        ]
        ranked = screener._rank_candidates(candidates)
        tickers = [r.ticker for r in ranked]
        self.assertEqual(tickers, ["HIGH", "MID", "LOW"])
        # rank_score must be populated and descending
        self.assertGreater(ranked[0].rank_score, ranked[1].rank_score)
        self.assertGreater(ranked[1].rank_score, ranked[2].rank_score)

    def test_dividend_yield_boosts_rank(self):
        """
        With three candidates sharing the same non-signal attributes,
        dividend yield should differentiate otherwise-equal candidates.

        With multi-gate scoring (5 signals, equal weight, min-max normalised):
        - A third candidate (ANCHOR) establishes non-trivial normalisation ranges.
        - DIV:    rel_vol=2.3, div_yield=0.05 → high on both signals
        - NODIV:  rel_vol=2.3, div_yield=0.0  → high rel_vol, zero div
        - ANCHOR: rel_vol=1.5, div_yield=0.0  → low on both
        → DIV should rank above NODIV because div_yield breaks the tie.
        """
        screener = _make_screener(max_results=10)
        a = _make_result("DIV", rel_vol=2.3, div_yield=0.05)
        b = _make_result("NODIV", rel_vol=2.3, div_yield=0.0)
        c = _make_result("ANCHOR", rel_vol=1.5, div_yield=0.0)
        ranked = screener._rank_candidates([b, a, c])
        self.assertEqual(ranked[0].ticker, "DIV")
        self.assertEqual(ranked[1].ticker, "NODIV")
        self.assertGreater(ranked[0].rank_score, ranked[1].rank_score)


# ─────────────────────────────────────────────────────────────────────────────
# TC-044 — Drop filter math
# ─────────────────────────────────────────────────────────────────────────────

class TestScreenerDropFilter(unittest.TestCase):

    def _build_weekly_df(self, price_map: dict[str, float]) -> pd.DataFrame:
        """
        Build a synthetic daily DataFrame with MultiIndex columns.
        All bars at 100.0 except the last which is at the specified price.
        Simulates daily_1y[ticker]["Close"] for _apply_drop_filter.
        """
        tickers = list(price_map.keys())
        n_bars = 252  # ~1 year of daily data
        idx = pd.RangeIndex(n_bars)
        midx = pd.MultiIndex.from_product(
            [tickers, ["Close", "Open", "High", "Low", "Volume"]]
        )
        df = pd.DataFrame(0.0, index=idx, columns=midx)

        for tkr, last_price in price_map.items():
            df[(tkr, "Close")] = 100.0         # all at 52w high
            df.loc[n_bars - 1, (tkr, "Close")] = last_price  # last bar

        return df

    def test_drop_filter_includes_exact_boundaries(self):
        """
        TC-044: Only tickers inside [drop_min, drop_max] survive.
        - A: 10% drop → excluded (below min 15%)
        - B: 15% drop → included (at lower bound)
        - C: 40% drop → included (at upper bound)
        - D: 45% drop → excluded (above max 40%)
        """
        screener = _make_screener()  # drop_min=0.15, drop_max=0.40

        price_map = {
            "A": 90.0,  # 10% drop — too small
            "B": 85.0,  # 15% drop — exactly at min boundary
            "C": 60.0,  # 40% drop — exactly at max boundary
            "D": 55.0,  # 45% drop — too large
        }
        weekly = self._build_weekly_df(price_map)
        survivors = screener._apply_drop_filter(list(price_map.keys()), weekly)

        self.assertIn("B", survivors)
        self.assertIn("C", survivors)
        self.assertNotIn("A", survivors)
        self.assertNotIn("D", survivors)

    def test_drop_filter_excludes_ticker_with_insufficient_data(self):
        """Tickers with < 20 daily bars are silently dropped."""
        screener = _make_screener()
        # Build the correct MultiIndex DataFrame with only 10 bars (< 20)
        df2 = pd.DataFrame(
            [[100.0]] * 10,
            columns=pd.MultiIndex.from_tuples([("SHORT", "Close")])
        )
        survivors = screener._apply_drop_filter(["SHORT"], df2)
        self.assertEqual(survivors, [])


if __name__ == "__main__":
    unittest.main()
