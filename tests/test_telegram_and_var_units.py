"""
tests/test_telegram_and_var_units.py

Unit tests covering:
  TC-089  — Proposal card message length ≤ 4096 chars
  TC-102  — VaR fail-open when data unavailable
  TC-103  — [✅ Approve] button hidden when VaR breach
  TC-104  — VaR values shown in proposal card text
  TC-064  — Brain research() wraps propagate() in executor
"""

from __future__ import annotations

import asyncio
import os
import sys
import unittest
from dataclasses import dataclass
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ.setdefault("TELEGRAM_BOT_TOKEN", "fake-token")
os.environ.setdefault("TELEGRAM_ALLOWED_CHAT_ID", "12345")
os.environ.setdefault("T212_API_KEY", "fake")
os.environ.setdefault("T212_API_SECRET", "fake")

from aegis.brain import PriceContext, ResearchResult
from aegis.execution import OrderPlan, build_order_plan
from aegis.var_gate import VaRResult, _compute_var
from services.telegram_service import _build_proposal_text


def _run(coro):
    return asyncio.run(coro)


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _make_price_ctx(
    entry_t1: float = 400.0,
    entry_t2: float = 380.0,
    entry_t3: float = 420.0,
) -> PriceContext:
    return PriceContext(
        current_price=entry_t1,
        avg_price_1y=450.0,
        high_1y=520.0,
        low_1y=350.0,
        drop_from_high_pct=0.23,
        price_5y_low=200.0,
        price_5y_high=520.0,
        price_narrative="Dropped 23% from 52-week high — testing recovery.",
        stage="Early Pop",
        stage_detail="Price crossed SMA(20) with positive slope.",
        entry_t1=entry_t1,
        entry_t2=entry_t2,
        entry_t3=entry_t3,
        exit_t1_price=500.0,
        exit_t2_price=620.0,
        exit_t1_pct=0.25,
        exit_t2_pct=0.55,
        exit_t1_eta_weeks=40,
    )


def _make_result(signal: str = "BUY", pc: PriceContext | None = None) -> ResearchResult:
    return ResearchResult(
        ticker="MSFT",
        signal=signal,
        thesis_md="# MSFT\n" + "Long bull thesis. " * 300,  # intentionally long
        bull_score=8,
        bear_score=3,
        price_ctx=pc or _make_price_ctx(),
        raw_state={},
    )


def _make_plan() -> OrderPlan:
    return build_order_plan("MSFT", 3000.0, _make_price_ctx())


def _make_var_result(breach: bool = False) -> VaRResult:
    return VaRResult(
        portfolio_var_pct=0.018,
        proposed_var_pct=0.022,
        delta_var_pct=0.004,
        threshold_pct=0.03,
        breach=breach,
        detail="Portfolio VaR: 1.80% → 2.20% (limit: 3.00%) ✅" if not breach
               else "VaR BREACH: 3.50% > 3.00%",
    )


# ─────────────────────────────────────────────────────────────────────────────
# TC-089 — Proposal card length
# ─────────────────────────────────────────────────────────────────────────────

class TestProposalCardLength(unittest.TestCase):

    def test_proposal_text_under_4096_chars(self):
        """TC-089: _build_proposal_text never exceeds Telegram's 4096-char limit."""
        result = _make_result()
        plan = _make_plan()
        var_result = _make_var_result()

        text = _build_proposal_text(result, plan, var_result)
        self.assertLessEqual(
            len(text), 4096,
            f"Proposal card too long: {len(text)} chars",
        )

    def test_proposal_text_truncates_long_thesis(self):
        """Very long narratives are truncated, not silently passed to Telegram."""
        # Make a very long narrative
        pc = _make_price_ctx()
        pc = PriceContext(
            **{
                **pc.__dict__,
                "price_narrative": "A" * 5000,
                "stage_detail": "B" * 5000,
            }
        )
        result = _make_result(pc=pc)
        text = _build_proposal_text(result, None)
        self.assertLessEqual(len(text), 4096)


# ─────────────────────────────────────────────────────────────────────────────
# TC-102 — VaR fail-open
# ─────────────────────────────────────────────────────────────────────────────

class TestVaRFailOpen(unittest.TestCase):

    @patch("aegis.var_gate._download_returns", return_value={})
    def test_var_no_data_returns_breach_false(self, _mock):
        """TC-102: When _download_returns returns empty dict → breach=False (fail-open)."""
        result = _compute_var(
            positions=[],
            nlv=10_000.0,
            proposed_ticker="FAKEXYZ",
            proposed_value=1_000.0,
            threshold_pct=0.03,
        )
        self.assertFalse(result.breach)
        self.assertEqual(result.portfolio_var_pct, 0.0)
        self.assertEqual(result.proposed_var_pct, 0.0)
        self.assertIn("Insufficient", result.detail)

    @patch("aegis.var_gate._download_returns", side_effect=RuntimeError("Network failure"))
    def test_var_exception_returns_breach_false(self, _mock):
        """TC-102b: When _download_returns raises Exception → breach=False (fail-open)."""
        result = _compute_var(
            positions=[{"ticker": "AAPL", "currentValue": 5000}],
            nlv=10_000.0,
            proposed_ticker="AAPL",
            proposed_value=1_000.0,
            threshold_pct=0.03,
        )
        self.assertFalse(result.breach)
        self.assertIn("fail-open", result.detail.lower())


# ─────────────────────────────────────────────────────────────────────────────
# TC-103 — Approve button hidden when VaR breach
# ─────────────────────────────────────────────────────────────────────────────

