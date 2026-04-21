"""
aegis/price_cache.py — Shared yfinance OHLCV cache

Provides a single source of truth for daily price data used by:
  - brain.py       (_compute_price_context — 1y + 5y data)
  - var_gate.py    (_download_returns — 1y data)

The screener writes ``data/daily_ohlcv_cache.parquet`` independently via its
own ``_load_daily_cache()`` method.  This module **reads** that same file and
delta-updates it only for tickers/days not already present — avoiding
redundant yfinance API calls.

Cache files:
  data/daily_ohlcv_cache.parquet  — MultiIndex (ticker → OHLCV), ~1 year
  data/brain_5y_cache.parquet     — MultiIndex (ticker → Close), ~5 years

Thread safety is ensured via a module-level ``threading.Lock`` because the
screener and brain/var_gate run as thread-pool executors inside the same
asyncio process.
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

import numpy as np
import pandas as pd
import yfinance as yf

logger = logging.getLogger("aegis.price_cache")

# ─── Paths ────────────────────────────────────────────────────────────────────
_CACHE_DIR = Path("data")
DAILY_CACHE_PATH = _CACHE_DIR / "daily_ohlcv_cache.parquet"
FIVEYEAR_CACHE_PATH = _CACHE_DIR / "brain_5y_cache.parquet"

# ─── Thread safety ────────────────────────────────────────────────────────────
_lock = threading.Lock()

# ─── Rate-limit sleep (mirrors screener) ──────────────────────────────────────
_RATE_LIMIT_SLEEP_S = 90


# ─────────────────────────────────────────────────────────────────────────────
# Internal download helpers
# ─────────────────────────────────────────────────────────────────────────────

def _yf_download(
    tickers: list[str],
    period: str | None = None,
    start: str | None = None,
    end: str | None = None,
) -> pd.DataFrame:
    """
    Thin wrapper around ``yf.download`` that normalises single-ticker output
    into a MultiIndex DataFrame consistent with multi-ticker output.
    """
    kwargs: dict = dict(
        group_by="ticker",
        threads=False,
        progress=False,
        auto_adjust=True,
        actions=False,
    )
    if period:
        kwargs["period"] = period
    if start:
        kwargs["start"] = start
    if end:
        kwargs["end"] = end

    data = yf.download(tickers, **kwargs)

    if data is None or data.empty:
        return pd.DataFrame()

    # Single-ticker: yfinance returns flat columns — normalise to MultiIndex
    if len(tickers) == 1 and not hasattr(data.columns, "levels"):
        data.columns = pd.MultiIndex.from_product([[tickers[0]], data.columns])

    return data


def _download_chunked(
    tickers: list[str],
    period: str,
    chunk_size: int = 150,
) -> pd.DataFrame:
    """Download OHLCV in chunks with basic retry/backoff."""
    frames: list[pd.DataFrame] = []

    for i in range(0, len(tickers), chunk_size):
        chunk = tickers[i : i + chunk_size]
        for attempt in range(3):
            try:
                data = _yf_download(chunk, period=period)
                if not data.empty:
                    frames.append(data)
                break
            except Exception:
                if attempt < 2:
                    time.sleep(5 * (2 ** attempt))
                else:
                    logger.warning(
                        "price_cache: chunk %d–%d failed after 3 attempts",
                        i, i + len(chunk), exc_info=True,
                    )

        if i + chunk_size < len(tickers):
            time.sleep(2)

    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, axis=1)


# ─────────────────────────────────────────────────────────────────────────────
# Public API — Daily cache (1y)
# ─────────────────────────────────────────────────────────────────────────────

def read_daily_cache(
    tickers: list[str],
    min_days: int = 252,
) -> pd.DataFrame:
    """
    Read daily OHLCV data for *tickers* from the shared parquet cache.

    Delta-update rules (same as screener):
      - Tickers already cached and up-to-date → pure read (no API call).
      - Tickers cached but stale ≤ 5 days → delta download + merge.
      - Tickers cached but stale > 5 days → full 1y re-download.
      - Tickers not in cache → full 1y download and append to cache.

    Returns a MultiIndex DataFrame: (ticker → OHLCV columns), date-indexed.
    Only the requested *tickers* are returned, but the full cache is preserved
    on disk for other consumers.
    """
    if not tickers:
        return pd.DataFrame()

    with _lock:
        return _read_daily_cache_locked(tickers)


def _read_daily_cache_locked(tickers: list[str]) -> pd.DataFrame:
    """Inner implementation — must be called under ``_lock``."""
    _CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cached_df: pd.DataFrame | None = None

    if DAILY_CACHE_PATH.exists():
        try:
            cached_df = pd.read_parquet(DAILY_CACHE_PATH)
            logger.info(
                "price_cache: daily cache loaded (%d rows, %d tickers)",
                len(cached_df),
                len(cached_df.columns.get_level_values(0).unique())
                if hasattr(cached_df.columns, "levels") else 0,
            )
        except Exception:
            logger.warning("price_cache: daily cache corrupted — will re-download")
            cached_df = None

    today = pd.Timestamp.today().normalize()

    # Classify tickers into: already-fresh, delta-needed, new
    if cached_df is not None and hasattr(cached_df.columns, "levels"):
        cached_tickers = set(cached_df.columns.get_level_values(0).unique())
        new_tickers = [t for t in tickers if t not in cached_tickers]

        last_cached_date = cached_df.index.max()
        days_missing = (today - pd.Timestamp(last_cached_date).normalize()).days

        if days_missing <= 0:
            # Cache is fresh — return requested tickers (if present)
            logger.info("price_cache: daily cache is up-to-date — no download needed")
            available = [t for t in tickers if t in cached_tickers]
            if new_tickers:
                # Need to download new tickers and add them
                pass
            else:
                return cached_df[available] if available else pd.DataFrame()

        delta_tickers = [t for t in tickers if t in cached_tickers]
    else:
        new_tickers = tickers
        delta_tickers = []
        days_missing = 999
        cached_df = None

    frames: list[pd.DataFrame] = []
    updated = False

    # Download full 1y for new tickers
    if new_tickers:
        logger.info(
            "price_cache: downloading 1y data for %d new tickers",
            len(new_tickers),
        )
        new_data = _download_chunked(new_tickers, period="1y")
        if not new_data.empty:
            frames.append(new_data)
            updated = True

    # Delta-update or full re-download for existing tickers
    if delta_tickers:
        if days_missing <= 0:
            # Fresh — reuse as-is
            frames.append(cached_df[delta_tickers])
        elif days_missing <= 5:
            logger.info(
                "price_cache: delta-updating %d cached tickers (%d days missing)",
                len(delta_tickers), days_missing,
            )
            delta_data = _download_chunked(delta_tickers, period="5d")
            if not delta_data.empty:
                old = cached_df[delta_tickers]
                merged = pd.concat([old, delta_data])
                merged = merged[~merged.index.duplicated(keep="last")]
                merged.sort_index(inplace=True)
                cutoff = today - pd.Timedelta(days=370)
                merged = merged[merged.index >= cutoff]
                frames.append(merged)
                updated = True
            else:
                frames.append(cached_df[delta_tickers])
        else:
            logger.info(
                "price_cache: cache %d days stale for %d tickers — full re-download",
                days_missing, len(delta_tickers),
            )
            refreshed = _download_chunked(delta_tickers, period="1y")
            if not refreshed.empty:
                frames.append(refreshed)
                updated = True
            else:
                frames.append(cached_df[delta_tickers])

    if not frames:
        return pd.DataFrame()

    result = pd.concat(frames, axis=1)
    result = result.loc[:, ~result.columns.duplicated()]

    # Merge with full cache (preserve tickers not in our request)
    if updated:
        if cached_df is not None:
            # Keep non-requested tickers from old cache
            old_tickers = set(cached_df.columns.get_level_values(0).unique()) if hasattr(cached_df.columns, "levels") else set()
            requested = set(tickers)
            keep_tickers = old_tickers - requested
            if keep_tickers:
                keep = [t for t in keep_tickers if t in cached_df.columns.get_level_values(0)]
                if keep:
                    full = pd.concat([cached_df[keep], result], axis=1)
                    full = full.loc[:, ~full.columns.duplicated()]
                    result_to_save = full
                else:
                    result_to_save = result
            else:
                result_to_save = result
        else:
            result_to_save = result

        try:
            result_to_save.to_parquet(DAILY_CACHE_PATH)
            n_saved = (
                len(result_to_save.columns.get_level_values(0).unique())
                if hasattr(result_to_save.columns, "levels") else 0
            )
            logger.info("price_cache: daily cache saved (%d rows, %d tickers)",
                        len(result_to_save), n_saved)
        except Exception:
            logger.warning("price_cache: failed to save daily cache", exc_info=True)

    # Return only the requested tickers
    available = [t for t in tickers if t in result.columns.get_level_values(0)] if hasattr(result.columns, "levels") else []
    return result[available] if available else pd.DataFrame()


# ─────────────────────────────────────────────────────────────────────────────
# Public API — 5-year cache (Close only)
# ─────────────────────────────────────────────────────────────────────────────

def read_5y_cache(ticker: str) -> pd.Series | None:
    """
    Read 5-year daily Close for a single *ticker* from the 5y cache.

    Delta-update rules:
      - Ticker cached and up-to-date today → pure read.
      - Ticker cached but stale ≤ 5 days → delta download + merge.
      - Ticker cached but stale > 5 days → full 5y re-download.
      - Ticker not in cache → full 5y download and cache.

    Returns a pd.Series of Close prices, or None on failure.
    """
    with _lock:
        return _read_5y_cache_locked(ticker)


def _read_5y_cache_locked(ticker: str) -> pd.Series | None:
    """Inner implementation — must be called under ``_lock``."""
    _CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cached_df: pd.DataFrame | None = None

    if FIVEYEAR_CACHE_PATH.exists():
        try:
            cached_df = pd.read_parquet(FIVEYEAR_CACHE_PATH)
        except Exception:
            logger.warning("price_cache: 5y cache corrupted — will re-download")
            cached_df = None

    today = pd.Timestamp.today().normalize()

    # Check if ticker is in cache and fresh
    if cached_df is not None and hasattr(cached_df.columns, "levels"):
        cached_tickers = set(cached_df.columns.get_level_values(0).unique())
        if ticker in cached_tickers:
            last_date = cached_df.index.max()
            days_missing = (today - pd.Timestamp(last_date).normalize()).days

            if days_missing <= 0:
                logger.info("price_cache: 5y cache hit for %s", ticker)
                try:
                    return cached_df[ticker]["Close"].dropna()
                except (KeyError, TypeError):
                    pass  # fall through to download

            elif days_missing <= 5:
                logger.info("price_cache: 5y delta-update for %s (%d days)", ticker, days_missing)
                delta = _yf_download([ticker], period="5d")
                if not delta.empty:
                    old = cached_df[[ticker]]
                    merged = pd.concat([old, delta])
                    merged = merged[~merged.index.duplicated(keep="last")]
                    merged.sort_index(inplace=True)
                    # Trim to 5 years
                    cutoff = today - pd.Timedelta(days=5 * 370)
                    merged = merged[merged.index >= cutoff]
                    # Update cache
                    other_tickers = [t for t in cached_tickers if t != ticker]
                    if other_tickers:
                        full = pd.concat([cached_df[other_tickers], merged], axis=1)
                    else:
                        full = merged
                    full = full.loc[:, ~full.columns.duplicated()]
                    try:
                        full.to_parquet(FIVEYEAR_CACHE_PATH)
                    except Exception:
                        logger.warning("price_cache: failed to save 5y cache", exc_info=True)
                    try:
                        return merged[ticker]["Close"].dropna()
                    except (KeyError, TypeError):
                        return None
            # else: stale > 5d — fall through to full download
    elif cached_df is not None and not hasattr(cached_df.columns, "levels"):
        # Flat columns — corrupted schema, reset
        cached_df = None

    # Full 5y download for this ticker
    logger.info("price_cache: downloading 5y data for %s", ticker)
    data = _yf_download([ticker], period="5y")
    if data.empty:
        logger.warning("price_cache: no 5y data for %s", ticker)
        return None

    # Merge into existing cache
    if cached_df is not None and hasattr(cached_df.columns, "levels"):
        cached_tickers = set(cached_df.columns.get_level_values(0).unique())
        other_tickers = [t for t in cached_tickers if t != ticker]
        if other_tickers:
            full = pd.concat([cached_df[other_tickers], data], axis=1)
        else:
            full = data
        full = full.loc[:, ~full.columns.duplicated()]
    else:
        full = data

    try:
        full.to_parquet(FIVEYEAR_CACHE_PATH)
        n_saved = (
            len(full.columns.get_level_values(0).unique())
            if hasattr(full.columns, "levels") else 1
        )
        logger.info("price_cache: 5y cache saved (%d rows, %d tickers)",
                    len(full), n_saved)
    except Exception:
        logger.warning("price_cache: failed to save 5y cache", exc_info=True)

    try:
        return data[ticker]["Close"].dropna()
    except (KeyError, TypeError):
        return None
