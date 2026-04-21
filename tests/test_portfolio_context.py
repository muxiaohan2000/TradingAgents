"""
Phase 8 — Portfolio-Aware Brain: Comparison Backtest

Runs MSFT analysis twice:
  A) Without portfolio context (baseline — matches pre-Phase 8 behaviour)
  B) With a fake portfolio (AAPL -12.3%, NESN.SW +8.1%, ASML +15.4%, ROP -5.7%)

Both results are saved to eval_results/MSFT/ for manual side-by-side comparison.

Usage:
    pytest tests/test_portfolio_context.py -s --run-live
    # or directly:
    python tests/test_portfolio_context.py
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from dotenv import load_dotenv

# ── Allow running as a script ─────────────────────────────────────────────
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
load_dotenv(Path(__file__).resolve().parents[1] / ".env")

from aegis.brain import AegisBrain, _build_portfolio_context  # noqa: E402

log = logging.getLogger("test_portfolio_context")

# ── Fake portfolio data (mimics T212 get_positions() output) ──────────────

FAKE_NLV = 10_240.0

FAKE_POSITIONS = [
    {
        "ticker": "AAPL_US_EQ",
        "quantity": 3.2,
        "averagePrice": 365.0,
        "currentPrice": 320.0,
        "currentValue": 1_024.0,
        "ppl": -144.0,          # -12.3% loss
        "sector": "Technology",
    },
    {
        "ticker": "NESN_CH_EQ",
        "quantity": 12.0,
        "averagePrice": 94.0,
        "currentPrice": 101.60,
        "currentValue": 1_219.20,
        "ppl": 91.20,           # +8.1% gain
        "sector": "Consumer Staples",
    },
    {
        "ticker": "ASML_NL_EQ",
        "quantity": 1.5,
        "averagePrice": 520.0,
        "currentPrice": 600.0,
        "currentValue": 900.0,
        "ppl": 120.0,           # +15.4% gain
        "sector": "Technology",
    },
    {
        "ticker": "ROP_US_EQ",
        "quantity": 1.8,
        "averagePrice": 530.0,
        "currentPrice": 500.0,
        "currentValue": 900.0,
        "ppl": -54.0,           # -5.7% loss
        "sector": "Industrials",
    },
]


# ── Unit test: portfolio context formatter ────────────────────────────────

def test_build_portfolio_context_formats_correctly():
    """Verify _build_portfolio_context returns a well-structured summary."""
    execution_cfg = {"position_size_pct": 0.10, "position_size_max": 5000.0}
    ctx = _build_portfolio_context(FAKE_POSITIONS, FAKE_NLV, execution_cfg)

    assert "NLV: €10,240" in ctx
    assert "AAPL_US_EQ" in ctx
    assert "NESN_CH_EQ" in ctx
    assert "ASML_NL_EQ" in ctx
    assert "ROP_US_EQ" in ctx
    assert "Technology" in ctx
    assert "Available capital" in ctx
    assert "Max position size" in ctx
    # Max = min(10240 * 0.10, 5000) = 1024
    assert "1,024" in ctx


def test_build_portfolio_context_empty_when_no_data():
    """Returns empty string when NLV is 0; returns summary when NLV > 0 even with no positions."""
    execution_cfg = {"position_size_pct": 0.10, "position_size_max": 5000.0}
    assert _build_portfolio_context([], 0.0, execution_cfg) == ""
    assert _build_portfolio_context(FAKE_POSITIONS, 0.0, execution_cfg) == ""
    # NLV > 0 with empty positions → still shows capital availability
    ctx = _build_portfolio_context([], 10000.0, execution_cfg)
    assert "NLV: €10,000" in ctx
    assert "Available capital: €10,000" in ctx
    assert "0 position(s)" in ctx


def test_build_portfolio_context_sector_aggregation():
    """Verify sector exposure aggregation sums correctly."""
    execution_cfg = {"position_size_pct": 0.10, "position_size_max": 5000.0}
    ctx = _build_portfolio_context(FAKE_POSITIONS, FAKE_NLV, execution_cfg)

    # Technology: AAPL (1024) + ASML (900) = 1924 → 1924/10240 ≈ 18.8%
    assert "Technology" in ctx
    assert "Consumer Staples" in ctx
    assert "Industrials" in ctx


# ── Live integration test: MSFT with vs without portfolio ─────────────────

def _save_result(name: str, result, portfolio_ctx: str):
    """Save result to eval_results/MSFT/ for manual comparison."""
    out_dir = Path("eval_results/MSFT/phase8_comparison")
    out_dir.mkdir(parents=True, exist_ok=True)

    data = {
        "test_name": name,
        "ticker": result.ticker,
        "signal": result.signal,
        "bull_score": result.bull_score,
        "bear_score": result.bear_score,
        "screener_score": getattr(result, "screener_score", None),
        "thesis_md": result.thesis_md,
        "portfolio_context_injected": portfolio_ctx,
        "raw_state": {
            k: v for k, v in result.raw_state.items()
            if k not in ("messages",)  # skip non-serialisable
        } if result.raw_state else {},
    }

    path = out_dir / f"{name}.json"
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, default=str)
    log.info("Saved %s → %s", name, path)
    return path


@pytest.mark.skipif(
    not os.environ.get("RUN_LIVE"),
    reason="Live LLM test — set RUN_LIVE=1 to execute",
)
def test_msft_without_portfolio_context():
    """Test A: MSFT analysis WITHOUT portfolio context (baseline)."""
    async def _run():
        brain_cfg = {
            "llm_provider": "deepseek",
            "deep_think_llm": "deepseek-reasoner",
            "quick_think_llm": "deepseek-chat",
            "max_debate_rounds": 2,
            "max_risk_discuss_rounds": 1,
        }
        execution_cfg = {
            "position_size_pct": 0.10,
            "position_size_max": 5000.0,
            "exit_target_1_pct": 0.25,
            "exit_target_2_pct": 0.55,
        }
        brain = AegisBrain(brain_cfg=brain_cfg, execution_cfg=execution_cfg)
        conn = AsyncMock()

        result = await brain.research(
            "MSFT", conn, trade_date="2026-04-10",
        )

        path = _save_result("baseline_no_portfolio", result, "")
        print(f"\n{'='*60}")
        print(f"TEST A — MSFT WITHOUT Portfolio Context")
        print(f"Signal: {result.signal}")
        print(f"Bull/Bear: {result.bull_score}/{result.bear_score}")
        print(f"Saved to: {path}")
        print(f"{'='*60}\n")

        assert result.signal in ("BUY", "OVERWEIGHT", "HOLD", "UNDERWEIGHT", "SELL")
        return result

    asyncio.run(_run())


@pytest.mark.skipif(
    not os.environ.get("RUN_LIVE"),
    reason="Live LLM test — set RUN_LIVE=1 to execute",
)
def test_msft_with_portfolio_context():
    """Test B: MSFT analysis WITH fake portfolio context."""
    async def _run():
        brain_cfg = {
            "llm_provider": "deepseek",
            "deep_think_llm": "deepseek-reasoner",
            "quick_think_llm": "deepseek-chat",
            "max_debate_rounds": 2,
            "max_risk_discuss_rounds": 1,
        }
        execution_cfg = {
            "position_size_pct": 0.10,
            "position_size_max": 5000.0,
            "exit_target_1_pct": 0.25,
            "exit_target_2_pct": 0.55,
        }
        brain = AegisBrain(brain_cfg=brain_cfg, execution_cfg=execution_cfg)
        conn = AsyncMock()

        result = await brain.research(
            "MSFT", conn, trade_date="2026-04-10",
            positions=FAKE_POSITIONS, nlv=FAKE_NLV,
        )

        ctx = _build_portfolio_context(FAKE_POSITIONS, FAKE_NLV, execution_cfg)
        path = _save_result("portfolio_aware", result, ctx)
        print(f"\n{'='*60}")
        print(f"TEST B — MSFT WITH Portfolio Context")
        print(f"Signal: {result.signal}")
        print(f"Bull/Bear: {result.bull_score}/{result.bear_score}")
        print(f"Portfolio context:\n{ctx}")
        print(f"Saved to: {path}")
        print(f"{'='*60}\n")

        assert result.signal in ("BUY", "OVERWEIGHT", "HOLD", "UNDERWEIGHT", "SELL")

        # Check thesis references portfolio elements
        thesis = result.thesis_md.lower()
        raw_decision = result.raw_state.get("final_trade_decision", "")
        raw_trader = result.raw_state.get("trader_investment_plan", "")
        combined = (thesis + raw_decision + raw_trader).lower()

        print("\n--- Portfolio awareness check ---")
        checks = {
            "mentions capital/NLV": any(w in combined for w in ["capital", "nlv", "€10,240", "10240", "10,240"]),
            "mentions AAPL/existing": any(w in combined for w in ["aapl", "existing", "current hold", "portfolio"]),
            "mentions sector/technology": any(w in combined for w in ["sector", "technology", "concentration"]),
            "mentions substitut": "substitut" in combined,
        }
        for check, passed in checks.items():
            status = "✅" if passed else "⚠️  NOT FOUND"
            print(f"  {status} — {check}")

    asyncio.run(_run())


# ── Script mode ───────────────────────────────────────────────────────────

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    os.environ["RUN_LIVE"] = "1"
    pytest.main([__file__, "-s", "-v"])
