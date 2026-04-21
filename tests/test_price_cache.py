"""
Tests for aegis/price_cache.py — Shared yfinance OHLCV cache.

Verifies:
  1. Cache hit (fresh data today) skips yfinance download entirely
  2. Cache miss for a new ticker triggers download and persists to parquet
  3. Delta update (stale ≤ 5 days) fetches only missing days
  4. VaR gate reads from cache instead of direct yfinance
  5. Brain PriceContext reads from cache (1y + 5y)
  6. 5y cache hit/miss logic
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from aegis import price_cache


def _make_ohlcv_df(tickers: list[str], days: int = 252) -> pd.DataFrame:
    """Build a fake MultiIndex OHLCV DataFrame like yfinance produces."""
    dates = pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=days)
    np.random.seed(42)
    frames = {}
    for t in tickers:
        base = 100 + np.cumsum(np.random.randn(days) * 0.5)
        frames[t] = pd.DataFrame(
            {
                "Open": base - 0.5,
                "High": base + 1.0,
                "Low": base - 1.0,
                "Close": base,
                "Volume": np.random.randint(100_000, 1_000_000, days),
            },
            index=dates,
        )
    return pd.concat(frames, axis=1)


class TestReadDailyCache(unittest.TestCase):
    """Tests for read_daily_cache()."""

    @patch.object(price_cache, "DAILY_CACHE_PATH", Path("/tmp/_test_daily.parquet"))
    def setUp(self):
        # Clean up any leftover test cache
        for p in [Path("/tmp/_test_daily.parquet"), Path("/tmp/_test_5y.parquet")]:
            if p.exists():
                p.unlink()

    @patch.object(price_cache, "DAILY_CACHE_PATH", Path("/tmp/_test_daily.parquet"))
    @patch.object(price_cache, "_download_chunked")
    def test_cache_hit_skips_download(self, mock_dl):
        """When cache has today's data, no yfinance call should be made."""
        cache_path = Path("/tmp/_test_daily.parquet")
        # Write a cache file with today as the last date
        df = _make_ohlcv_df(["AAPL", "MSFT"], days=252)
        df.to_parquet(cache_path)

        result = price_cache.read_daily_cache(["AAPL"])

        mock_dl.assert_not_called()
        self.assertFalse(result.empty)
        self.assertIn("AAPL", result.columns.get_level_values(0))

        cache_path.unlink(missing_ok=True)

    @patch.object(price_cache, "DAILY_CACHE_PATH", Path("/tmp/_test_daily.parquet"))
    @patch.object(price_cache, "_download_chunked")
    def test_cache_miss_downloads_and_saves(self, mock_dl):
        """New ticker not in cache → download called, result saved to parquet."""
        cache_path = Path("/tmp/_test_daily.parquet")
        # Write cache without GOOG
        existing = _make_ohlcv_df(["AAPL"], days=252)
        existing.to_parquet(cache_path)

        new_data = _make_ohlcv_df(["GOOG"], days=252)
        mock_dl.return_value = new_data

        result = price_cache.read_daily_cache(["GOOG"])

        mock_dl.assert_called_once()
        self.assertFalse(result.empty)
        self.assertIn("GOOG", result.columns.get_level_values(0))

        # Verify cache was updated on disk
        saved = pd.read_parquet(cache_path)
        saved_tickers = set(saved.columns.get_level_values(0).unique())
        # Both AAPL (preserved) and GOOG (new) should be in saved cache
        self.assertIn("AAPL", saved_tickers)
        self.assertIn("GOOG", saved_tickers)

        cache_path.unlink(missing_ok=True)

    @patch.object(price_cache, "DAILY_CACHE_PATH", Path("/tmp/_test_daily.parquet"))
    @patch.object(price_cache, "_download_chunked")
    def test_stale_cache_delta_updates(self, mock_dl):
        """Cache stale by 2 days → delta download with period='5d'."""
        cache_path = Path("/tmp/_test_daily.parquet")
        # Cache with last date = 2 business days ago
        dates = pd.bdate_range(
            end=pd.Timestamp.today().normalize() - pd.Timedelta(days=2),
            periods=250,
        )
        n = len(dates)
        np.random.seed(42)
        base = 100 + np.cumsum(np.random.randn(n) * 0.5)
        df = pd.DataFrame(
            {
                ("AAPL", "Open"): base - 0.5,
                ("AAPL", "High"): base + 1.0,
                ("AAPL", "Low"): base - 1.0,
                ("AAPL", "Close"): base,
                ("AAPL", "Volume"): np.random.randint(100_000, 1_000_000, n),
            },
            index=dates,
        )
        df.columns = pd.MultiIndex.from_tuples(df.columns)
        df.to_parquet(cache_path)

        # Mock returns the delta data
        delta_dates = pd.bdate_range(
            end=pd.Timestamp.today().normalize(), periods=5
        )
        delta_base = base[-1] + np.cumsum(np.random.randn(5) * 0.5)
        delta_df = pd.DataFrame(
            {
                ("AAPL", "Open"): delta_base - 0.5,
                ("AAPL", "High"): delta_base + 1.0,
                ("AAPL", "Low"): delta_base - 1.0,
                ("AAPL", "Close"): delta_base,
                ("AAPL", "Volume"): np.random.randint(100_000, 1_000_000, 5),
            },
            index=delta_dates,
        )
        delta_df.columns = pd.MultiIndex.from_tuples(delta_df.columns)
        mock_dl.return_value = delta_df

        result = price_cache.read_daily_cache(["AAPL"])

        # Should have called download with period="5d"
        mock_dl.assert_called_once()
        call_args = mock_dl.call_args
        self.assertEqual(call_args[1].get("period") or call_args[0][1], "5d")

        self.assertFalse(result.empty)
        cache_path.unlink(missing_ok=True)

    def test_empty_tickers_returns_empty(self):
        result = price_cache.read_daily_cache([])
        self.assertTrue(result.empty)