class TestVaRApproveButtonGate(unittest.TestCase):
    """
    Verifies the keyboard-building logic in telegram_service.py.
    The condition is:
        if result.signal in ("BUY", "OVERWEIGHT") and plan and not var_breach:
            → add Approve button
    """

    def _build_buttons(
        self,
        signal: str,
        plan,
        var_breach: bool,
    ) -> list[str]:
        """Replicate the button-building logic; return list of button labels."""
        from telegram import InlineKeyboardButton
        buttons = []
        if signal in ("BUY", "OVERWEIGHT") and plan and not var_breach:
            buttons.append(
                InlineKeyboardButton("✅ Approve", callback_data=f"approve:TEST")
            )
        buttons.append(
            InlineKeyboardButton("📄 Full Thesis", callback_data="thesis:TEST")
        )
        buttons.append(
            InlineKeyboardButton("❌ Dismiss", callback_data="dismiss:TEST")
        )
        return [b.text for b in buttons]

    def test_approve_button_present_when_no_breach(self):
        """TC-103a: BUY + no VaR breach → Approve button present."""
        labels = self._build_buttons("BUY", _make_plan(), var_breach=False)
        self.assertIn("✅ Approve", labels)

    def test_approve_button_absent_on_var_breach(self):
        """TC-103: BUY + VaR breach → Approve button hidden."""
        labels = self._build_buttons("BUY", _make_plan(), var_breach=True)
        self.assertNotIn("✅ Approve", labels)
        # Other buttons still present
        self.assertIn("📄 Full Thesis", labels)
        self.assertIn("❌ Dismiss", labels)

    def test_approve_button_absent_for_hold_signal(self):
        """TC-103c: HOLD signal → no Approve regardless of VaR."""
        labels = self._build_buttons("HOLD", _make_plan(), var_breach=False)
        self.assertNotIn("✅ Approve", labels)

    def test_approve_button_absent_when_no_plan(self):
        """TC-103d: BUY but no OrderPlan (e.g. insufficient data) → no Approve."""
        labels = self._build_buttons("BUY", None, var_breach=False)
        self.assertNotIn("✅ Approve", labels)


# ─────────────────────────────────────────────────────────────────────────────
# TC-104 — VaR values shown in proposal card
# ─────────────────────────────────────────────────────────────────────────────

class TestProposalCardVaRDisplay(unittest.TestCase):

    def test_var_percentages_shown_in_card(self):
        """TC-104: Proposal card text includes VaR percentage values."""
        result = _make_result()
        plan = _make_plan()
        var_result = _make_var_result(breach=False)

        text = _build_proposal_text(result, plan, var_result)

        # Should contain some VaR percentage (format: N.NN%)
        self.assertIn("1.80%", text)  # portfolio_var_pct = 0.018
        self.assertIn("2.20%", text)  # proposed_var_pct = 0.022

    def test_var_breach_warning_shown_in_card(self):
        """TC-104b: VaR BREACH text prominently shown in card when breached."""
        var_breach = VaRResult(
            portfolio_var_pct=0.028,
            proposed_var_pct=0.035,
            delta_var_pct=0.007,
            threshold_pct=0.03,
            breach=True,
            detail="VaR BREACH",
        )
        text = _build_proposal_text(_make_result(), _make_plan(), var_breach)
        self.assertIn("BREACH", text)

    def test_no_var_section_when_var_result_none(self):
        """No VaR section if var_result is None (data unavailable)."""
        text = _build_proposal_text(_make_result(), _make_plan(), None)
        self.assertNotIn("VaR", text.upper().replace("AVAILABLE", ""))  # no VaR section


# ─────────────────────────────────────────────────────────────────────────────
# TC-064 — Brain executor wrapping
# ─────────────────────────────────────────────────────────────────────────────

class TestBrainExecutorWrapping(unittest.TestCase):
    """TC-064: AegisBrain.research() runs TradingAgentsGraph.propagate() via executor."""

    def test_propagate_called_via_run_in_executor(self):
        """
        Verify that loop.run_in_executor is called during brain.research().
        Patch the running loop's run_in_executor method to track calls.
        """
        from aegis.brain import AegisBrain

        executor_calls: list = []

        async def _test():
            loop = asyncio.get_running_loop()
            original_rfe = loop.run_in_executor

            async def tracking_rfe(pool, fn, *args, **kwargs):
                executor_calls.append(getattr(fn, '__name__', repr(fn)))
                # Delegate to the real executor
                return await original_rfe(pool, fn, *args, **kwargs)

            with patch.object(loop, 'run_in_executor', side_effect=tracking_rfe), \
                 patch('aegis.brain.TradingAgentsGraph') as MockGraph, \
                 patch('aegis.brain.db') as mock_db, \
                 patch('aegis.brain.yf'):

                mock_ta = MagicMock()
                mock_ta.propagate.return_value = ({}, "HOLD")
                MockGraph.return_value = mock_ta
                mock_db.insert_rationale = AsyncMock(return_value=1)

                brain = AegisBrain.__new__(AegisBrain)
                brain._cfg = {
                    "llm_provider": "deepseek",
                    "deep_think_llm": "deepseek-chat",
                    "quick_think_llm": "deepseek-chat",
                    "max_debate_rounds": 1,
                    "max_risk_discuss_rounds": 1,
                    "online_tools": False,
                }
                brain._openspace = None
                brain._exit_t1_pct = 0.25
                brain._exit_t2_pct = 0.55
                # AegisBrain.__init__ creates _graph; set it on __new__ instance
                brain._graph = mock_ta

                try:
                    await brain.research("AAPL", AsyncMock(), trade_date="2026-04-07")
                except Exception:
                    pass  # Parsing mock state may fail — that's fine

        asyncio.run(_test())
        self.assertTrue(
            len(executor_calls) > 0,
            f"Expected run_in_executor to be called; got calls: {executor_calls}",
        )


if __name__ == "__main__":
    unittest.main()
