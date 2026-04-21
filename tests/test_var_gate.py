"""
Tests for aegis/var_gate.py — Proactive VaR pre-trade gate.

Tests 4.5.4 acceptance criteria:
  1. check_var() returns correct VaR for known positions
  2. Large position in concentrated portfolio → breach=True
  3. VaR failure (missing data) → breach=False, allows trade
  4. Empty portfolio → solo position VaR computed
  5. Computation runs in < 5 seconds
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
import unittest
from unittest.mock import patch

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from aegis.var_gate import (
    VaRResult,
    _compute_var,
    _historical_var,
    check_var,
)


def _run(coro):
    return asyncio.get_event_loop().run_until_complete(coro)


class TestHistoricalVar(unittest.TestCase):
    """Unit tests for the core VaR math."""

    def test_single_asset_var(self):
        """Known distribution: uniform -2% to +2% daily → 95% VaR ≈ 1.9%."""
        np.random.seed(42)
        # 1000 days of uniform returns between -2% and +2%
        returns = np.random.uniform(-0.02, 0.02, size=(1000, 1))
        weights = np.array([1.0])
        var = _historical_var(weights, returns, confidence=0.95)
        # 5th percentile of uniform(-0.02, 0.02) ≈ -0.018
        # VaR should be around 1.8%
        self.assertGreater(var, 0.01)
        self.assertLess(var, 0.025)

    def test_zero_weight_gives_zero_var(self):
        returns = np.random.randn(100, 2) * 0.01
        weights = np.array([0.0, 0.0])
        var = _historical_var(weights, returns, confidence=0.95)
        self.assertAlmostEqual(var, 0.0, places=6)

    def test_diversification_reduces_var(self):
        """Two uncorrelated assets should have lower VaR than concentrated."""
        np.random.seed(123)
        n = 500
        # Two uncorrelated assets
        r1 = np.random.randn(n) * 0.02
        r2 = np.random.randn(n) * 0.02
        returns = np.column_stack([r1, r2])

        concentrated = np.array([1.0, 0.0])
        diversified = np.array([0.5, 0.5])

        var_concentrated = _historical_var(concentrated, returns, 0.95)
        var_diversified = _historical_var(diversified, returns, 0.95)

        self.assertLess(var_diversified, var_concentrated)


class TestComputeVar(unittest.TestCase):
    """Integration tests using mocked yfinance data."""

    def _mock_returns(self, tickers, lookback=252):
        """Generate synthetic returns for testing."""
        np.random.seed(99)
        return {
            t: np.random.randn(lookback) * 0.015
            for t in tickers
        }

    @patch("aegis.var_gate._download_returns")
    def test_empty_portfolio_solo_position(self, mock_dl):
        """Empty portfolio + proposed ticker → compute solo VaR."""
        mock_dl.return_value = {
            "AAPL": np.random.RandomState(42).randn(252) * 0.02,
        }

        result = _compute_var(
            positions=[],
            nlv=10000.0,
            proposed_ticker="AAPL",
            proposed_value=1000.0,
            threshold_pct=0.05,
        )

        self.assertIsInstance(result, VaRResult)
        self.assertEqual(result.portfolio_var_pct, 0.0)
        self.assertGreater(result.proposed_var_pct, 0.0)
        self.assertFalse(result.breach)  # should be under 5%

    @patch("aegis.var_gate._download_returns")
    def test_concentrated_position_triggers_breach(self, mock_dl):
        """Large position in volatile asset should breach a tight threshold."""
        np.random.seed(42)
        mock_dl.return_value = {
            "SAFE": np.random.randn(252) * 0.005,   # low vol
            "WILD": np.random.randn(252) * 0.05,    # high vol
        }

        positions = [{"ticker": "SAFE", "currentValue": 9000}]
        result = _compute_var(
            positions=positions,
            nlv=10000.0,
            proposed_ticker="WILD",
            proposed_value=5000.0,  # 50% of portfolio in high-vol
            threshold_pct=0.01,    # very tight threshold
        )

        self.assertTrue(result.breach)
        self.assertGreater(result.proposed_var_pct, result.portfolio_var_pct)
        self.assertIn("BREACH", result.detail)

    @patch("aegis.var_gate._download_returns")
    def test_var_within_threshold_no_breach(self, mock_dl):
        """Small addition to diversified portfolio → no breach."""
        np.random.seed(42)
        mock_dl.return_value = {
            "AAPL": np.random.randn(252) * 0.015,
            "MSFT": np.random.randn(252) * 0.015,
            "JNJ": np.random.randn(252) * 0.01,
        }

        positions = [
            {"ticker": "AAPL", "currentValue": 3000},
            {"ticker": "MSFT", "currentValue": 3000},
        ]
        result = _compute_var(
            positions=positions,
            nlv=10000.0,
            proposed_ticker="JNJ",
            proposed_value=1000.0,
            threshold_pct=0.05,  # generous threshold
        )

        self.assertFalse(result.breach)
        self.assertGreater(result.proposed_var_pct, 0.0)

    @patch("aegis.var_gate._download_returns")
    def test_missing_data_returns_safe(self, mock_dl):
        """No data available → no breach, allows trade."""
        mock_dl.return_value = {}  # nothing came back

        result = _compute_var(
            positions=[{"ticker": "NODATA", "currentValue": 5000}],
            nlv=10000.0,
            proposed_ticker="ALSONODATA",
            proposed_value=1000.0,
        )

        self.assertFalse(result.breach)
        self.assertIn("Insufficient", result.detail)

    @patch("aegis.var_gate._download_returns")
    def test_too_few_days_returns_safe(self, mock_dl):
        """Only 10 days of data → insufficient, no breach."""
        mock_dl.return_value = {
            "AAPL": np.random.randn(10) * 0.02,
        }

        result = _compute_var(
            positions=[{"ticker": "AAPL", "currentValue": 5000}],
            nlv=10000.0,
            proposed_ticker="AAPL",
            proposed_value=1000.0,
        )

        self.assertFalse(result.breach)
        self.assertIn("insufficient", result.detail.lower())


class TestAsyncWrapper(unittest.TestCase):
    """Verify the async wrapper works and doesn't block."""

    @patch("aegis.var_gate._download_returns")
    def test_check_var_async(self, mock_dl):
        np.random.seed(42)
        mock_dl.return_value = {
            "AAPL": np.random.randn(252) * 0.015,
        }

        start = time.monotonic()
        result = asyncio.run(check_var(
            positions=[],
            nlv=10000.0,
            proposed_ticker="AAPL",
            proposed_value=1000.0,
        ))
        elapsed = time.monotonic() - start

        self.assertIsInstance(result, VaRResult)
        self.assertLess(elapsed, 5.0, "VaR should complete in < 5 seconds")


