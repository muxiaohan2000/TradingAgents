"""
Phase 4.3 Acceptance Criteria Tests

Tests:
  1. Unauthorised chat_id messages are silently dropped
  2. /research flow: brain → proposal card with inline buttons
  3. [✅ Approve] places 3 entry orders + 2 exit orders (mock T212)
  4. Exit limits at correct +25% / +55% prices
  5. All orders recorded in DB with correct fields
  6. [❌ Cancel] cancels pending orders and updates DB

Uses unittest.mock to avoid real T212/Telegram calls.
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import unittest
from dataclasses import dataclass
from unittest.mock import AsyncMock, MagicMock, patch

# Ensure repo root on path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Patch env before any imports that read it
os.environ.setdefault("TELEGRAM_BOT_TOKEN", "fake-token")
os.environ.setdefault("TELEGRAM_ALLOWED_CHAT_ID", "12345")
os.environ.setdefault("T212_API_KEY", "fake")
os.environ.setdefault("T212_API_SECRET", "fake")

import aiosqlite

from aegis.brain import PriceContext, ResearchResult
from aegis.execution import OrderPlan, TrancheExecutor, build_order_plan
from aegis import database as db


# ── Helpers ───────────────────────────────────────────────────────────────────

def _make_price_ctx() -> PriceContext:
    """MSFT-like PriceContext for deterministic testing."""
    return PriceContext(
        current_price=400.0,
        avg_price_1y=450.0,
        high_1y=520.0,
        low_1y=350.0,
        drop_from_high_pct=0.23,
        price_5y_low=200.0,
        price_5y_high=520.0,
        price_narrative="Dropped 23% from 52-week high",
        stage="Early Pop",
        stage_detail="Price crossed SMA(20)",
        entry_t1=400.0,
        entry_t2=380.0,
        entry_t3=420.0,
        exit_t1_price=500.0,   # +25%
        exit_t2_price=620.0,   # +55%
        exit_t1_pct=0.25,
        exit_t2_pct=0.55,
        exit_t1_eta_weeks=40,
    )


def _make_result(pc: PriceContext | None = None) -> ResearchResult:
    return ResearchResult(
        ticker="MSFT",
        signal="BUY",
        thesis_md="# MSFT Thesis\nBull case strong.",
        bull_score=8,
        bear_score=3,
        price_ctx=pc or _make_price_ctx(),
        raw_state={},
    )


def _make_order_plan(pc: PriceContext | None = None) -> OrderPlan:
    pc = pc or _make_price_ctx()
    return build_order_plan("MSFT", 3000.0, pc)


def _run(coro):
    """Run an async coroutine synchronously."""
    return asyncio.run(coro)


# ── Test: Order plan math ─────────────────────────────────────────────────────

class TestOrderPlan(unittest.TestCase):
    """Verify build_order_plan computes correct quantities and prices."""

    def test_tranche_allocation(self):
        pc = _make_price_ctx()
        plan = build_order_plan("MSFT", 3000.0, pc)

        # 33% of 3000 = $990 for T1, $990 for T2, $1020 for T3
        self.assertEqual(plan.ticker, "MSFT")
        self.assertEqual(plan.capital, 3000.0)

        # T1: 990 / 400 = 2.475
        self.assertAlmostEqual(plan.t1_qty, 2.475, places=3)
        # T2: 990 / 380 ≈ 2.6053
        self.assertAlmostEqual(plan.t2_qty, 2.6053, places=3)
        # T3: 1020 / 420 ≈ 2.4286
        self.assertAlmostEqual(plan.t3_qty, 2.4286, places=3)

    def test_exit_prices_match_price_context(self):
        pc = _make_price_ctx()
        plan = build_order_plan("MSFT", 3000.0, pc)

        # Exit prices come directly from PriceContext
        self.assertEqual(plan.exit_1_price, 500.0)   # +25%
        self.assertEqual(plan.exit_2_price, 620.0)   # +55%


# ── Test: Execution with mock T212 ────────────────────────────────────────────

class TestTrancheExecutor(unittest.TestCase):
    """Verify execute_entry + place_exit_orders record in DB correctly."""

    def setUp(self):
        self._tmpfile = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self._db_path = self._tmpfile.name
        self._tmpfile.close()

    def tearDown(self):
        os.unlink(self._db_path)

    def test_execute_entry_places_3_orders_and_records_in_db(self):
        """Criteria 3+5: Approve places 3 entry orders, all in DB."""

        async def _run_test():
            conn = await aiosqlite.connect(self._db_path)
            conn.row_factory = aiosqlite.Row
            await db.init_db(conn)

            # Mock T212 client
            t212 = MagicMock()
            order_counter = iter(range(1001, 1010))
            t212.place_market_order = AsyncMock(
                side_effect=lambda tkr, qty: {"id": next(order_counter)}
            )
            t212.place_limit_order = AsyncMock(
                side_effect=lambda tkr, qty, price: {"id": next(order_counter)}
            )

            # Mock Shield: market is open
            shield = MagicMock()
            shield.is_market_open.return_value = True

            executor = TrancheExecutor(t212, shield)
            plan = _make_order_plan()

            # Execute entry
            entry_ids = await executor.execute_entry(plan, conn)
            self.assertEqual(len(entry_ids), 3, "Should create 3 trade rows")

            # Verify T1 is market order
            t212.place_market_order.assert_called_once_with("MSFT", plan.t1_qty)
            # Verify T2 + T3 are limit orders
            self.assertEqual(t212.place_limit_order.call_count, 2)

            # Verify DB rows
            async with conn.execute(
                "SELECT * FROM trades WHERE ticker='MSFT' AND direction='buy' ORDER BY tranche"
            ) as cur:
                rows = await cur.fetchall()

            self.assertEqual(len(rows), 3)
            for i, row in enumerate(rows, start=1):
                self.assertEqual(row["tranche"], i)
                self.assertEqual(row["direction"], "buy")
                self.assertIsNotNone(row["order_id"])
                self.assertEqual(row["status"], "pending")

            await conn.close()

        _run(_run_test())

    def test_place_exit_orders_at_correct_prices(self):
        """Criteria 4: Exit limits at +25% and +55%."""

        async def _run_test():
            conn = await aiosqlite.connect(self._db_path)
            conn.row_factory = aiosqlite.Row
            await db.init_db(conn)

            t212 = MagicMock()
            order_counter = iter(range(2001, 2010))
            t212.place_limit_order = AsyncMock(
                side_effect=lambda tkr, qty, price: {"id": next(order_counter)}
            )

            shield = MagicMock()
            shield.is_market_open.return_value = True

            executor = TrancheExecutor(t212, shield)
            plan = _make_order_plan()
            total_qty = plan.t1_qty + plan.t2_qty + plan.t3_qty

            exit_ids = await executor.place_exit_orders(plan, total_qty, conn)
            self.assertEqual(len(exit_ids), 2, "Should create 2 exit trade rows")

            # Verify limit prices
            calls = t212.place_limit_order.call_args_list
            # Exit 1: sell at $500 (+25%)
            self.assertAlmostEqual(calls[0].args[2], 500.0, places=2)
            # Exit 2: sell at $620 (+55%)
            self.assertAlmostEqual(calls[1].args[2], 620.0, places=2)

            # Sell quantities are negative
            self.assertLess(calls[0].args[1], 0, "Exit order qty should be negative (sell)")
            self.assertLess(calls[1].args[1], 0, "Exit order qty should be negative (sell)")

            # Verify DB rows
            async with conn.execute(
                "SELECT * FROM trades WHERE ticker='MSFT' AND direction='sell' ORDER BY tranche"
            ) as cur:
                rows = await cur.fetchall()

            self.assertEqual(len(rows), 2)
            self.assertAlmostEqual(float(rows[0]["price"]), 500.0, places=2)
            self.assertAlmostEqual(float(rows[1]["price"]), 620.0, places=2)

            await conn.close()

        _run(_run_test())

    def test_cancel_ticker_orders_updates_db(self):
        """Criteria 6: Cancel updates DB status to 'cancelled'."""

        async def _run_test():
            conn = await aiosqlite.connect(self._db_path)
            conn.row_factory = aiosqlite.Row
            await db.init_db(conn)

            # Insert a pending order
            trade_id = await db.insert_trade(
                conn, ticker="MSFT", direction="buy", tranche=2,
                quantity=2.5, price=380.0, order_id="ORD-999",
            )

            t212 = MagicMock()
            t212.cancel_order = AsyncMock(return_value=True)

            shield = MagicMock()
            executor = TrancheExecutor(t212, shield)

            count = await executor.cancel_ticker_orders("MSFT", conn)
            self.assertEqual(count, 1)

            # Verify DB status updated
            async with conn.execute(
                "SELECT status FROM trades WHERE id=?", (trade_id,)
            ) as cur:
                row = await cur.fetchone()
            self.assertEqual(row["status"], "cancelled")

            await conn.close()

        _run(_run_test())

    def test_market_closed_rejects_entry(self):
        """Shield prevents order placement when market is closed."""

        async def _run_test():
            conn = await aiosqlite.connect(self._db_path)
            conn.row_factory = aiosqlite.Row
            await db.init_db(conn)

            t212 = MagicMock()
            shield = MagicMock()
            shield.is_market_open.return_value = False

            executor = TrancheExecutor(t212, shield)
            plan = _make_order_plan()

            with self.assertRaises(RuntimeError):
                await executor.execute_entry(plan, conn)

            # No T212 calls should have been made
            t212.place_market_order.assert_not_called()
            t212.place_limit_order.assert_not_called()

            await conn.close()

        _run(_run_test())


# ── Test: Telegram auth guard ─────────────────────────────────────────────────

class TestTelegramAuth(unittest.TestCase):
    """Criteria 1: Unauthorised chat_id silently dropped."""

    def test_unauthorised_chat_dropped(self):
        from services.telegram_service import _authorised, _ALLOWED_CHAT_ID

        # Authorised
        update = MagicMock()
        update.effective_chat.id = _ALLOWED_CHAT_ID
        self.assertTrue(_authorised(update))

        # Unauthorised
        update.effective_chat.id = 99999
        self.assertFalse(_authorised(update))

        # No chat at all
        update.effective_chat = None
        self.assertFalse(_authorised(update))


# ── Test: Proposal text builder ───────────────────────────────────────────────

class TestProposalBuilder(unittest.TestCase):
    """Verify the Telegram proposal card includes all required fields."""

    def test_proposal_contains_price_context(self):
        from services.telegram_service import _build_proposal_text

        result = _make_result()
        plan = _make_order_plan()
        text = _build_proposal_text(result, plan)

        self.assertIn("MSFT", text)
        self.assertIn("BUY", text)
        self.assertIn("PRICE CONTEXT", text)
        self.assertIn("ENTRY PLAN", text)
        self.assertIn("EXIT TARGETS", text)
        self.assertIn("ALLOCATION", text)
        # Check exit prices present
        self.assertIn("500.00", text)   # +25% exit
        self.assertIn("620.00", text)   # +55% exit
        # Check tranche prices
        self.assertIn("400.00", text)   # T1
        self.assertIn("380.00", text)   # T2
        self.assertIn("420.00", text)   # T3

    def test_proposal_no_price_ctx_shows_warning(self):
        from services.telegram_service import _build_proposal_text

        result = _make_result(pc=None)
        result.price_ctx = None
        text = _build_proposal_text(result, None)

        self.assertIn("Price data unavailable", text)

    def test_proposal_under_telegram_limit(self):
        from services.telegram_service import _build_proposal_text, _MAX_MSG_LEN

        result = _make_result()
        plan = _make_order_plan()
        text = _build_proposal_text(result, plan)

        self.assertLessEqual(len(text), _MAX_MSG_LEN)


if __name__ == "__main__":
    unittest.main(verbosity=2)
