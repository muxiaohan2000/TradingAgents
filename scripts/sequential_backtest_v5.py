#!/usr/bin/env python3
"""
scripts/sequential_backtest_v5.py -- Sequential Multi-Period Screener Backtest (3-Portfolio, Clean Stage-1 Random Pool)

Changes vs v4:
  - Root cause fix: v4 random pool contained sub-$1 penny stocks from Stage-1 that
    could have massive catalyst moves (reverse mergers, etc.), causing +100,000%
    outlier returns and distorting the random mean.
  - v5 adds a clean-pool filter: each Stage-1 survivor must have
      (a) price >= RAND_MIN_PRICE (default $1.00) on eval_date
      (b) 20-day avg volume >= min_avg_volume (same 100K as Stage-2 gate 2a)
      This filter is vectorised over all survivors at once for speed.
  - Pool is still capped at 500 clean tickers (seeded by eval_date).

Changes vs v1:
  - Scoring now uses all four Stage-2 gates, not just relative volume.
  - Signals are cross-sectionally min-max normalised per candidate batch
    so they are on a common [0,1] scale before weighting.
  - Signals:
      abs_volume  : log1p(avg_vol_20 / min_avg_volume)   Gate 2a
      rel_volume  : today_vol / avg_vol_20                Gate 2b
      pct_above_sma: (price - SMA) / SMA                  Gate 2c price
      sma_slope   : SMA slope / SMA value (% momentum)    Gate 2c slope
      div_yield   : dividend_yield * 10                   income signal
  - Weights configurable in config.yaml under screener.score_weights.
    All default to 1.0 (equal weights).

Runs the Drop & Pop screener on every trading date starting from --start-date,
then measures forward total returns at 1m, 3m, 6m, 9m, and 12m (if data
available).  Produces a normalised summary aggregating across all eval dates.

Usage:
    python scripts/sequential_backtest.py
    python scripts/sequential_backtest.py --start-date 2025-04-14 --max-results 100
    python scripts/sequential_backtest.py --step 5   # every 5th trading day

Output:
    data/screener_backtest/sequential_summary_<start>_<end>.md
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import talib
import yaml
import yfinance as yf
from scipy import stats

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import math
from dataclasses import dataclass
from aegis.screener import ScreenerResult, _load_universe, _DEFAULT_MIN_AVG_VOLUME


# -- Enhanced candidate dataclass (v2 only — screener.py untouched) --

@dataclass
class EnhancedResult(ScreenerResult):
    """Adds the raw gate signals needed for multi-gate scoring."""
    pct_above_sma: float = 0.0   # (price - SMA) / SMA
    avg_vol_20: float = 0.0      # 20-day average volume (absolute)

logger = logging.getLogger("aegis.sequential_backtest_v5")

OUTPUT_DIR = Path("data/screener_backtest")
CACHE_DIR = OUTPUT_DIR / "bt_cache"
DAILY_OUTPUT_DIR = OUTPUT_DIR / "daily_v5"
FUNDAMENTALS_CACHE_PATH = OUTPUT_DIR / "fundamentals_cache.json"

HOLD_PERIODS = [
    ("1m", 21),
    ("3m", 63),
    ("6m", 126),
    ("9m", 189),
    ("12m", 252),
]


def _load_full_config(path: str = "config.yaml") -> dict:
    with open(path) as f:
        loaded = yaml.safe_load(f) or {}
    return loaded if isinstance(loaded, dict) else {}


# -- Parquet cache --

def _cache_key(tickers: list[str], start: str, end: str) -> str:
    blob = f"{','.join(sorted(tickers))}|{start}|{end}"
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def _load_from_cache(key: str) -> "pd.DataFrame | None":
    path = CACHE_DIR / f"{key}.parquet"
    if path.exists():
        try:
            df = pd.read_parquet(path)
            logger.info("Cache HIT: %s (%d rows)", path.name, len(df))
            return df
        except Exception:
            logger.warning("Cache corrupt: %s", path.name)
    return None


def _save_to_cache(key: str, df: pd.DataFrame) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path = CACHE_DIR / f"{key}.parquet"
    df.to_parquet(path)
    logger.info("Cache SAVE: %s (%d rows, %.1f MB)",
                path.name, len(df), path.stat().st_size / 1_048_576)


# -- OHLCV download --

def download_full_ohlcv(
    tickers: list[str], start: str, end: str, chunk_size: int = 150, 
) -> pd.DataFrame:
    key = _cache_key(tickers, start, end)
    cached = _load_from_cache(key)
    if cached is not None:
        return cached

    logger.info("Downloading OHLCV: %d tickers, %s -> %s", len(tickers), start, end)
    frames: list[pd.DataFrame] = []
    total_chunks = (len(tickers) + chunk_size - 1) // chunk_size
    for i in range(0, len(tickers), chunk_size):
        chunk = tickers[i : i + chunk_size]
        chunk_num = i // chunk_size + 1
        logger.info("  Chunk %d/%d (%d tickers)", chunk_num, total_chunks, len(chunk))
        try:
            data = yf.download(
                chunk, start=start, end=end, group_by="ticker",
                threads=False, progress=False, auto_adjust=True, actions=False,
            )
            if data is not None and not data.empty:
                if len(chunk) == 1:
                    data.columns = pd.MultiIndex.from_product([[chunk[0]], data.columns])
                frames.append(data)
        except Exception:
            logger.warning("  Chunk %d/%d failed", chunk_num, total_chunks, exc_info=True)
        if i + chunk_size < len(tickers):
            time.sleep(2)

    if not frames:
        return pd.DataFrame()
    df = pd.concat(frames, axis=1)
    _save_to_cache(key, df)
    return df


# -- Fundamentals cache --

def _load_fundamentals_cache() -> dict[str, dict]:
    if FUNDAMENTALS_CACHE_PATH.exists():
        try:
            with open(FUNDAMENTALS_CACHE_PATH) as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def _save_fundamentals_cache(cache: dict[str, dict]) -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    with open(FUNDAMENTALS_CACHE_PATH, "w") as f:
        json.dump(cache, f, indent=1)
    logger.info("Fundamentals cache saved: %d tickers", len(cache))


def fetch_fundamentals(tickers: set[str]) -> dict[str, dict]:
    cache = _load_fundamentals_cache()
    needed = sorted(tickers - set(cache.keys()))
    if not needed:
        logger.info("Fundamentals: all %d tickers cached", len(tickers))
        return cache

    logger.info("Fetching fundamentals for %d new tickers (cached: %d)",
                len(needed), len(cache))
    for i, ticker in enumerate(needed):
        if (i + 1) % 100 == 0:
            logger.info("  Fundamentals: %d/%d done", i + 1, len(needed))
            _save_fundamentals_cache(cache)
        try:
            t = yf.Ticker(ticker)
            fi = t.fast_info
            mc = getattr(fi, "market_cap", None)
            dy = 0.0
            if mc and mc > 0:
                try:
                    info = t.info
                    raw_dy = info.get("dividendYield")
                    if raw_dy is not None:
                        dy = float(raw_dy)
                        if dy > 1.0:
                            dy /= 100.0
                except Exception:
                    pass
            cache[ticker] = {"market_cap": mc, "dividend_yield": dy}
        except Exception:
            cache[ticker] = {"market_cap": None, "dividend_yield": 0.0}
        time.sleep(0.25)

    _save_fundamentals_cache(cache)
    return cache


# -- Stage 1+2 --

def _run_stages_12(
    eval_date: pd.Timestamp,
    full_data: pd.DataFrame,
    tickers: list[str],
    cfg: dict,
) -> "tuple[list[ScreenerResult], list[str]]":
    drop_min = cfg["drop_from_high_min_pct"]
    drop_max = cfg["drop_from_high_max_pct"]
    pop_sma = cfg["pop_sma_period"]
    pop_slope = cfg["pop_slope_lookback"]
    min_rel_vol = cfg["min_relative_volume"]
    min_avg_vol = cfg["min_avg_volume"]

    dt_str = str(eval_date.date())
    start_1y = eval_date - pd.DateOffset(days=365)
    data_1y = full_data.loc[str(start_1y.date()):dt_str]
    start_3mo = eval_date - pd.DateOffset(days=95)
    data_3mo = full_data.loc[str(start_3mo.date()):dt_str]

    if data_1y.empty or data_3mo.empty:
        return [], []

    # Stage 1: Drop filter
    drop_survivors: list[str] = []
    for t in tickers:
        try:
            close = data_1y[t]["Close"].dropna().values.astype(np.float64)
            if len(close) < 20:
                continue
            high_52w = np.max(close)
            if high_52w <= 0:
                continue
            drop_pct = (high_52w - close[-1]) / high_52w
            if drop_min <= drop_pct <= drop_max:
                drop_survivors.append(t)
        except (KeyError, TypeError, IndexError):
            continue

    if not drop_survivors:
        return [], []

    # Stage 2: Pop (SMA trend + volume)
    min_len = pop_sma + pop_slope
    candidates: list[ScreenerResult] = []

    for t in drop_survivors:
        try:
            df = data_3mo[t].dropna(subset=["Close"])
        except (KeyError, TypeError):
            continue

        close = df["Close"].values.astype(np.float64)
        volume = df["Volume"].values.astype(np.float64)
        if len(close) < min_len:
            continue

        last_close = float(close[-1])
        sma = talib.SMA(close, timeperiod=pop_sma)
        sma_now = sma[-1]
        sma_prev = sma[-(1 + pop_slope)]

        if np.isnan(sma_now) or np.isnan(sma_prev):
            continue
        if last_close <= sma_now:
            continue
        sma_slope = sma_now - sma_prev
        if sma_slope <= 0:
            continue

        rel_vol = 0.0
        avg_vol = 0.0
        valid_vol = volume[np.isfinite(volume)]
        if len(valid_vol) >= 20 and not np.all(valid_vol[-20:] == 0):
            avg_vol = float(np.mean(valid_vol[-20:]))
            if avg_vol < min_avg_vol:
                continue
            rel_vol = float(valid_vol[-1]) / avg_vol if avg_vol > 0 else 0
            if rel_vol < min_rel_vol:
                continue

        try:
            d1y_close = data_1y[t]["Close"].dropna().values.astype(np.float64)
            high_52w = np.max(d1y_close)
            drop_pct = (high_52w - last_close) / high_52w if high_52w > 0 else 0
        except (KeyError, TypeError):
            drop_pct = 0.0

        pct_above = (last_close - float(sma_now)) / float(sma_now) if sma_now > 0 else 0.0
        candidates.append(EnhancedResult(
            ticker=t, name=t, price=round(last_close, 2), market_cap=0,
            relative_volume=round(rel_vol, 2),
            drop_from_high_pct=round(drop_pct, 4),
            sma_value=round(float(sma_now), 2),
            sma_slope=round(float(sma_slope), 4),
            dividend_yield=0.0,
            pct_above_sma=round(pct_above, 6),
            avg_vol_20=round(avg_vol, 0),
        ))

    return candidates, drop_survivors


# -- Stage 3 --

def _apply_stage3(
    candidates: list[ScreenerResult],
    fundamentals: dict[str, dict],
    cfg: dict,
) -> list[ScreenerResult]:
    min_market_cap = cfg["min_market_cap_usd"]
    max_div_yield = cfg["max_div_yield_pct"]
    max_results = cfg["max_results"]

    filtered: list[ScreenerResult] = []
    for c in candidates:
        fdata = fundamentals.get(c.ticker, {})
        mc = fdata.get("market_cap")
        dy = fdata.get("dividend_yield", 0.0)
        if mc is None or mc < min_market_cap:
            continue
        if dy > max_div_yield:
            continue
        c.market_cap = mc
        c.dividend_yield = round(dy, 4)
        filtered.append(c)

    _score_candidates(filtered, cfg.get("score_weights", {}), cfg.get("min_avg_volume", _DEFAULT_MIN_AVG_VOLUME))
    filtered.sort(key=lambda c: c.rank_score, reverse=True)
    return filtered[:max_results]


# -- Multi-gate scoring --

def _norm(vals: list[float]) -> list[float]:
    """Min-max normalise a list to [0, 1]. If all values identical, return 0.5."""
    mn, mx = min(vals), max(vals)
    if mx == mn:
        return [0.5] * len(vals)
    return [(v - mn) / (mx - mn) for v in vals]


def _score_candidates(
    candidates: list[ScreenerResult],
    weights: dict[str, float],
    min_avg_volume: float,
) -> None:
    """
    Compute rank_score in-place using all four Stage-2 gate signals.

    Signals (all normalised to [0,1] cross-sectionally):
      abs_volume   Gate 2a: log1p(avg_vol_20 / min_avg_volume)
      rel_volume   Gate 2b: relative volume ratio
      pct_above_sma Gate 2c: (price - SMA) / SMA
      sma_slope    Gate 2c: SMA slope / SMA value (% momentum)
      div_yield    Income:  dividend_yield * 10
    """
    if not candidates:
        return

    def _sig_abs_vol(c: ScreenerResult) -> float:
        vol = getattr(c, "avg_vol_20", 0.0)
        return math.log1p(vol / max(min_avg_volume, 1))

    def _sig_pct_above(c: ScreenerResult) -> float:
        return getattr(c, "pct_above_sma", 0.0)

    def _sig_slope(c: ScreenerResult) -> float:
        return c.sma_slope / c.sma_value if c.sma_value > 0 else 0.0

    raw_2a    = [_sig_abs_vol(c)   for c in candidates]
    raw_2b    = [c.relative_volume  for c in candidates]
    raw_2c_p  = [_sig_pct_above(c) for c in candidates]
    raw_2c_s  = [_sig_slope(c)     for c in candidates]
    raw_div   = [c.dividend_yield * 10 for c in candidates]

    n_2a, n_2b, n_2c_p, n_2c_s, n_div = (
        _norm(raw_2a), _norm(raw_2b), _norm(raw_2c_p),
        _norm(raw_2c_s), _norm(raw_div),
    )

    w_2a  = weights.get("abs_volume",    1.0)
    w_2b  = weights.get("rel_volume",    1.0)
    w_2cp = weights.get("pct_above_sma", 1.0)
    w_2cs = weights.get("sma_slope",     1.0)
    w_div = weights.get("div_yield",     1.0)

    for i, c in enumerate(candidates):
        c.rank_score = round(
            w_2a  * n_2a[i]
            + w_2b  * n_2b[i]
            + w_2cp * n_2c_p[i]
            + w_2cs * n_2c_s[i]
            + w_div * n_div[i],
            4,
        )


# -- Random portfolio helpers --

def _get_valid_tickers_on_date(
    eval_date: pd.Timestamp,
    full_data: pd.DataFrame,
) -> list[str]:
    """Return all tickers with a valid (non-NaN, positive) Close on eval_date."""
    dt_str = str(eval_date.date())
    try:
        row = full_data.loc[dt_str]
        if isinstance(row.index, pd.MultiIndex):
            close_row = row.xs("Close", level=1)
            return close_row[close_row.notna() & (close_row > 0)].index.tolist()
    except (KeyError, TypeError):
        pass
    return []


def _compute_ew_return_simple(
    tickers: list[str],
    eval_date: pd.Timestamp,
    full_data: pd.DataFrame,
    hold_days: int,
    rf_annual: float,
) -> "dict | None":
    """Equal-weighted forward return for an arbitrary ticker list (random baseline)."""
    forward = full_data.loc[str(eval_date.date()):]
    closes: dict[str, pd.Series] = {}
    for t in tickers:
        try:
            closes[t] = forward[t]["Close"]
        except (KeyError, TypeError):
            continue
    if not closes:
        return None
    fp = pd.DataFrame(closes).dropna(how="all")
    if len(fp) < hold_days + 1:
        return None
    fp_slice = fp.iloc[:hold_days + 1]
    entry_prices = fp_slice.iloc[0]

    ticker_returns: dict[str, float] = {}
    for t in fp_slice.columns:
        entry = entry_prices.get(t)
        ts = fp_slice[t].dropna()
        if len(ts) < 2 or pd.isna(entry) or entry <= 0:
            ticker_returns[t] = np.nan
            continue
        if ts.nunique() <= 1:
            ticker_returns[t] = np.nan
            continue
        ticker_returns[t] = (float(ts.iloc[-1]) - float(entry)) / float(entry)

    active = [t for t in fp_slice.columns if not np.isnan(ticker_returns.get(t, np.nan))]
    if not active:
        return None

    n_active = len(active)
    daily_ret = fp_slice.pct_change().iloc[1:]
    ew = pd.Series({t: 1.0 / n_active for t in active})
    port = daily_ret[active].mul(ew, axis=1).sum(axis=1)
    total = float((1 + port).prod() - 1) * 100

    actual_days = len(fp_slice) - 1
    trading_days = 252
    rf_daily = (1 + rf_annual) ** (1 / trading_days) - 1

    if actual_days >= 21:
        exc = port - rf_daily
        sharpe = (
            float(exc.mean() / exc.std() * np.sqrt(trading_days))
            if exc.std() > 0 else 0.0
        )
    else:
        sharpe = None

    return {
        "rand_return": total,
        "rand_sharpe": sharpe,
        "rand_ticker_returns": ticker_returns,   # ticker -> fractional return (or nan)
        "rand_entry_prices": {t: float(entry_prices[t]) for t in fp_slice.columns if pd.notna(entry_prices.get(t))},
    }


# -- Forward returns --

def _compute_period_returns(
    fp: pd.DataFrame, scores: dict[str, float], rf_annual: float,
) -> "dict | None":
    if len(fp) < 5:
        return None

    entry_prices = fp.iloc[0]
    daily_ret = fp.pct_change().iloc[1:]

    available = list(daily_ret.columns)
    n = len(available)
    if n == 0:
        return None

    total_score = sum(scores.get(t, 0) for t in available)
    if total_score <= 0:
        return None

    # Fix 8: Use last *available* price per ticker (handles NaN gaps from
    # holidays / trading suspensions — avoids JD.L-style N/A-at-6m-but-valid-at-9m).
    # Fix 4: Mark tickers with zero-variance close series as NaN (stale OTC quotes).
    ticker_returns: dict[str, float] = {}
    for t in available:
        entry = entry_prices.get(t)
        ts = fp[t].dropna()
        if len(ts) < 2 or pd.isna(entry) or entry <= 0:
            ticker_returns[t] = np.nan
            continue
        exit_p = float(ts.iloc[-1])
        # Stale price check: if all prices in the window are identical, mark N/A
        if ts.nunique() <= 1:
            ticker_returns[t] = np.nan
            continue
        ticker_returns[t] = (exit_p - entry) / entry

    # Exclude stale/NaN tickers from portfolio weighting
    active_tickers = [t for t in available if not np.isnan(ticker_returns.get(t, np.nan))]
    n_active = len(active_tickers)
    if n_active == 0:
        return None

    active_score = sum(scores.get(t, 0) for t in active_tickers)
    if active_score <= 0:
        return None

    # Score-weighted
    sw = pd.Series({t: scores.get(t, 0) / active_score for t in active_tickers})
    sw = sw[sw > 0]
    common_sw = sw.index.intersection(daily_ret.columns)
    if len(common_sw) == 0:
        return None
    sw_norm = sw[common_sw] / sw[common_sw].sum()
    port_sw = daily_ret[common_sw].mul(sw_norm, axis=1).sum(axis=1)
    sw_total = float((1 + port_sw).prod() - 1) * 100

    # Equal-weighted
    ew = pd.Series({t: 1.0 / n_active for t in active_tickers})
    common_ew = ew.index.intersection(daily_ret.columns)
    ew_norm = ew[common_ew] / ew[common_ew].sum()
    port_ew = daily_ret[common_ew].mul(ew_norm, axis=1).sum(axis=1)
    ew_total = float((1 + port_ew).prod() - 1) * 100

    # Sharpe — Fix 6: only compute when >= 21 daily returns (1 month)
    trading_days = 252
    rf_daily = (1 + rf_annual) ** (1 / trading_days) - 1
    actual_days = len(fp) - 1

    if actual_days >= 21:
        exc_sw = port_sw - rf_daily
        sharpe_sw = (
            exc_sw.mean() / exc_sw.std() * np.sqrt(trading_days)
            if exc_sw.std() > 0 else 0.0
        )
        exc_ew = port_ew - rf_daily
        sharpe_ew = (
            exc_ew.mean() / exc_ew.std() * np.sqrt(trading_days)
            if exc_ew.std() > 0 else 0.0
        )
    else:
        sharpe_sw = None  # type: ignore[assignment]
        sharpe_ew = None  # type: ignore[assignment]

    # IC
    pairs = [
        (scores[t], ticker_returns[t])
        for t in ticker_returns
        if t in scores and not np.isnan(ticker_returns[t])
    ]
    if len(pairs) >= 5:
        s_vals, r_vals = zip(*pairs)
        ic, ic_p = stats.spearmanr(s_vals, r_vals)
        ic, ic_p = float(ic), float(ic_p)
    else:
        ic, ic_p = float("nan"), float("nan")

    end_date = fp.index[-1].date() if hasattr(fp.index[-1], "date") else fp.index[-1]

    return {
        "actual_days": actual_days,
        "end_date": str(end_date),
        "sw_return": sw_total,
        "ew_return": ew_total,
        "sw_sharpe": sharpe_sw,
        "ew_sharpe": sharpe_ew,
        "ic": ic,
        "ic_p": ic_p,
        "ticker_returns": ticker_returns,  # ticker -> total return float (or nan)
    }


_STAGE1_RAND_POOL_CAP = 500  # max Stage-1 tickers used as the random pool
_RAND_MIN_PRICE = 1.00        # penny-stock floor: entry price must be >= $1.00


def _build_clean_rand_pool(
    eval_date: pd.Timestamp,
    stage1_survivors: list[str],
    full_data: pd.DataFrame,
    min_price: float,
    min_avg_vol: float,
) -> list[str]:
    """Filter Stage-1 survivors by price >= min_price AND avg_vol_20 >= min_avg_vol.

    Uses vectorised xs() slices for speed — called once per eval_date.
    """
    dt_str = str(eval_date.date())
    # 30 calendar days back gives >= 20 trading days in almost all markets
    start_20 = (eval_date - pd.DateOffset(days=30)).strftime("%Y-%m-%d")

    try:
        close_row = full_data.loc[dt_str].xs("Close", level=1)
        vol_slice = full_data.loc[start_20:dt_str].xs("Volume", level=1, axis=1)
        avg_vol = vol_slice.iloc[-20:].mean()   # ticker → mean volume over last 20 rows
    except (KeyError, TypeError):
        return []

    survivors_set = set(stage1_survivors)
    clean: list[str] = []
    for t in stage1_survivors:
        if t not in survivors_set:
            continue
        price = close_row.get(t, np.nan)
        if pd.isna(price) or price < min_price:
            continue
        vol = avg_vol.get(t, np.nan)
        if pd.isna(vol) or vol < min_avg_vol:
            continue
        clean.append(t)
    return clean


def _compute_all_periods(
    candidates: list[ScreenerResult],
    eval_date: pd.Timestamp,
    full_data: pd.DataFrame,
    rf_annual: float,
    stage1_survivors: "list[str] | None" = None,
) -> "dict | None":
    tickers = [c.ticker for c in candidates]
    scores = {c.ticker: c.rank_score for c in candidates}

    forward = full_data.loc[str(eval_date.date()):]
    closes: dict[str, pd.Series] = {}
    for t in tickers:
        try:
            closes[t] = forward[t]["Close"]
        except (KeyError, TypeError):
            continue

    if not closes:
        return None

    fp_all = pd.DataFrame(closes).dropna(how="all")
    if len(fp_all) < 5:
        return None

    # Capture entry prices and weights
    entry_row = fp_all.iloc[0]
    entry_prices: dict[str, float] = {
        t: float(entry_row[t]) for t in fp_all.columns if pd.notna(entry_row[t])
    }

    total_score = sum(scores.get(t, 0) for t in fp_all.columns)
    sw_weights: dict[str, float] = {}
    ew_weight = 1.0 / len(fp_all.columns) if fp_all.columns.size > 0 else 0.0
    ew_weights: dict[str, float] = {}
    for t in fp_all.columns:
        sw_weights[t] = scores.get(t, 0) / total_score if total_score > 0 else 0.0
        ew_weights[t] = ew_weight

    result: dict = {
        "date": eval_date.date(),
        "n_candidates": len(candidates),
        "candidates": candidates,          # full ScreenerResult list
        "entry_prices": entry_prices,      # ticker -> entry price
        "sw_weights": sw_weights,          # ticker -> SW weight
        "ew_weights": ew_weights,          # ticker -> EW weight
        "periods": {},
    }

    # Build clean Stage-1 random pool: price >= $1.00, avg_vol_20 >= min_avg_volume.
    # This eliminates penny stocks that can produce extreme catalyst-driven returns
    # (reverse mergers, acquisitions) which would otherwise distort the EW mean.
    min_avg_vol = float(_DEFAULT_MIN_AVG_VOLUME)
    if stage1_survivors:
        clean_pool = _build_clean_rand_pool(
            eval_date, stage1_survivors, full_data, _RAND_MIN_PRICE, min_avg_vol
        )
    else:
        clean_pool = []

    if clean_pool and len(clean_pool) > _STAGE1_RAND_POOL_CAP:
        pool_seed = abs(hash(str(eval_date.date()) + "pool")) % (2 ** 31)
        pool_rng = np.random.default_rng(seed=pool_seed)
        idx_pool = pool_rng.choice(len(clean_pool), size=_STAGE1_RAND_POOL_CAP, replace=False)
        valid_rand_pool: list[str] = [clean_pool[i] for i in sorted(idx_pool)]
    else:
        valid_rand_pool = clean_pool
    n_rand = len(candidates)

    any_period = False
    for label, hold_days in HOLD_PERIODS:
        fp_slice = fp_all.iloc[:hold_days + 1]
        # Fix 1: skip periods where we don't have the full hold window
        if len(fp_slice) < hold_days + 1:
            continue
        pr = _compute_period_returns(fp_slice, scores, rf_annual)
        if pr is not None:
            # Random equal-weighted portfolio — same N as screener, seeded per (date, period)
            seed = abs(hash(str(eval_date.date()) + label)) % (2 ** 31)
            rng = np.random.default_rng(seed=seed)
            if len(valid_rand_pool) >= n_rand:
                idx = rng.choice(len(valid_rand_pool), size=n_rand, replace=False)
                rand_tickers = [valid_rand_pool[i] for i in sorted(idx)]
            else:
                rand_tickers = list(valid_rand_pool)
            rand_res = _compute_ew_return_simple(
                rand_tickers, eval_date, full_data, hold_days, rf_annual
            )
            if rand_res is not None:
                pr["rand_return"] = rand_res["rand_return"]
                pr["rand_sharpe"] = rand_res["rand_sharpe"]
                pr["rand_tickers"] = rand_tickers
                pr["rand_ticker_returns"] = rand_res["rand_ticker_returns"]
                pr["rand_entry_prices"] = rand_res["rand_entry_prices"]
            result["periods"][label] = pr
            any_period = True

    return result if any_period else None


# -- Per-date report (matches backtest_results_YYYY-MM-DD.md format) --

_PERIOD_LONG = {
    "1m": "1 Month",
    "3m": "3 Months",
    "6m": "6 Months",
    "9m": "9 Months",
    "12m": "12 Months",
}


def _ic_interpretation(ic: float, ic_p: float) -> str:
    if np.isnan(ic) or np.isnan(ic_p):
        return "Insufficient data"
    sig = ic_p < 0.05
    strength = "Strong" if abs(ic) >= 0.10 else "Weak"
    direction = "positive" if ic >= 0 else "negative"
    check = "✅" if sig else "❌"
    note = "statistically significant" if sig else "Not significant (p > 0.05)"
    return f"{check} {strength} {direction} signal" if sig else f"{check} {note}"


def _write_per_date_report(
    row: dict,
    rf: float,
    max_results: int,
) -> None:
    eval_date = row["date"]
    candidates: list[ScreenerResult] = row["candidates"]
    entry_prices: dict[str, float] = row["entry_prices"]
    sw_weights: dict[str, float] = row["sw_weights"]
    ew_weights: dict[str, float] = row["ew_weights"]
    periods: dict[str, dict] = row["periods"]
    period_labels = [la for la, _ in HOLD_PERIODS]

    lines: list[str] = []

    def w(line: str = "") -> None:
        lines.append(line)

    w(f"# Screener Ranking Backtest \u2014 {eval_date}")
    w()
    w(f"**Eval date:** {eval_date}  ")
    w(f"**Risk-free rate:** {rf:.2%}  ")
    w(f"**Candidates:** {len(candidates)} screener survivors "
      f"(top {max_results} requested)  ")
    w(f"**Holding periods:** {', '.join(period_labels)}  ")
    w(f"**Generated:** {date.today()}")
    w()

    # Survivor table
    w("## Screener Survivors")
    w()
    w("| # | Ticker | Entry Price | Drop% | RelVol | Div Yield | Score "
      "| Wt (Scored) | Wt (Equal) |")
    w("|---|--------|-------------|-------|--------|-----------|-------"
      "|-------------|------------|")

    total_score = sum(c.rank_score for c in candidates)
    for idx, c in enumerate(candidates, 1):
        entry = entry_prices.get(c.ticker)
        price_str = f"${entry:.2f}" if entry is not None else "N/A"
        drop_str = f"{c.drop_from_high_pct * 100:.1f}%"
        rel_str = f"{c.relative_volume:.2f}\u00d7"
        dy = c.dividend_yield
        dy_str = f"{dy * 100:.2f}%" if dy and dy > 0 else "\u2014"
        score_str = f"{c.rank_score:.2f}"
        sw_pct = sw_weights.get(c.ticker, 0) * 100
        ew_pct = ew_weights.get(c.ticker, 0) * 100
        w(f"| {idx} | **{c.ticker}** | {price_str} | {drop_str} | "
          f"{rel_str} | {dy_str} | {score_str} | {sw_pct:.1f}% | {ew_pct:.1f}% |")
    w()

    # Portfolio comparison table
    w("## Portfolio Comparison: Screener vs Random Baseline")
    w()
    w("| Period | End Date | Days | P&L Score | P&L Equal | P&L Random "
      "| \u0394(SW\u2212EW) | \u0394(SW\u2212Rand) "
      "| Sharpe Score | Sharpe Equal | Sharpe Rand |")
    w("|--------|----------|------|-----------|-----------|------------"
      "|-------------|-------------|-------------|-------------|------------|")

    for label in period_labels:
        pr = periods.get(label)
        long = _PERIOD_LONG.get(label, label)
        if pr is None:
            w(f"| {long} | N/A | N/A | N/A | N/A | N/A | N/A | N/A | N/A | N/A | N/A |")
            continue
        delta_sw_ew = pr["sw_return"] - pr["ew_return"]
        rand_ret = pr.get("rand_return")
        delta_sw_rand = pr["sw_return"] - rand_ret if rand_ret is not None else None
        sh_sw = pr["sw_sharpe"]
        sh_ew = pr["ew_sharpe"]
        sh_rand = pr.get("rand_sharpe")
        sh_sw_str = f"{sh_sw:+.2f}" if sh_sw is not None else "N/A"
        sh_ew_str = f"{sh_ew:+.2f}" if sh_ew is not None else "N/A"
        sh_rand_str = f"{sh_rand:+.2f}" if sh_rand is not None else "N/A"
        rand_ret_str = f"{rand_ret:+.2f}%" if rand_ret is not None else "N/A"
        delta_rand_str = f"{delta_sw_rand:+.2f}%" if delta_sw_rand is not None else "N/A"
        w(f"| {long} | {pr['end_date']} | {pr['actual_days']} | "
          f"{pr['sw_return']:+.2f}% | {pr['ew_return']:+.2f}% | {rand_ret_str} | "
          f"{delta_sw_ew:+.2f}% | {delta_rand_str} | "
          f"{sh_sw_str} | {sh_ew_str} | {sh_rand_str} |")
    w()

    # IC table
    w("## Information Coefficient (IC) \u2014 Score vs Forward Return")
    w()
    w("> **IC** = Spearman rank correlation between screener score and forward return.  ")
    w("> |IC| > 0.05 = useful signal \u00b7 |IC| > 0.10 = strong signal "
      "\u00b7 p < 0.05 = statistically significant")
    w()
    w("| Period | IC | p-value | Interpretation |")
    w("|--------|----|---------|----------------|")

    for label in period_labels:
        pr = periods.get(label)
        long = _PERIOD_LONG.get(label, label)
        if pr is None:
            w(f"| {long} | N/A | N/A | Insufficient data |")
            continue
        ic = pr["ic"]
        ic_p = pr["ic_p"]
        if np.isnan(ic):
            w(f"| {long} | N/A | N/A | Insufficient data |")
        else:
            interp = _ic_interpretation(ic, ic_p)
            ic_p_str = f"{ic_p:.4f}" if not np.isnan(ic_p) else "N/A"
            w(f"| {long} | {ic:+.4f} | {ic_p_str} | {interp} |")
    w()

    # Per-ticker forward returns table
    w("## Per-Ticker Forward Returns")
    w()
    per_labels_long = [_PERIOD_LONG.get(la, la) for la in period_labels]
    header_cols = " | ".join(per_labels_long)
    sep_cols = " | ".join("------" for _ in period_labels)
    w(f"| # | Ticker | Score | {header_cols} |")
    w(f"|---|--------|-------|{sep_cols}|")

    for idx, c in enumerate(candidates, 1):
        ret_cols = []
        for label in period_labels:
            pr = periods.get(label)
            if pr is None:
                ret_cols.append("N/A")
                continue
            tr = pr["ticker_returns"].get(c.ticker)
            if tr is None or np.isnan(tr):
                ret_cols.append("N/A")
            else:
                ret_cols.append(f"{tr * 100:+.1f}%")
        row_str = " | ".join(ret_cols)
        w(f"| {idx} | **{c.ticker}** | {c.rank_score:.2f} | {row_str} |")
    w()

    # Random portfolio holdings table
    # Show each rand ticker with entry price and per-period return,
    # then annotate whether the screener's SW portfolio beat it per period.
    # We use the first period that has rand_tickers as the canonical ticker list.
    rand_tickers_canonical: list[str] = []
    for la in period_labels:
        pr = periods.get(la)
        if pr and pr.get("rand_tickers"):
            rand_tickers_canonical = pr["rand_tickers"]
            break

    if rand_tickers_canonical:
        w("## Random Portfolio Holdings")
        w()
        w("> Drawn from clean Stage-1 pool (price ≥ $1.00, avg vol ≥ 100K).  ")
        w("> N = same as screener candidate count. Returns are total hold-period return.")
        w()
        header_cols = " | ".join(f"{_PERIOD_LONG.get(la, la)} Ret" for la in period_labels)
        sep_cols = " | ".join("------" for _ in period_labels)
        w(f"| # | Ticker | Entry Price | {header_cols} |")
        w(f"|---|--------|-------------|{sep_cols}|")
        for i, t in enumerate(rand_tickers_canonical, 1):
            entry = None
            for la in period_labels:
                pr = periods.get(la)
                if pr and pr.get("rand_entry_prices"):
                    entry = pr["rand_entry_prices"].get(t)
                    if entry is not None:
                        break
            entry_str = f"${entry:.2f}" if entry is not None else "N/A"
            ret_cols = []
            for la in period_labels:
                pr = periods.get(la)
                if pr and pr.get("rand_ticker_returns"):
                    tr = pr["rand_ticker_returns"].get(t)
                    ret_cols.append(f"{tr * 100:+.1f}%" if tr is not None and not np.isnan(tr) else "N/A")
                else:
                    ret_cols.append("--")
            w(f"| {i} | {t} | {entry_str} | {' | '.join(ret_cols)} |")
        w()

    # Head-to-head: screener vs random, period by period
    w("## Screener vs Random — Head-to-Head")
    w()
    w("> For each period: screener SW return, random EW return, delta, and winner.  ")
    w("> Also shows how many screener tickers individually beat the random EW return.")
    w()
    w("| Period | SW Return | Rand Return | Δ(SW−Rand) | Winner | Screener tickers beating Rand |")
    w("|--------|-----------|-------------|------------|--------|-------------------------------|")
    for label in period_labels:
        pr = periods.get(label)
        long = _PERIOD_LONG.get(label, label)
        if pr is None:
            w(f"| {long} | N/A | N/A | N/A | N/A | N/A |")
            continue
        rand_ret = pr.get("rand_return")
        if rand_ret is None:
            w(f"| {long} | {pr['sw_return']:+.2f}% | N/A | N/A | N/A | N/A |")
            continue
        delta = pr["sw_return"] - rand_ret
        winner = "✅ Screener" if delta > 0 else "❌ Random"
        # Count screener tickers whose individual return beats the rand EW
        tickers_beating = sum(
            1 for t, v in pr["ticker_returns"].items()
            if not np.isnan(v) and v * 100 > rand_ret
        )
        n_active = sum(1 for v in pr["ticker_returns"].values() if not np.isnan(v))
        beat_str = f"{tickers_beating}/{n_active}"
        w(f"| {long} | {pr['sw_return']:+.2f}% | {rand_ret:+.2f}% "
          f"| {delta:+.2f}pp | {winner} | {beat_str} |")
    w()

    # Verdict section
    w("## Verdict")
    w()
    w("### P&L Comparison")
    w()
    for label in period_labels:
        pr = periods.get(label)
        long = _PERIOD_LONG.get(label, label)
        if pr is None:
            w(f"- **{long}:** No data")
            continue
        delta_pnl = pr["sw_return"] - pr["ew_return"]
        sh_sw = pr["sw_sharpe"]
        sh_ew = pr["ew_sharpe"]
        icon = "\u2705" if pr["sw_return"] > pr["ew_return"] else "\u274c"
        winner = "Score-weighting outperforms" if pr["sw_return"] > pr["ew_return"] else "Equal-weighting outperforms"
        sharpe_part = ""
        if sh_sw is not None and sh_ew is not None:
            sharpe_winner = "Score" if sh_sw > sh_ew else "Equal"
            sharpe_part = f" — Sharpe \u2192 {sharpe_winner} ({sh_sw:+.2f} vs {sh_ew:+.2f})"
        w(f"- **{long}:** {icon} {winner} by {abs(delta_pnl):+.2f}pp{sharpe_part}")
    w()

    # IC summary
    w("### Information Coefficient Summary")
    w()
    valid_ics = [
        periods[la]["ic"]
        for la in period_labels
        if la in periods and not np.isnan(periods[la]["ic"])
    ]
    valid_sig = [
        la for la in period_labels
        if la in periods
        and not np.isnan(periods[la].get("ic_p", float("nan")))
        and periods[la]["ic_p"] < 0.05
    ]

    if valid_ics:
        avg_ic = float(np.mean(valid_ics))
        pos_ic = sum(1 for v in valid_ics if v > 0)
        w(f"- **Average IC across periods:** {avg_ic:+.4f}")
        w(f"- **Positive IC:** {pos_ic}/{len(valid_ics)} periods")
        w(f"- **Statistically significant (p < 0.05):** "
          f"{len(valid_sig)}/{len(valid_ics)} periods")
        w()
        if avg_ic > 0.05 and len(valid_sig) > len(valid_ics) / 2:
            w("**Conclusion:** The screener ranking has genuine predictive power "
              "— this is not luck.")
        elif avg_ic > 0:
            w("**Conclusion:** Weak positive signal — screener ranking shows "
              "marginal predictive power.")
        else:
            w("**Conclusion:** Negative IC — investigate scoring formula.")
    else:
        w("- **IC:** Insufficient data")
    w()

    sw_wins_ew = sum(
        1 for la in period_labels
        if la in periods and periods[la]["sw_return"] > periods[la]["ew_return"]
    )
    sw_wins_rand = sum(
        1 for la in period_labels
        if la in periods and "rand_return" in periods[la]
        and periods[la]["sw_return"] > periods[la]["rand_return"]
    )
    n_rand_avail = sum(1 for la in period_labels if la in periods and "rand_return" in periods[la])
    n_periods_avail = sum(1 for la in period_labels if la in periods)
    if n_periods_avail > 0:
        w(f"**P&L vs Equal-weight:** Score-weighting wins "
          f"{sw_wins_ew}/{n_periods_avail} periods.")
    if n_rand_avail > 0:
        verdict_rand = "\u2705 Screener adds value" if sw_wins_rand > n_rand_avail * 0.5 else "\u274c No clear edge vs random"
        w(f"**P&L vs Random baseline:** Screener beats random "
          f"{sw_wins_rand}/{n_rand_avail} periods — {verdict_rand}.")

    report = "\n".join(lines) + "\n"
    DAILY_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    out_path = DAILY_OUTPUT_DIR / f"backtest_{eval_date}.md"
    out_path.write_text(report)
    logger.debug("Per-date report: %s", out_path)


# -- Summary report --

def _write_summary(
    results: list[dict],
    start_date: date,
    n_eval_dates: int,
    rf: float,
    step: int,
    max_results: int,
    universe_size: int,
) -> None:
    first_date = results[0]["date"]
    last_date = results[-1]["date"]
    period_labels = [label for label, _ in HOLD_PERIODS]

    lines: list[str] = []
    def w(line: str = "") -> None:
        lines.append(line)

    w(f"# Sequential Screener Backtest -- {first_date} -> {last_date}")
    w()
    w(f"**Start date:** {start_date}  ")
    w(f"**Eval dates with results:** {len(results)} "
      f"(of {n_eval_dates} trading days tested, step={step})  ")
    w(f"**Holding periods:** {', '.join(period_labels)}  ")
    w(f"**Risk-free rate:** {rf:.2%}  ")
    w(f"**Max results per date:** {max_results}  ")
    w(f"**Universe:** {universe_size} tickers  ")
    w(f"**Per-date reports:** `data/screener_backtest/daily/backtest_YYYY-MM-DD.md`  ")
    w(f"**Generated:** {date.today()}")
    w()
    w("> **Note:** Forward returns exclude dividends. Sharpe ratios require "
      "≥21 trading days; shorter windows show N/A.")
    w()

    # Aggregate statistics per period
    w("## Aggregate Statistics by Period")
    w()
    w("| Period | N | Mean SW% | Mean EW% | Mean Rand% "
      "| D(SW-EW) | D(SW-Rand) | SW>EW | SW>Rand | Mean IC |")
    w("|--------|---|----------|----------|-----------"
      "|----------|------------|-------|---------|---------|")

    for label in period_labels:
        sw_vals, ew_vals, rand_pairs, ics_vals = [], [], [], []
        for r in results:
            pr = r["periods"].get(label)
            if pr is None:
                continue
            sw_vals.append(pr["sw_return"])
            ew_vals.append(pr["ew_return"])
            if "rand_return" in pr:
                rand_pairs.append((pr["sw_return"], pr["rand_return"]))
            if not np.isnan(pr["ic"]):
                ics_vals.append(pr["ic"])

        n = len(sw_vals)
        if n == 0:
            w(f"| {label} | 0 | -- | -- | -- | -- | -- | -- | -- | -- |")
            continue

        sw_arr = np.array(sw_vals)
        ew_arr = np.array(ew_vals)
        delta_sw_ew = sw_arr - ew_arr
        sw_wins_ew = int(np.sum(sw_arr > ew_arr))
        mean_ic = np.mean(ics_vals) if ics_vals else float("nan")
        ic_str = f"{mean_ic:+.4f}" if not np.isnan(mean_ic) else "N/A"

        if rand_pairs:
            sw_p = np.array([p[0] for p in rand_pairs])
            rand_arr = np.array([p[1] for p in rand_pairs])
            sw_wins_rand = int(np.sum(sw_p > rand_arr))
            mean_rand = np.mean(rand_arr)
            mean_d_rand = np.mean(sw_p - rand_arr)
            rand_str = f"{mean_rand:+.2f}%"
            d_rand_str = f"{mean_d_rand:+.2f}pp"
            rand_win_str = f"{sw_wins_rand}/{len(rand_pairs)}"
        else:
            rand_str, d_rand_str, rand_win_str = "N/A", "N/A", "N/A"

        w(f"| {label} | {n} | {np.mean(sw_arr):+.2f}% | "
          f"{np.mean(ew_arr):+.2f}% | {rand_str} | {np.mean(delta_sw_ew):+.2f}pp | "
          f"{d_rand_str} | {sw_wins_ew}/{n} | {rand_win_str} | {ic_str} |")
    w()

    # Return distribution per period
    w("## Return Distribution by Period (Score-Weighted)")
    w()
    w("| Period | N | Min | P25 | Median | P75 | Max | Std |")
    w("|--------|---|-----|-----|--------|-----|-----|-----|")

    for label in period_labels:
        sw_vals = [
            r["periods"][label]["sw_return"]
            for r in results if label in r["periods"]
        ]
        if not sw_vals:
            w(f"| {label} | 0 | -- | -- | -- | -- | -- | -- |")
            continue
        a = np.array(sw_vals)
        p25, p75 = np.percentile(a, [25, 75])
        w(f"| {label} | {len(a)} | {np.min(a):+.2f}% | {p25:+.2f}% | "
          f"{np.median(a):+.2f}% | {p75:+.2f}% | {np.max(a):+.2f}% | {np.std(a):.2f}% |")
    w()

    # Sharpe ratio summary per period
    w("## Sharpe Ratio Summary by Period")
    w()
    w("| Period | N | Mean Sharpe SW | Mean Sharpe EW | D Sharpe |")
    w("|--------|---|----------------|----------------|----------|")

    for label in period_labels:
        sw_sh, ew_sh = [], []
        for r in results:
            pr = r["periods"].get(label)
            if pr is None:
                continue
            if pr["sw_sharpe"] is not None and pr["ew_sharpe"] is not None:
                sw_sh.append(pr["sw_sharpe"])
                ew_sh.append(pr["ew_sharpe"])
        if not sw_sh:
            w(f"| {label} | 0 | -- | -- | -- |")
            continue
        d = np.mean(sw_sh) - np.mean(ew_sh)
        w(f"| {label} | {len(sw_sh)} | {np.mean(sw_sh):+.2f} | "
          f"{np.mean(ew_sh):+.2f} | {d:+.2f} |")
    w()

    # Per-date detail table — SW, EW and Rand side by side
    w("## Per-Date Detail")
    w()
    w("> SW = Score-Weighted screener | EW = Equal-Weighted screener | Rand = Random baseline")
    w()

    header_cols = " | ".join(f"{la} SW | {la} EW | {la} Rand" for la in period_labels)
    sep_cols = " | ".join("------ | ------ | ------" for _ in period_labels)
    w(f"| # | Eval Date | Cands | {header_cols} |")
    w(f"|---|-----------|-------|{sep_cols}|")

    for i, r in enumerate(results, 1):
        cols = []
        for label in period_labels:
            pr = r["periods"].get(label)
            if pr is not None:
                sw_s = f"{pr['sw_return']:+.1f}%"
                ew_s = f"{pr['ew_return']:+.1f}%"
                rand_ret = pr.get("rand_return")
                rand_s = f"{rand_ret:+.1f}%" if rand_ret is not None else "--"
                cols.append(f"{sw_s} | {ew_s} | {rand_s}")
            else:
                cols.append("-- | -- | --")
        row = " | ".join(cols)
        w(f"| {i} | {r['date']} | {r['n_candidates']} | {row} |")
    w()

    # Verdict
    w("## Verdict")
    w()

    for label in period_labels:
        sw_vals, ew_vals, rand_pairs = [], [], []
        for r in results:
            pr = r["periods"].get(label)
            if pr is None:
                continue
            sw_vals.append(pr["sw_return"])
            ew_vals.append(pr["ew_return"])
            if "rand_return" in pr:
                rand_pairs.append((pr["sw_return"], pr["rand_return"]))

        if not sw_vals:
            w(f"- **{label}:** No data")
            continue

        sw_arr = np.array(sw_vals)
        ew_arr = np.array(ew_vals)
        sw_wins_ew = int(np.sum(sw_arr > ew_arr))
        n = len(sw_vals)
        mean_sw = np.mean(sw_arr)
        mean_ew = np.mean(ew_arr)
        d_ew = mean_sw - mean_ew

        if sw_wins_ew > n * 0.55:
            verdict = "[+]"
        elif sw_wins_ew < n * 0.45:
            verdict = "[!]"
        else:
            verdict = "[=]"

        rand_part = ""
        if rand_pairs:
            sw_p = np.array([p[0] for p in rand_pairs])
            rand_arr = np.array([p[1] for p in rand_pairs])
            sw_wins_rand = int(np.sum(sw_p > rand_arr))
            mean_rand = np.mean(rand_arr)
            d_rand = mean_sw - mean_rand
            rand_icon = "\u2705" if sw_wins_rand > len(rand_pairs) * 0.55 else "\u274c"
            rand_part = (f" | vs Random {mean_rand:+.2f}% (D {d_rand:+.2f}pp) "
                         f"{rand_icon} wins {sw_wins_rand}/{len(rand_pairs)} ({sw_wins_rand/len(rand_pairs):.0%})")

        w(f"- **{label}:** {verdict} Score-weight mean {mean_sw:+.2f}% vs "
          f"Equal-weight {mean_ew:+.2f}% (D {d_ew:+.2f}pp), "
          f"Score wins {sw_wins_ew}/{n} ({sw_wins_ew/n:.0%}){rand_part}")

    w()

    # IC summary
    all_ics = []
    for r in results:
        for label in period_labels:
            pr = r["periods"].get(label)
            if pr and not np.isnan(pr["ic"]):
                all_ics.append(pr["ic"])

    if all_ics:
        avg_ic = np.mean(all_ics)
        if avg_ic > 0.05:
            w(f"**IC Summary:** Mean IC across all date x period combinations: "
              f"**{avg_ic:+.4f}** -- positive predictive signal.")
        elif avg_ic > 0:
            w(f"**IC Summary:** Mean IC **{avg_ic:+.4f}** -- weakly positive. "
              "Signal exists but may be marginal.")
        else:
            w(f"**IC Summary:** Mean IC **{avg_ic:+.4f}** -- negative. "
              "Higher-scored stocks tend to underperform. "
              "Investigate scoring formula.")
    else:
        w("**IC Summary:** Insufficient data to compute IC.")

    report = "\n".join(lines) + "\n"

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    out_path = OUTPUT_DIR / f"sequential_summary_v5_{first_date}_{last_date}.md"
    out_path.write_text(report)
    logger.info("Report written to %s", out_path)

    print()
    print(report)


# -- Main --

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Sequential multi-period screener backtest -- "
                    "1m/3m/6m/9m/12m on every trading date",
    )
    parser.add_argument(
        "--start-date", type=str, default="2025-03-01",
        help="First evaluation date (YYYY-MM-DD). Default: 2025-03-01",
    )
    parser.add_argument(
        "--max-results", type=int, default=10,
        help="Max screener survivors per date. Default: 10",
    )
    parser.add_argument(
        "--step", type=int, default=1,
        help="Evaluate every N-th trading day. Default: 1 (every day)",
    )
    parser.add_argument(
        "--end-date", type=str, default=None,
        help="Last scouting date (YYYY-MM-DD). Default: start-date + 183 days",
    )
    parser.add_argument(
        "--risk-free-rate", type=float, default=None,
        help="Annualised risk-free rate. Default: from config.yaml",
    )
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s  %(name)s  %(message)s",
    )

    full_cfg = _load_full_config()
    scr_cfg = full_cfg.get("screener", {})
    bt_cfg = full_cfg.get("backtest", {})

    cfg = {
        "drop_from_high_min_pct": scr_cfg.get("drop_from_high_min_pct", 0.15),
        "drop_from_high_max_pct": scr_cfg.get("drop_from_high_max_pct", 0.40),
        "pop_sma_period": scr_cfg.get("pop_sma_period", 20),
        "pop_slope_lookback": scr_cfg.get("pop_slope_lookback", 5),
        "min_relative_volume": scr_cfg.get("min_relative_volume", 1.5),
        "min_avg_volume": scr_cfg.get("min_avg_volume", _DEFAULT_MIN_AVG_VOLUME),
        "min_market_cap_usd": scr_cfg.get("min_market_cap_usd", 500_000_000),
        "max_div_yield_pct": scr_cfg.get("max_div_yield_pct", 0.20),
        "max_results": args.max_results,
        "score_weights": scr_cfg.get("score_weights", {}),
    }

    if args.risk_free_rate is not None:
        rf = args.risk_free_rate
    else:
        cfg_rf = bt_cfg.get("risk_free_rate_annual")
        if cfg_rf is None:
            logger.error(
                "No risk-free rate. Set backtest.risk_free_rate_annual in "
                "config.yaml or pass --risk-free-rate",
            )
            sys.exit(1)
        rf = float(cfg_rf)

    start_date = date.fromisoformat(args.start_date)
    today = date.today()

    if start_date >= today:
        logger.error("--start-date must be in the past")
        sys.exit(1)

    # Fix 2: Scouting end-date (default: +183 days = ~6 months)
    if args.end_date is not None:
        end_date = date.fromisoformat(args.end_date)
    else:
        end_date = start_date + timedelta(days=183)
    if end_date > today:
        end_date = today
        logger.warning("--end-date clamped to today (%s)", today)

    markets = scr_cfg.get("universe", ["us", "eu"])
    universe = _load_universe(markets)
    if not universe:
        logger.error("Empty universe")
        sys.exit(1)

    ohlcv_start = start_date - timedelta(days=370)
    # Pin to the cache end date so we reuse the existing parquet instead of re-downloading.
    # The existing cache covers up to 2026-04-15; one extra day is included as a
    # download buffer (yfinance rounds end date forward by 1 day internally).
    ohlcv_end = date(2026, 4, 16)

    logger.info("=" * 70)
    logger.info("SEQUENTIAL MULTI-PERIOD SCREENER BACKTEST")
    logger.info("  Start date:    %s", start_date)
    logger.info("  End date:      %s", end_date)
    logger.info("  Periods:       %s", ", ".join(la for la, _ in HOLD_PERIODS))
    logger.info("  Max results:   %d", args.max_results)
    logger.info("  Step:          every %d trading day(s)", args.step)
    logger.info("  Risk-free:     %.2f%%", rf * 100)
    logger.info("  Universe:      %d tickers", len(universe))
    logger.info("  OHLCV range:   %s -> %s", ohlcv_start, today)
    logger.info("  Output dir:    %s", OUTPUT_DIR)
    logger.info("=" * 70)

    # Phase 0: Download / load cached OHLCV
    logger.info("Phase 0: Loading OHLCV data ...")
    full_data = download_full_ohlcv(universe, str(ohlcv_start), str(ohlcv_end))
    if full_data.empty:
        logger.error("No OHLCV data available")
        sys.exit(1)

    if isinstance(full_data.columns, pd.MultiIndex):
        available_tickers = full_data.columns.get_level_values(0).unique().tolist()
    else:
        logger.error("Unexpected data format (expected MultiIndex columns)")
        sys.exit(1)

    logger.info(
        "OHLCV: %d tickers, %d trading days (%s -> %s)",
        len(available_tickers), len(full_data),
        full_data.index[0].date(), full_data.index[-1].date(),
    )

    # Generate eval dates
    start_ts = pd.Timestamp(start_date)
    end_ts = pd.Timestamp(end_date)
    # Fix 2: Need at least 21 trading days of forward data (1-month period)
    min_forward_days = 21
    cutoff_ts = full_data.index[-(min_forward_days + 1)]

    all_dates = full_data.index[
        (full_data.index >= start_ts)
        & (full_data.index <= min(end_ts, cutoff_ts))
    ]

    if len(all_dates) == 0:
        logger.error("No eval dates between %s and %s", start_date, cutoff_ts.date())
        sys.exit(1)

    eval_dates = all_dates[::args.step]
    logger.info(
        "Eval dates: %d (step=%d), %s -> %s",
        len(eval_dates), args.step,
        eval_dates[0].date(), eval_dates[-1].date(),
    )

    # Phase 1: Stage 1+2 for all dates
    logger.info("Phase 1: Running Stage 1+2 for %d eval dates ...", len(eval_dates))
    t0 = time.monotonic()
    stage2_by_date: dict[pd.Timestamp, list[ScreenerResult]] = {}
    stage1_by_date: dict[pd.Timestamp, list[str]] = {}
    all_stage2_tickers: set[str] = set()
    dates_with_survivors = 0

    for i, dt in enumerate(eval_dates):
        if (i + 1) % 20 == 0:
            logger.info("  Stage 1+2: %d/%d dates", i + 1, len(eval_dates))
        survivors, s1_pool = _run_stages_12(dt, full_data, available_tickers, cfg)
        stage2_by_date[dt] = survivors
        stage1_by_date[dt] = s1_pool
        all_stage2_tickers.update(c.ticker for c in survivors)
        if survivors:
            dates_with_survivors += 1

    elapsed = time.monotonic() - t0
    logger.info(
        "Phase 1 complete in %.1fs: %d unique Stage-2 survivors, "
        "%d/%d dates had survivors",
        elapsed, len(all_stage2_tickers),
        dates_with_survivors, len(eval_dates),
    )

    if not all_stage2_tickers:
        print("\nNo Stage-2 survivors on any date")
        sys.exit(0)

    # Phase 2: Fetch fundamentals
    logger.info(
        "Phase 2: Fetching fundamentals for %d tickers ...",
        len(all_stage2_tickers),
    )
    fundamentals = fetch_fundamentals(all_stage2_tickers)

    # Phase 3: Stage 3 + multi-period forward returns
    logger.info("Phase 3: Applying Stage 3 + computing multi-period returns ...")
    results: list[dict] = []

    for i, dt in enumerate(eval_dates):
        if (i + 1) % 20 == 0:
            logger.info("  Phase 3: %d/%d dates", i + 1, len(eval_dates))

        candidates = _apply_stage3(stage2_by_date[dt], fundamentals, cfg)
        if not candidates:
            continue

        row = _compute_all_periods(candidates, dt, full_data, rf, stage1_by_date.get(dt))
        if row is not None:
            results.append(row)
            _write_per_date_report(row, rf, args.max_results)

    if not results:
        print("\nNo results -- screener found no final candidates on any date")
        sys.exit(0)

    logger.info(
        "Phase 3 complete: %d dates with results (out of %d eval dates)",
        len(results), len(eval_dates),
    )

    # Phase 4: Write summary
    _write_summary(
        results=results,
        start_date=start_date,
        n_eval_dates=len(eval_dates),
        rf=rf,
        step=args.step,
        max_results=args.max_results,
        universe_size=len(universe),
    )


if __name__ == "__main__":
    main()