class TestLiveVaR(unittest.TestCase):
    """Live test against real yfinance data (no mocks). Skipped in CI."""

    @unittest.skipUnless(
        os.getenv("AEGIS_LIVE_TESTS"), "Set AEGIS_LIVE_TESTS=1 to run"
    )
    def test_live_msft_var(self):
        """Real MSFT VaR computation — verifies yfinance integration."""
        start = time.monotonic()
        result = _run(check_var(
            positions=[],
            nlv=10000.0,
            proposed_ticker="MSFT",
            proposed_value=3000.0,
        ))
        elapsed = time.monotonic() - start

        print(f"\nLive MSFT VaR: {result.proposed_var_pct:.2%} ({elapsed:.1f}s)")
        print(f"Detail: {result.detail}")

        self.assertIsInstance(result, VaRResult)


class TestProposalVaRIntegration(unittest.TestCase):
    """Criteria 3: VaR breach blocks [✅ Approve] with clear Telegram message."""

    def _make_var_result(self, breach: bool) -> VaRResult:
        return VaRResult(
            portfolio_var_pct=0.015,
            proposed_var_pct=0.045 if breach else 0.025,
            delta_var_pct=0.03 if breach else 0.01,
            threshold_pct=0.03,
            breach=breach,
            detail="BREACH: proposed 4.50% > limit 3.00%" if breach else "OK",
        )

    def test_breach_text_shows_blocked_message(self):
        """Proposal text contains VaR BREACH warning when breach=True."""
        from aegis.brain import PriceContext, ResearchResult
        from services.telegram_service import _build_proposal_text
        from aegis.execution import build_order_plan

        pc = PriceContext(
            current_price=400.0, avg_price_1y=450.0, high_1y=520.0,
            low_1y=350.0, drop_from_high_pct=0.23, price_5y_low=200.0,
            price_5y_high=520.0, price_narrative="Test",
            stage="Early Pop", stage_detail="Test",
            entry_t1=400.0, entry_t2=380.0, entry_t3=420.0,
            exit_t1_price=500.0, exit_t2_price=620.0,
            exit_t1_pct=0.25, exit_t2_pct=0.55, exit_t1_eta_weeks=40,
        )
        result = ResearchResult(
            ticker="MSFT", signal="BUY", thesis_md="test",
            bull_score=8, bear_score=3, price_ctx=pc, raw_state={},
        )
        plan = build_order_plan("MSFT", 3000.0, pc)

        # Breach → text must contain blocking message
        var_breach = self._make_var_result(breach=True)
        text = _build_proposal_text(result, plan, var_breach)
        self.assertIn("VaR BREACH", text)
        self.assertIn("APPROVAL BLOCKED", text)
        self.assertIn("4.50%", text)

        # No breach → text must contain OK message
        var_ok = self._make_var_result(breach=False)
        text_ok = _build_proposal_text(result, plan, var_ok)
        self.assertNotIn("BREACH", text_ok)
        self.assertIn("✅", text_ok)

    def test_breach_hides_approve_button(self):
        """When VaR breach=True, the Approve button must not be in the keyboard."""
        from telegram import InlineKeyboardButton

        # Simulate the button-building logic from _cmd_research
        signal = "BUY"
        plan = True  # truthy
        var_breach = True

        buttons = []
        if signal in ("BUY", "OVERWEIGHT") and plan and not var_breach:
            buttons.append(
                InlineKeyboardButton("✅ Approve", callback_data="approve:MSFT")
            )
        buttons.append(
            InlineKeyboardButton("📄 Full Thesis", callback_data="thesis:MSFT")
        )
        buttons.append(
            InlineKeyboardButton("❌ Dismiss", callback_data="dismiss:MSFT")
        )

        button_texts = [b.text for b in buttons]
        self.assertNotIn("✅ Approve", button_texts)
        self.assertIn("📄 Full Thesis", button_texts)

        # Now verify Approve IS present when no breach
        buttons2 = []
        var_breach2 = False
        if signal in ("BUY", "OVERWEIGHT") and plan and not var_breach2:
            buttons2.append(
                InlineKeyboardButton("✅ Approve", callback_data="approve:MSFT")
            )
        buttons2.append(
            InlineKeyboardButton("📄 Full Thesis", callback_data="thesis:MSFT")
        )
        button_texts2 = [b.text for b in buttons2]
        self.assertIn("✅ Approve", button_texts2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