class TestRead5yCache(unittest.TestCase):
    """Tests for read_5y_cache()."""

    @patch.object(price_cache, "FIVEYEAR_CACHE_PATH", Path("/tmp/_test_5y.parquet"))
    @patch.object(price_cache, "_yf_download")
    def test_5y_cache_hit_skips_download(self, mock_dl):
        """When 5y cache has today's data, no download is made."""
        cache_path = Path("/tmp/_test_5y.parquet")
        df = _make_ohlcv_df(["AAPL"], days=1260)  # ~5 years
        df.to_parquet(cache_path)

        result = price_cache.read_5y_cache("AAPL")

        mock_dl.assert_not_called()
        self.assertIsNotNone(result)
        self.assertGreater(len(result), 100)

        cache_path.unlink(missing_ok=True)

    @patch.object(price_cache, "FIVEYEAR_CACHE_PATH", Path("/tmp/_test_5y.parquet"))
    @patch.object(price_cache, "_yf_download")
    def test_5y_cache_miss_downloads(self, mock_dl):
        """Ticker not in 5y cache → download triggered."""
        cache_path = Path("/tmp/_test_5y.parquet")
        cache_path.unlink(missing_ok=True)

        mock_dl.return_value = _make_ohlcv_df(["GOOG"], days=1260)

        result = price_cache.read_5y_cache("GOOG")

        mock_dl.assert_called_once()
        self.assertIsNotNone(result)

        # Cache file should now exist
        self.assertTrue(cache_path.exists())
        cache_path.unlink(missing_ok=True)


class TestVarGateUsesCache(unittest.TestCase):
    """Verify var_gate._download_returns() goes through the cache."""

    @patch("aegis.price_cache.read_daily_cache")
    def test_var_gate_reads_cache(self, mock_cache):
        """VaR gate should call read_daily_cache, not yf.download directly."""
        from aegis.var_gate import _download_returns

        df = _make_ohlcv_df(["AAPL"], days=252)
        mock_cache.return_value = df

        returns = _download_returns(["AAPL"], lookback_days=252)

        mock_cache.assert_called_once_with(["AAPL"], min_days=252)
        self.assertIn("AAPL", returns)
        self.assertGreater(len(returns["AAPL"]), 0)


class TestBrainUsesCache(unittest.TestCase):
    """Verify brain._compute_price_context() goes through the cache."""

    @patch("aegis.price_cache.read_5y_cache")
    @patch("aegis.price_cache.read_daily_cache")
    def test_brain_reads_cache(self, mock_daily, mock_5y):
        """PriceContext should use caches, not call yf.download."""
        from aegis.brain import _compute_price_context

        daily_df = _make_ohlcv_df(["AAPL"], days=252)
        mock_daily.return_value = daily_df

        # 5y cache returns a Close Series
        dates_5y = pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=1260)
        np.random.seed(42)
        close_5y = pd.Series(
            100 + np.cumsum(np.random.randn(1260) * 0.5),
            index=dates_5y,
        )
        mock_5y.return_value = close_5y

        result = _compute_price_context("AAPL")

        mock_daily.assert_called_once()
        mock_5y.assert_called_once_with("AAPL")
        self.assertIsNotNone(result)
        self.assertAlmostEqual(
            result.current_price,
            float(daily_df["AAPL"]["Close"].iloc[-1]),
            places=2,
        )

    @patch("aegis.price_cache.read_5y_cache")
    @patch("aegis.price_cache.read_daily_cache")
    @patch("aegis.brain.yf.download")
    def test_brain_falls_back_on_cache_miss(self, mock_yf, mock_daily, mock_5y):
        """When both caches miss, brain falls back to direct yfinance."""
        from aegis.brain import _compute_price_context

        mock_daily.return_value = pd.DataFrame()  # cache miss
        mock_5y.return_value = None  # cache miss

        # Simulate yfinance fallback
        dates = pd.bdate_range(end=pd.Timestamp.today().normalize(), periods=300)
        np.random.seed(42)
        base = 100 + np.cumsum(np.random.randn(300) * 0.5)
        raw = pd.DataFrame(
            {"Open": base - 0.5, "High": base + 1, "Low": base - 1,
             "Close": base, "Volume": np.random.randint(1e5, 1e6, 300)},
            index=dates,
        )
        mock_yf.return_value = raw

        result = _compute_price_context("EXOTIC")

        mock_yf.assert_called_once()
        self.assertIsNotNone(result)


if __name__ == "__main__":
    unittest.main()
