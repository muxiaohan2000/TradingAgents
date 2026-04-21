"""
tests/integration/test_brain_integration.py

Brain integration tests against the REAL LLM pipeline.

⚠️  SLOW — these tests call DeepSeek/Google LLMs and take 3–10 minutes each.
    Run selectively:
       pytest tests/integration/test_brain_integration.py -v -m "integration and slow"

Covers: TC-060, TC-061, TC-062, TC-063, TC-065

Requirements in .env:
    DEEPSEEK_API_KEY   (or GOOGLE_API_KEY, depending on config.yaml brain.llm_provider)
"""

from __future__ import annotations

import asyncio
import os
import pathlib
import sys
import tempfile

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).parents[2]))

from dotenv import load_dotenv
load_dotenv()

import yaml

from aegis.brain import AegisBrain, ResearchResult
from aegis.database import open_db, init_db


# ─────────────────────────────────────────────────────────────────────────────
# Helpers / fixtures
# ─────────────────────────────────────────────────────────────────────────────

def _load_config() -> dict:
    cfg_path = pathlib.Path(__file__).parents[2] / "config.yaml"
    with open(cfg_path) as f:
        return yaml.safe_load(f)


def _has_llm_key() -> bool:
    """Return True if at least one LLM API key is present."""
    return bool(
        os.getenv("DEEPSEEK_API_KEY")
        or os.getenv("OPENAI_API_KEY")
        or os.getenv("GOOGLE_API_KEY")
    )


def _skip_if_no_llm():
    if not _has_llm_key():
        pytest.skip("No LLM API key in .env — skipping brain integration tests")


# ─────────────────────────────────────────────────────────────────────────────
# TC-060 — research("AAPL") produces a structurally valid ResearchResult
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.integration
@pytest.mark.slow
def test_research_aapl_returns_valid_result():
    """TC-060: brain.research('AAPL') returns a ResearchResult with a known signal."""
    _skip_if_no_llm()

    cfg = _load_config()

    async def _run():
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
            db_path = f.name

        import aegis.database as db_module
        original_path = db_module.DB_PATH
        db_module.DB_PATH = db_path

        try:
            conn = await open_db()
            await init_db(conn)
            brain = AegisBrain(
                brain_cfg=cfg["brain"],
                execution_cfg=cfg.get("execution", {}),
            )
            result = await brain.research("AAPL", conn, trade_date="2025-01-15")
            await conn.close()
            return result
        finally:
            db_module.DB_PATH = original_path
            try:
                os.unlink(db_path)
            except OSError:
                pass

    result: ResearchResult = asyncio.run(_run())

    assert isinstance(result, ResearchResult)
    assert result.ticker == "AAPL"
    assert result.signal in (
        "BUY", "OVERWEIGHT", "HOLD", "UNDERWEIGHT", "SELL",
    ), f"Unexpected signal: {result.signal!r}"
    assert isinstance(result.thesis_md, str) and len(result.thesis_md) > 50
    assert result.price_ctx is not None, "Expected PriceContext for AAPL (data should be available)"


# ─────────────────────────────────────────────────────────────────────────────
# TC-061 — bull_score and bear_score are integers 0–10
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.integration
@pytest.mark.slow
def test_bull_bear_scores_are_valid_integers():
    """TC-061: bull_score and bear_score are integers in [0, 10]."""
    _skip_if_no_llm()

    cfg = _load_config()

    async def _run():
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
            db_path = f.name
        import aegis.database as db_module
        db_module.DB_PATH = db_path
        try:
            conn = await open_db()
            await init_db(conn)
            brain = AegisBrain(brain_cfg=cfg["brain"], execution_cfg=cfg.get("execution", {}))
            result = await brain.research("MSFT", conn, trade_date="2025-01-15")
            await conn.close()
            return result
        finally:
            try:
                os.unlink(db_path)
            except OSError:
                pass

    result: ResearchResult = asyncio.run(_run())

    assert isinstance(result.bull_score, int), f"bull_score should be int, got {type(result.bull_score)}"
    assert isinstance(result.bear_score, int), f"bear_score should be int, got {type(result.bear_score)}"
    assert 0 <= result.bull_score <= 10, f"bull_score out of range: {result.bull_score}"
    assert 0 <= result.bear_score <= 10, f"bear_score out of range: {result.bear_score}"


