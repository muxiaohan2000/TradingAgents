"""
aegis/var_gate.py — Proactive 1-day Value-at-Risk pre-trade gate

Computes historical-simulation 1-day VaR at a configurable confidence level
(default 95%) for the current portfolio, with and without a proposed new position.

Architecture:
  - Pure deterministic math (numpy + yfinance). Zero LLM tokens.
  - Called BEFORE order execution in the Telegram approve flow.
  - If adding the proposed position would push portfolio VaR above the
    configured threshold → block the trade and notify via Telegram.

The VaR number is also injected into the Tauric risk debaters' prompt as
read-only context so they can reason about it qualitatively.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Sequence

import numpy as np
import yfinance as yf

from . import price_cache

log = logging.getLogger("aegis.var_gate")

# ── Defaults ──────────────────────────────────────────────────────────────────
_DEFAULT_CONFIDENCE = 0.95
_DEFAULT_LOOKBACK_DAYS = 252  # 1 trading year
_DEFAULT_MAX_1D_VAR_PCT = 0.03  # 3%


@dataclass
class VaRResult:
    """Result of a VaR computation."""

    portfolio_var_pct: float        # current portfolio 1-day VaR as % of NLV
    proposed_var_pct: float         # portfolio VaR *after* adding the new position
    delta_var_pct: float            # proposed - current (marginal contribution)
    threshold_pct: float            # configured max allowed
    breach: bool                    # True if proposed_var_pct > threshold_pct
    detail: str                     # human-readable summary


def _download_returns(
    tickers: list[str],
    lookback_days: int = _DEFAULT_LOOKBACK_DAYS,
) -> dict[str, np.ndarray]:
    """
    Get daily close prices from shared cache and compute log returns.
    Returns {ticker: array_of_daily_log_returns}.
    Blocking call — must be wrapped in run_in_executor.

    Reads from the shared ``daily_ohlcv_cache.parquet`` written by the
    screener.  Only tickers/days missing from the cache trigger a
    yfinance download.  If the cache has zero data for a ticker (e.g.
    very new stock not in the screener universe), falls back to a direct
    yfinance download for that ticker only.
    """
    if not tickers:
        return {}

    # Read from shared cache (delta-updates automatically)
    data = price_cache.read_daily_cache(tickers, min_days=lookback_days)

    returns: dict[str, np.ndarray] = {}

    if data.empty:
        log.warning("VaR: cache returned empty — falling back to direct yfinance")
        return _download_returns_fallback(tickers, lookback_days)

    # Extract Close per ticker
    for tkr in tickers:
        try:
            if hasattr(data.columns, "levels"):
                if tkr in data.columns.get_level_values(0):
                    col = data[tkr]["Close"].dropna().values.astype(float)
                else:
                    # Ticker not in cache — individual fallback
                    col = _single_ticker_fallback(tkr, lookback_days)
                    if col is None:
                        continue
            else:
                continue

            if len(col) > 1:
                log_ret = np.diff(np.log(col))
                returns[tkr] = log_ret[-lookback_days:]
        except (KeyError, IndexError, TypeError):
            continue

    return returns


def _single_ticker_fallback(
    ticker: str,
    lookback_days: int,
) -> np.ndarray | None:
    """Direct yfinance download for a single ticker not in cache."""
    log.info("VaR: cache miss for %s — direct yfinance fallback", ticker)
    calendar_days = int(lookback_days * 1.6) + 30
    try:
        data = yf.download(
            ticker, period=f"{calendar_days}d",
            auto_adjust=True, progress=False, threads=False,
        )
        if data is None or data.empty:
            return None
        if hasattr(data.columns, "levels"):
            data.columns = data.columns.get_level_values(0)
        return data["Close"].dropna().values.astype(float)
    except Exception:
        log.warning("VaR: fallback download failed for %s", ticker, exc_info=True)
        return None


def _download_returns_fallback(
    tickers: list[str],
    lookback_days: int,
) -> dict[str, np.ndarray]:
    """Full yfinance fallback when cache is completely empty."""
    calendar_days = int(lookback_days * 1.6) + 30
    period_str = f"{calendar_days}d"

    data = yf.download(
        tickers, period=period_str,
        auto_adjust=True, progress=False, threads=True,
    )

    returns: dict[str, np.ndarray] = {}
    if data is None or data.empty:
        return returns

    close_data = data["Close"]
    for tkr in tickers:
        try:
            if hasattr(close_data, "columns"):
                if tkr in close_data.columns:
                    col = close_data[tkr].dropna().values
                elif len(tickers) == 1:
                    col = close_data.iloc[:, 0].dropna().values
                else:
                    continue
            else:
                col = close_data.dropna().values

            if len(col) > 1:
                log_ret = np.diff(np.log(col.astype(float)))
                returns[tkr] = log_ret[-lookback_days:]
        except (KeyError, IndexError):
            continue

    return returns


def _historical_var(
    weights: np.ndarray,
    returns_matrix: np.ndarray,
    confidence: float,
) -> float:
    """
    Historical simulation VaR.

    Args:
        weights: (N,) array of portfolio weights (fraction of NLV).
        returns_matrix: (T, N) matrix of daily log returns.
        confidence: e.g. 0.95 → 95th percentile loss.

    Returns:
        VaR as a positive fraction (e.g. 0.028 = 2.8% daily loss at confidence).
    """
    # Portfolio return for each historical day
    port_returns = returns_matrix @ weights  # (T,)
    # VaR = negative of the (1-confidence) quantile
    var = -float(np.percentile(port_returns, (1 - confidence) * 100))
    return max(var, 0.0)


def _compute_var(
    positions: list[dict],
    nlv: float,
    proposed_ticker: str | None = None,
    proposed_value: float = 0.0,
    confidence: float = _DEFAULT_CONFIDENCE,
    lookback_days: int = _DEFAULT_LOOKBACK_DAYS,
    threshold_pct: float = _DEFAULT_MAX_1D_VAR_PCT,
) -> VaRResult:
    """
    Core VaR computation. Blocking (yfinance + numpy).

    Args:
        positions: list of T212 position dicts with 'ticker' and 'currentValue'.
        nlv: net liquidation value of the portfolio.
        proposed_ticker: ticker to simulate adding.
        proposed_value: dollar value of the proposed position.
        confidence: VaR confidence level (0.95 = 95%).
        lookback_days: historical window for returns.
        threshold_pct: max allowed 1-day VaR as fraction.
    """
    # Build current holdings map: {ticker: market_value}
    holdings: dict[str, float] = {}
    for pos in positions:
        tkr = pos.get("ticker", "")
        val = float(pos.get("currentValue", 0))
        if tkr and val > 0:
            holdings[tkr] = holdings.get(tkr, 0) + val

    # Tickers we need returns for
    all_tickers = list(holdings.keys())
    if proposed_ticker and proposed_ticker not in all_tickers:
        all_tickers.append(proposed_ticker)

    # Handle empty portfolio
    if not all_tickers:
        proposed_var = 0.0
        if proposed_ticker:
            # Solo position: download just that ticker
            rets = _download_returns([proposed_ticker], lookback_days)
            if proposed_ticker in rets:
                r = rets[proposed_ticker]
                proposed_var = -float(np.percentile(r, (1 - confidence) * 100))
                proposed_var = max(proposed_var, 0.0)

        return VaRResult(
            portfolio_var_pct=0.0,
            proposed_var_pct=proposed_var,
            delta_var_pct=proposed_var,
            threshold_pct=threshold_pct,
            breach=proposed_var > threshold_pct,
            detail=f"Empty portfolio. Proposed 1d VaR: {proposed_var:.2%}",
        )

    # Download all returns
    try:
        returns_data = _download_returns(all_tickers, lookback_days)
    except Exception as exc:  # noqa: BLE001
        log.warning("VaR: _download_returns raised %s — allowing trade (fail-open)", exc)
        return VaRResult(
            portfolio_var_pct=0.0,
            proposed_var_pct=0.0,
            delta_var_pct=0.0,
            threshold_pct=threshold_pct,
            breach=False,
            detail="Price data fetch failed — allowing trade (fail-open).",
        )

    # Filter to tickers with valid data
    valid_tickers = [t for t in all_tickers if t in returns_data]
    if not valid_tickers:
        return VaRResult(
            portfolio_var_pct=0.0,
            proposed_var_pct=0.0,
            delta_var_pct=0.0,
            threshold_pct=threshold_pct,
            breach=False,
            detail="Insufficient price data for VaR — allowing trade.",
        )

    # Align return series to same length
    min_len = min(len(returns_data[t]) for t in valid_tickers)
    if min_len < 20:
        return VaRResult(
            portfolio_var_pct=0.0,
            proposed_var_pct=0.0,
            delta_var_pct=0.0,
            threshold_pct=threshold_pct,
            breach=False,
            detail=f"Only {min_len} days of data — insufficient for VaR.",
        )

    returns_matrix = np.column_stack(
        [returns_data[t][-min_len:] for t in valid_tickers]
    )

    # ── Current portfolio VaR ─────────────────────────────────────────────
    current_values = np.array(
        [holdings.get(t, 0.0) for t in valid_tickers]
    )
    total_current = current_values.sum()
    if total_current > 0:
        current_weights = current_values / total_current
        current_var = _historical_var(current_weights, returns_matrix, confidence)
    else:
        current_weights = np.zeros(len(valid_tickers))
        current_var = 0.0

    # ── Proposed portfolio VaR (add position) ─────────────────────────────
    if proposed_ticker and proposed_ticker in valid_tickers:
        proposed_values = current_values.copy()
        idx = valid_tickers.index(proposed_ticker)
        proposed_values[idx] += proposed_value
        total_proposed = proposed_values.sum()
        if total_proposed > 0:
            proposed_weights = proposed_values / total_proposed
            proposed_var = _historical_var(
                proposed_weights, returns_matrix, confidence,
            )
        else:
            proposed_var = current_var
    else:
        proposed_var = current_var

    delta = proposed_var - current_var
    breach = proposed_var > threshold_pct

    detail_parts = [
        f"Current 1d VaR (95%): {current_var:.2%}",
        f"Proposed (with {proposed_ticker}): {proposed_var:.2%}",
        f"Threshold: {threshold_pct:.2%}",
    ]
    if breach:
        detail_parts.append(
            f"⚠️ BREACH: +{delta:.2%} marginal VaR exceeds limit"
        )

    return VaRResult(
        portfolio_var_pct=current_var,
        proposed_var_pct=proposed_var,
        delta_var_pct=delta,
        threshold_pct=threshold_pct,
        breach=breach,
        detail=" | ".join(detail_parts),
    )


# ── Async wrapper ─────────────────────────────────────────────────────────────

async def check_var(
    positions: list[dict],
    nlv: float,
    proposed_ticker: str,
    proposed_value: float,
    confidence: float = _DEFAULT_CONFIDENCE,
    lookback_days: int = _DEFAULT_LOOKBACK_DAYS,
    threshold_pct: float = _DEFAULT_MAX_1D_VAR_PCT,
) -> VaRResult:
    """
    Async wrapper — runs the blocking VaR computation in a thread executor.
    Safe to call from the Telegram bot or orchestrator event loop.
    """
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(
        None,
        _compute_var,
        positions,
        nlv,
        proposed_ticker,
        proposed_value,
        confidence,
        lookback_days,
        threshold_pct,
    )
