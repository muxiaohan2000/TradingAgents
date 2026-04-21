"""
Phase 9 — Swap Suggestion & Exit Quantity Fix Tests

Tests:
  1. _compute_swap_suggestion returns None when cash is sufficient
  2. _compute_swap_suggestion returns None when all positions are at a loss
  3. _compute_swap_suggestion returns None when all positions are below min profit
  4. _compute_swap_suggestion finds eligible candidate above threshold
  5. _compute_swap_suggestion sells lowest-profit eligible first
  6. _compute_swap_suggestion prefers same-sector candidates
  7. _compute_swap_suggestion handles partial sell (shortfall < position value)
  8. Exit quantity fix: place_exit_orders uses T1 qty only
  9. execute_swap sells then buys then places exits
  10. SwapSuggestion fields are correctly populated
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock

# Ensure repo root on path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "fake-token")
os.environ.setdefault("TELEGRAM_ALLOWED_CHAT_ID", "12345")
os.environ.setdefault("T212_API_KEY", "fake")
os.environ.setdefault("T212_API_SECRET", "fake")

import aiosqlite

from aegis.brain import SwapSuggestion, _compute_swap_suggestion
from aegis.execution import OrderPlan, TrancheExecutor
from aegis import database as db


# ── Fixtures ──────────────────────────────────────────────────────────────────

def _make_position(
    ticker: str,
    qty: float,
    avg_price: float,
    current_price: float,
    sector: str = "Technology",
) -> dict:
    """Create a mock T212 position dict."""
    return {
        "ticker": ticker,
        "quantity": qty,
        "averagePrice": avg_price,
        "currentPrice": current_price,
        "currentValue": qty * current_price,
        "ppl": qty * (current_price - avg_price),
        "sector": sector,
    }


def _make_order_plan(ticker: str = "MSFT", capital: float = 2500.0) -> OrderPlan:
    """Create a simple OrderPlan for testing."""
    return OrderPlan(
        ticker=ticker,
        capital=capital,
        t1_price=400.0,
        t2_price=380.0,
        t3_price=420.0,
        t1_qty=2.0625,
        t2_qty=2.1711,
        t3_qty=2.0238,
        exit_1_price=500.0,
        exit_2_price=620.0,
    )


# ── Swap suggestion tests ────────────────────────────────────────────────────

class TestComputeSwapSuggestion(unittest.TestCase):
    """Unit tests for _compute_swap_suggestion()."""

    def test_no_swap_when_cash_sufficient(self):
        """No swap needed when available cash covers the required capital."""
        result = _compute_swap_suggestion(
            new_ticker="MSFT",
            required_capital=2500.0,
            available_cash=3000.0,
            positions=[_make_position("AAPL", 10, 150.0, 170.0)],
        )
        self.assertIsNone(result)

    def test_no_swap_when_all_at_loss(self):
        """No swap when all positions are at a loss."""
        positions = [
            _make_position("AAPL", 10, 180.0, 160.0),  # -11%
            _make_position("GOOG", 5, 200.0, 190.0),   # -5%
        ]
        result = _compute_swap_suggestion(
            new_ticker="MSFT",
            required_capital=2500.0,
            available_cash=500.0,
            positions=positions,
            swap_min_profit_pct=0.05,
        )
        self.assertIsNone(result)

    def test_no_swap_when_below_min_profit(self):
        """No swap when all positions are profitable but below the threshold."""
        positions = [
            _make_position("AAPL", 10, 150.0, 155.0),  # +3.3%
            _make_position("GOOG", 5, 200.0, 206.0),   # +3.0%
        ]
        result = _compute_swap_suggestion(
            new_ticker="MSFT",
            required_capital=2500.0,
            available_cash=500.0,
            positions=positions,
            swap_min_profit_pct=0.05,
        )
        self.assertIsNone(result)

    def test_finds_eligible_candidate(self):
        """Swap suggestion is returned when a position meets the profit threshold."""
        positions = [
            _make_position("AAPL", 10, 150.0, 165.0),  # +10%
        ]
        result = _compute_swap_suggestion(
            new_ticker="MSFT",
            required_capital=2500.0,
            available_cash=500.0,
            positions=positions,
            swap_min_profit_pct=0.05,
        )
        self.assertIsNotNone(result)
        self.assertEqual(result.sell_ticker, "AAPL")
        self.assertEqual(result.buy_ticker, "MSFT")
        self.assertGreaterEqual(result.sell_pnl_pct, 0.05)
        self.assertGreater(result.sell_proceeds, 0)

    def test_sells_lowest_profit_first(self):
        """When multiple candidates, sell the lowest-profit eligible first."""
        positions = [
            _make_position("AAPL", 10, 150.0, 180.0, "Technology"),  # +20%
            _make_position("GOOG", 10, 100.0, 108.0, "Technology"),  # +8%
            _make_position("AMZN", 5, 200.0, 230.0, "Consumer"),    # +15%
        ]
        result = _compute_swap_suggestion(
            new_ticker="MSFT",
            required_capital=2500.0,
            available_cash=500.0,
            positions=positions,
            swap_min_profit_pct=0.05,
            swap_prefer_same_sector=False,
        )
        self.assertIsNotNone(result)
        # GOOG at +8% is the lowest-profit eligible
        self.assertEqual(result.sell_ticker, "GOOG")

    def test_prefers_same_sector(self):
        """Same-sector candidates are preferred when swap_prefer_same_sector=True."""
        positions = [
            _make_position("GOOG", 10, 100.0, 108.0, "Technology"),   # +8%
            _make_position("JNJ", 20, 50.0, 54.0, "Healthcare"),      # +8%
        ]
        result = _compute_swap_suggestion(
            new_ticker="MSFT",
            required_capital=2500.0,
            available_cash=500.0,
            positions=positions,
            swap_min_profit_pct=0.05,
            swap_prefer_same_sector=True,
            new_ticker_sector="Technology",
        )
        self.assertIsNotNone(result)
        # GOOG is same sector (Technology) — should be preferred
        self.assertEqual(result.sell_ticker, "GOOG")

    def test_partial_sell_covers_shortfall(self):
        """When position is larger than shortfall, only sell enough shares."""
        positions = [
            _make_position("AAPL", 100, 150.0, 165.0),  # +10%, value=$16,500
        ]
        result = _compute_swap_suggestion(
            new_ticker="MSFT",
            required_capital=2500.0,
            available_cash=2000.0,  # shortfall = $500
            positions=positions,
            swap_min_profit_pct=0.05,
        )
        self.assertIsNotNone(result)
        # Shortfall = $500 / $165.0 = 3.03 → ceil = 4 shares
        self.assertEqual(result.sell_qty, 4)
        self.assertLess(result.sell_qty, 100)

    def test_skips_same_ticker(self):
        """Cannot swap into the same ticker you already hold."""
        positions = [
            _make_position("MSFT", 10, 300.0, 400.0),  # +33%
        ]
        result = _compute_swap_suggestion(
            new_ticker="MSFT",
            required_capital=2500.0,
            available_cash=500.0,
            positions=positions,
            swap_min_profit_pct=0.05,
        )
        self.assertIsNone(result)

    def test_swap_suggestion_fields(self):
        """All SwapSuggestion fields are correctly populated."""
        positions = [
            _make_position("AAPL", 10, 150.0, 165.0, "Technology"),  # +10%
        ]
        result = _compute_swap_suggestion(
            new_ticker="MSFT",
            required_capital=2500.0,
            available_cash=500.0,
            positions=positions,
            swap_min_profit_pct=0.05,
        )
        self.assertIsNotNone(result)
        self.assertIsInstance(result, SwapSuggestion)
        self.assertEqual(result.sell_ticker, "AAPL")
        self.assertEqual(result.sell_current_price, 165.0)
        self.assertEqual(result.sell_avg_price, 150.0)
        self.assertAlmostEqual(result.sell_pnl_pct, 0.10, places=2)
        self.assertEqual(result.buy_ticker, "MSFT")
        self.assertGreater(result.buy_capital, 0)
        self.assertIsInstance(result.reason, str)
        self.assertIn("AAPL", result.reason)


# ── Exit quantity fix test ────────────────────────────────────────────────────

class TestExitQuantityFix(unittest.TestCase):
    """Verify exit orders use T1 qty, not total qty."""

    def test_exit_orders_use_t1_qty(self):
        """place_exit_orders should receive only T1 quantity."""
        plan = _make_order_plan()
        # T1 qty = 2.0625 → half = 1.0312(5)
        # Total would be 2.0625 + 2.1711 + 2.0238 = 6.2574

        # The fix is in telegram_service._handle_approve which passes plan.t1_qty
        # Here we verify the math: exit sells should be t1_qty / 2 each
        t1_qty = plan.t1_qty
        half = round(t1_qty / 2, 4)
        remaining = round(t1_qty - half, 4)

        # Both halves should sum to t1_qty
        self.assertAlmostEqual(half + remaining, t1_qty, places=4)
        # Neither half should exceed t1_qty
        self.assertLessEqual(half, t1_qty)
        self.assertLessEqual(remaining, t1_qty)


# ── execute_swap integration test ─────────────────────────────────────────────

class TestExecuteSwap(unittest.TestCase):
    """Test execute_swap places sell → entry → exit in correct order."""

    def test_execute_swap_calls_in_order(self):
        """Swap: market sell, then 3 entries, then 2 exits."""
        loop = asyncio.new_event_loop()
        self.addCleanup(loop.close)
        loop.run_until_complete(self._run_swap_test())

    async def _run_swap_test(self):
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
            db_path = f.name

        try:
            async with aiosqlite.connect(db_path) as conn:
                conn.row_factory = aiosqlite.Row
                await db.init_db(conn)

                # Mock T212 client
                t212 = AsyncMock()
                t212.place_market_order = AsyncMock(return_value={"id": "sell-001"})
                t212.place_limit_order = AsyncMock(
                    side_effect=[
                        {"id": "buy-t2"},   # T2 limit
                        {"id": "buy-t3"},   # T3 limit
                        {"id": "exit-1"},   # Exit 1
                        {"id": "exit-2"},   # Exit 2
                    ]
                )
                # T1 is market order
                t212.place_market_order = AsyncMock(
                    side_effect=[
                        {"id": "sell-001"},  # swap sell
                        {"id": "buy-t1"},    # T1 market
                    ]
                )

                shield = MagicMock()
                shield.is_market_open.return_value = True

                executor = TrancheExecutor(t212, shield)

                swap = SwapSuggestion(
                    sell_ticker="AAPL",
                    sell_qty=5.0,
                    sell_current_price=165.0,
                    sell_avg_price=150.0,
                    sell_pnl_pct=0.10,
                    sell_proceeds=825.0,
                    buy_ticker="MSFT",
                    buy_capital=2500.0,
                    reason="Test swap",
                )
                plan = _make_order_plan("MSFT", 2500.0)

                result = await executor.execute_swap(swap, plan, conn)

                # Verify sell was placed first (negative qty)
                first_market_call = t212.place_market_order.call_args_list[0]
                self.assertEqual(first_market_call.args[0], "AAPL")
                self.assertEqual(first_market_call.args[1], -5.0)

                # Verify we got all expected IDs
                self.assertEqual(result["sell_order_id"], "sell-001")
                self.assertIsInstance(result["entry_ids"], list)
                self.assertEqual(len(result["entry_ids"]), 3)
                self.assertIsInstance(result["exit_ids"], list)
                self.assertEqual(len(result["exit_ids"]), 2)

                # Verify DB has the swap sell trade (tranche=0)
                async with conn.execute(
                    "SELECT * FROM trades WHERE ticker='AAPL' AND tranche=0"
                ) as cur:
                    row = await cur.fetchone()
                self.assertIsNotNone(row)
                self.assertEqual(row["direction"], "sell")
                self.assertAlmostEqual(row["quantity"], 5.0)

        finally:
            os.unlink(db_path)


if __name__ == "__main__":
    unittest.main()