# ─────────────────────────────────────────────────────────────────────────────
# TC-062 — Rationale persisted to rationales table
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.integration
@pytest.mark.slow
def test_rationale_persisted_to_db():
    """TC-062: After research(), rationale row exists in the rationales table."""
    _skip_if_no_llm()

    cfg = _load_config()

    async def _run():
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
            db_path = f.name
        import aegis.database as db_module
        db_module.DB_PATH = db_path
        try:
            conn = await open_db()
            await init_db(conn)
            brain = AegisBrain(brain_cfg=cfg["brain"], execution_cfg=cfg.get("execution", {}))
            await brain.research("NVDA", conn, trade_date="2025-01-15")

            async with conn.execute(
                "SELECT id, ticker, bull_score, bear_score FROM rationales WHERE ticker = ?",
                ("NVDA",),
            ) as cur:
                rows = await cur.fetchall()

            await conn.close()
            return rows
        finally:
            try:
                os.unlink(db_path)
            except OSError:
                pass

    rows = asyncio.run(_run())

    assert len(rows) >= 1, "Expected at least 1 rationale row for NVDA"
    row_id, ticker, bull, bear = rows[0]
    assert ticker == "NVDA"
    assert 0 <= bull <= 10
    assert 0 <= bear <= 10


# ─────────────────────────────────────────────────────────────────────────────
# TC-063 — Invalid ticker → no exception, returns a valid ResearchResult
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.integration
@pytest.mark.slow
def test_invalid_ticker_no_exception():
    """
    TC-063: brain.research('INVALID_BOGUS_XYZ_99') must NOT raise.
    Returns a ResearchResult; price_ctx will be None (no yfinance data).
    signal may be 'HOLD' (pipeline fallback) or whatever the LLM decides.
    """
    _skip_if_no_llm()

    cfg = _load_config()

    async def _run():
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
            db_path = f.name
        import aegis.database as db_module
        db_module.DB_PATH = db_path
        try:
            conn = await open_db()
            await init_db(conn)
            brain = AegisBrain(brain_cfg=cfg["brain"], execution_cfg=cfg.get("execution", {}))
            result = await brain.research("INVALID_BOGUS_XYZ_99", conn, trade_date="2025-01-15")
            await conn.close()
            return result
        finally:
            try:
                os.unlink(db_path)
            except OSError:
                pass

    # Must not raise
    result: ResearchResult = asyncio.run(_run())

    assert isinstance(result, ResearchResult)
    assert result.ticker == "INVALID_BOGUS_XYZ_99"
    # price_ctx should be None — no valid yfinance data for a bogus ticker
    assert result.price_ctx is None, (
        f"Expected price_ctx=None for invalid ticker, got {result.price_ctx}"
    )
    # Signal must be a non-empty string (may be 'HOLD' from error fallback)
    assert isinstance(result.signal, str) and len(result.signal) > 0


# ─────────────────────────────────────────────────────────────────────────────
# TC-065 — Two concurrent research() calls both complete
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.integration
@pytest.mark.slow
def test_two_concurrent_research_calls_complete():
    """TC-065: asyncio.gather on two research() calls both return valid ResearchResults."""
    _skip_if_no_llm()

    cfg = _load_config()

    async def _run():
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
            db_path = f.name
        import aegis.database as db_module
        db_module.DB_PATH = db_path
        try:
            conn = await open_db()
            await init_db(conn)
            brain = AegisBrain(brain_cfg=cfg["brain"], execution_cfg=cfg.get("execution", {}))
            results = await asyncio.gather(
                brain.research("AAPL", conn, trade_date="2025-01-15"),
                brain.research("MSFT", conn, trade_date="2025-01-15"),
            )
            await conn.close()
            return results
        finally:
            try:
                os.unlink(db_path)
            except OSError:
                pass

    results = asyncio.run(_run())

    assert len(results) == 2
    tickers = {r.ticker for r in results}
    assert tickers == {"AAPL", "MSFT"}
    for r in results:
        assert isinstance(r, ResearchResult)
        assert r.signal in ("BUY", "OVERWEIGHT", "HOLD", "UNDERWEIGHT", "SELL")
