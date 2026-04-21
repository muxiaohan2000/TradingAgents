"""
Aegis Trader — "Alpha Hunter" Drop & Pop Screener (Phase 2)

Zero-LLM filter that scans the full US + EU equity universe for
"Drop & Pop" setups: stocks that have dropped 15–40% from their
52-week high and are now showing signs of recovery (uptrend).

Strategy:
  1. The Drop  — identify stocks 15–40% below their 52-week high
  2. The Pop   — confirm recovery: Price > 20-day SMA with positive slope
  3. The Rank  — sort by Relative Volume (institutional dip-buying signal)

Universe:
  - US: All NYSE/NASDAQ stocks via SEC EDGAR (~9000+ tickers)
  - EU: Major index constituents (CAC40, DAX, FTSE100, AEX, IBEX35, FTSEMIB, SMI)

Two-stage download with persistent daily cache:
  - Stage 1: Daily 1y OHLCV (delta-cached locally) → apply Drop filter
  - Stage 2: Daily 3mo OHLCV for Drop survivors only → apply Pop filter
"""

from __future__ import annotations

import io
import json
import logging
import math
import time
from dataclasses import dataclass
from pathlib import Path

import datetime as dt

import exchange_calendars as xcals
import httpx
import numpy as np
import pandas as pd
import talib
import yaml
import yfinance as yf
from yfinance.exceptions import YFRateLimitError

logger = logging.getLogger("aegis.screener")

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_CACHE_DIR = Path("data")
_UNIVERSE_CACHE = _CACHE_DIR / "universe_tickers.json"
_UNIVERSE_CACHE_MAX_AGE_DAYS = 7

# Suffix patterns that identify non-equity instruments to skip before downloading.
# Single-char: W=warrant, U=unit, R=right  |  Two-char: WS/WT/WI/WW=warrant variants
_NON_EQUITY_SINGLE = frozenset({"W", "U", "R"})
_NON_EQUITY_DOUBLE = frozenset({"WS", "WT", "WI", "WW"})

# Rate-limit backoff: how long to sleep after a 429 from Yahoo Finance
_RATE_LIMIT_SLEEP_S = 90  # seconds

# Persistent daily OHLCV cache for Stage 1 delta updates
_DAILY_CACHE_PATH = _CACHE_DIR / "daily_ohlcv_cache.parquet"

# Default absolute volume floor (overridable via config.yaml)
_DEFAULT_MIN_AVG_VOLUME = 100_000

_SEC_EDGAR_URL = "https://www.sec.gov/files/company_tickers.json"
_WIKI_API = "https://en.wikipedia.org/api/rest_v1/page/html"
_HTTP_HEADERS = {"User-Agent": "AegisTrader/1.0 (aegis@example.com)"}

# Mapping from universe key → exchange_calendars MIC codes.
# If *any* exchange in a configured market is open, the screener runs.
_MARKET_EXCHANGE_MAP: dict[str, list[str]] = {
    "us": ["XNYS"],
    "eu": ["XPAR", "XETR", "XLON", "XAMS", "XMAD", "XMIL", "XSWX"],
}

# EU index sources: (Wikipedia page, yfinance suffix, whether table already has suffix)
_EU_INDICES: dict[str, dict] = {
    "CAC_40": {"page": "CAC_40", "suffix": ".PA", "has_suffix": True},
    "DAX": {"page": "DAX", "suffix": ".DE", "has_suffix": True},
    "FTSE_100": {"page": "FTSE_100_Index", "suffix": ".L", "has_suffix": False},
    "AEX": {"page": "AEX_index", "suffix": ".AS", "has_suffix": True},
    "IBEX_35": {"page": "IBEX_35", "suffix": ".MC", "has_suffix": True},
    "FTSE_MIB": {"page": "FTSE_MIB", "suffix": ".MI", "has_suffix": True},
    "SMI": {"page": "Swiss_Market_Index", "suffix": ".SW", "has_suffix": True},
}


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

def _load_config(path: str = "config.yaml") -> dict:
    with open(path) as f:
        return yaml.safe_load(f).get("screener", {})


# ---------------------------------------------------------------------------
# Universe fetching
# ---------------------------------------------------------------------------

def _fetch_us_tickers() -> list[str]:
    """All US-listed equity tickers from SEC EDGAR."""
    try:
        r = httpx.get(
            _SEC_EDGAR_URL,
            headers=_HTTP_HEADERS,
            timeout=15,
            follow_redirects=True,
        )
        r.raise_for_status()
        data = r.json()

        tickers = []
        for entry in data.values():
            t = entry.get("ticker", "").strip()
            t = t.replace("/", "-")  # BRK/B → BRK-B for yfinance
            if not (1 <= len(t) <= 5 and any(c.isalpha() for c in t)):
                continue
            t = t.upper()
            # Skip warrants (W), units (U), rights (R) — never pass market-cap filter
            # and each costs a precious yfinance download slot.
            if len(t) >= 4 and t[-1] in _NON_EQUITY_SINGLE:
                continue
            if len(t) >= 4 and t[-2:] in _NON_EQUITY_DOUBLE:
                continue
            tickers.append(t)

        logger.info(
            "Fetched %d US tickers from SEC EDGAR (post non-equity filter)",
            len(tickers),
        )
        return tickers
    except Exception:
        logger.exception("Failed to fetch US tickers from SEC EDGAR")
        return []


def _fetch_eu_tickers() -> list[str]:
    """Major EU index constituents from Wikipedia REST API."""
    all_eu: list[str] = []

    for index_name, cfg in _EU_INDICES.items():
        try:
            r = httpx.get(
                f"{_WIKI_API}/{cfg['page']}",
                headers=_HTTP_HEADERS,
                timeout=15,
                follow_redirects=True,
            )
            r.raise_for_status()
            tables = pd.read_html(io.StringIO(r.text))

            # Find the constituents table (has ticker column + ≥20 rows)
            ticker_col = None
            df = None
            for t in tables:
                for col in t.columns:
                    cl = str(col).lower()
                    if any(kw in cl for kw in ("ticker", "epic", "symbol")):
                        if t.shape[0] >= 20:
                            ticker_col = col
                            df = t
                            break
                if ticker_col:
                    break

            if df is None or ticker_col is None:
                logger.warning("%s: no ticker column found", index_name)
                continue

            raw = df[ticker_col].dropna().astype(str).tolist()
            cleaned: list[str] = []
            for t in raw:
                t = t.strip().split()[0]  # first word only
                if not t or not any(c.isalpha() for c in t):
                    continue

                if cfg["has_suffix"]:
                    # Table tickers already have suffix like "AC.PA"
                    # pandas may have replaced . with space; keep as-is
                    if "." not in t:
                        # Reconstruct: e.g. "AC" + ".PA"
                        t = f"{t}{cfg['suffix']}"
                else:
                    # Append suffix (e.g. FTSE 100: "III" → "III.L")
                    t = f"{t}{cfg['suffix']}"

                cleaned.append(t)

            all_eu.extend(cleaned)
            logger.info("Fetched %d tickers from %s", len(cleaned), index_name)

        except Exception:
            logger.warning("Failed to fetch %s", index_name, exc_info=True)

    return all_eu


def _load_universe(markets: list[str]) -> list[str]:
    """Load ticker universe with weekly cache."""
    _CACHE_DIR.mkdir(parents=True, exist_ok=True)

    # Check cache freshness
    if _UNIVERSE_CACHE.exists():
        age_days = (time.time() - _UNIVERSE_CACHE.stat().st_mtime) / 86400
        if age_days < _UNIVERSE_CACHE_MAX_AGE_DAYS:
            try:
                cached = json.loads(_UNIVERSE_CACHE.read_text())
                logger.info(
                    "Loaded %d tickers from cache (age: %.1f days)",
                    len(cached), age_days,
                )
                return cached
            except Exception:
                pass

    # Fetch fresh
    us_tickers: list[str] = _fetch_us_tickers() if "us" in markets else []
    eu_tickers: list[str] = _fetch_eu_tickers() if "eu" in markets else []

    # Interleave EU tickers evenly through the US list so they are spread
    # across many download chunks instead of all landing at the end
    # (which caused them all to be rate-limited in the last 1-2 chunks).
    tickers: list[str] = []
    if eu_tickers and us_tickers:
        step = max(1, len(us_tickers) // len(eu_tickers))
        eu_iter = iter(eu_tickers)
        eu_next = next(eu_iter, None)
        for j, t in enumerate(us_tickers):
            tickers.append(t)
            if eu_next is not None and j % step == 0:
                tickers.append(eu_next)
                eu_next = next(eu_iter, None)
        # Append any remaining EU tickers
        if eu_next is not None:
            tickers.append(eu_next)
        tickers.extend(eu_iter)
    else:
        tickers.extend(us_tickers)
        tickers.extend(eu_tickers)

    # Deduplicate preserving order
    tickers = list(dict.fromkeys(tickers))

    # Cache
    try:
        _UNIVERSE_CACHE.write_text(json.dumps(tickers))
    except Exception:
        logger.warning("Failed to write universe cache")

    logger.info("Universe: %d unique tickers (%s)", len(tickers), ", ".join(markets))
    return tickers


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------

@dataclass
class PipelineStats:
    """Counters for per-gate attrition telemetry."""
    universe_size: int = 0
    dropped_stage1_no_drop: int = 0
    dropped_stage2a_abs_volume: int = 0
    dropped_stage2b_rel_volume: int = 0
    dropped_stage2c_sma_trend: int = 0
    dropped_stage3_fundamentals: int = 0
    volume_bypassed: int = 0
    final_candidates: int = 0


@dataclass
class ScreenerResult:
    ticker: str
    name: str
    price: float
    market_cap: float
    relative_volume: float
    drop_from_high_pct: float
    sma_value: float
    sma_slope: float
    dividend_yield: float   # annual yield as a decimal (e.g. 0.032 = 3.2%)
    pct_above_sma: float = 0.0   # (price - SMA) / SMA
    avg_vol_20: float = 0.0      # 20-day average volume
    rank_score: float = 0.0  # composite multi-gate score


# ---------------------------------------------------------------------------
# Multi-gate scoring (validated in backtest v2–v5)
# ---------------------------------------------------------------------------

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
    """Compute rank_score in-place using all four Stage-2 gate signals.

    Signals (all normalised to [0,1] cross-sectionally):
      abs_volume    Gate 2a: log1p(avg_vol_20 / min_avg_volume)
      rel_volume    Gate 2b: relative volume ratio
      pct_above_sma Gate 2c: (price - SMA) / SMA
      sma_slope     Gate 2c: SMA slope / SMA value (% momentum)
      div_yield     Income:  dividend_yield × 10
    """
    if not candidates:
        return

    def _sig_abs_vol(c: ScreenerResult) -> float:
        return math.log1p(c.avg_vol_20 / max(min_avg_volume, 1))

    def _sig_pct_above(c: ScreenerResult) -> float:
        return c.pct_above_sma

    def _sig_slope(c: ScreenerResult) -> float:
        return c.sma_slope / c.sma_value if c.sma_value > 0 else 0.0

    raw_2a   = [_sig_abs_vol(c) for c in candidates]
    raw_2b   = [c.relative_volume for c in candidates]
    raw_2c_p = [_sig_pct_above(c) for c in candidates]
    raw_2c_s = [_sig_slope(c) for c in candidates]
    raw_div  = [c.dividend_yield * 10 for c in candidates]

    n_2a, n_2b, n_2c_p, n_2c_s, n_div = (
        _norm(raw_2a), _norm(raw_2b), _norm(raw_2c_p),
        _norm(raw_2c_s), _norm(raw_div),
    )

    w_2a  = weights.get("abs_volume", 1.0)
    w_2b  = weights.get("rel_volume", 1.0)
    w_2cp = weights.get("pct_above_sma", 1.0)
    w_2cs = weights.get("sma_slope", 1.0)
    w_div = weights.get("div_yield", 1.0)

    for i, c in enumerate(candidates):
        c.rank_score = round(
            w_2a * n_2a[i]
            + w_2b * n_2b[i]
            + w_2cp * n_2c_p[i]
            + w_2cs * n_2c_s[i]
            + w_div * n_div[i],
            4,
        )


# ---------------------------------------------------------------------------
# Screener
# ---------------------------------------------------------------------------

class PositionScreener:
    """'Alpha Hunter' Drop & Pop screener — no LLM calls, pure math."""

    def __init__(self, config_path: str = "config.yaml"):
        cfg = _load_config(config_path)
        self.min_market_cap = cfg.get("min_market_cap_usd", 500_000_000)
        self.drop_min = cfg.get("drop_from_high_min_pct", 0.15)
        self.drop_max = cfg.get("drop_from_high_max_pct", 0.40)
        self.pop_sma_period = cfg.get("pop_sma_period", 20)
        self.pop_slope_lookback = cfg.get("pop_slope_lookback", 5)
        self.min_rel_vol = cfg.get("min_relative_volume", 1.5)
        self.min_avg_volume = cfg.get("min_avg_volume", _DEFAULT_MIN_AVG_VOLUME)
        self.max_div_yield = cfg.get("max_div_yield_pct", 0.20)
        self.max_results = cfg.get("max_results", 5)
        self.markets = cfg.get("universe", ["us", "eu"])
        self.score_weights = cfg.get("score_weights", {})
        self._stats = PipelineStats()

    # ------------------------------------------------------------------
    # Holiday gate
    # ------------------------------------------------------------------

    def _any_market_open_today(self) -> bool:
        """Return True if at least one configured exchange has a session today."""
        today = dt.date.today()
        for market in self.markets:
            for mic in _MARKET_EXCHANGE_MAP.get(market, []):
                try:
                    cal = xcals.get_calendar(mic)
                    if cal.is_session(today):
                        return True
                except Exception:
                    logger.warning("Could not check calendar for %s", mic)
        return False

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def run(self) -> list[ScreenerResult]:
        """Execute the full Drop & Pop screening pipeline."""
        t0 = time.monotonic()
        self._stats = PipelineStats()

        # 0. Holiday gate — skip if all configured exchanges are closed today
        if not self._any_market_open_today():
            logger.info(
                "All configured exchanges are closed today — skipping screener"
            )
            return []

        # 1. Load universe
        tickers = _load_universe(self.markets)
        if not tickers:
            logger.warning("Empty universe — returning []")
            return []

        self._stats.universe_size = len(tickers)

        # 2. Stage 1: Daily 1y data (delta-cached) → Drop filter
        daily_1y = self._load_daily_cache(tickers)

        drop_survivors = self._apply_drop_filter(tickers, daily_1y)
        self._stats.dropped_stage1_no_drop = len(tickers) - len(drop_survivors)
        logger.info(
            "Stage 1 done: %d tickers in the %.0f–%.0f%% drop zone (dropped %d)",
            len(drop_survivors), self.drop_min * 100, self.drop_max * 100,
            self._stats.dropped_stage1_no_drop,
        )

        if not drop_survivors:
            return self._finish([], t0)

        # 3. Stage 2: Daily 3mo data → Pop filter + market cap
        logger.info(
            "Stage 2: Downloading daily data for %d Drop survivors …",
            len(drop_survivors),
        )
        daily = self._download_chunked(
            drop_survivors, period="3mo", interval="1d"
        )
        if daily.empty:
            logger.warning("No daily data — returning []")
            return self._finish([], t0)

        candidates = self._apply_pop_and_cap(drop_survivors, daily, daily_1y)

        # 4. Rank
        ranked = self._rank_candidates(candidates)
        return self._finish(ranked, t0)

    # ------------------------------------------------------------------
    # Download
    # ------------------------------------------------------------------

    def _download_chunked(
        self,
        tickers: list[str],
        period: str,
        interval: str,
        chunk_size: int = 150,
    ) -> pd.DataFrame:
        """
        Batch-download OHLCV in chunks.

        Adaptive inter-chunk sleep: starts at 2 s, doubles after each
        rate-limit hit, resets to 2 s after three clean chunks in a row.
        """
        frames: list[pd.DataFrame] = []
        inter_chunk_sleep = 2.0
        clean_streak = 0

        for i in range(0, len(tickers), chunk_size):
            chunk = tickers[i : i + chunk_size]
            data, rate_limited = self._download_chunk_with_retry(chunk, period, interval)

            if rate_limited:
                inter_chunk_sleep = min(inter_chunk_sleep * 2, 120.0)
                clean_streak = 0
            else:
                clean_streak += 1
                if clean_streak >= 3:
                    inter_chunk_sleep = max(2.0, inter_chunk_sleep / 2)
                    clean_streak = 0

            if data is not None:
                frames.append(data)
                logger.info(
                    "  Chunk %d–%d: %d tickers (next sleep %.0fs)",
                    i, i + len(chunk), len(chunk), inter_chunk_sleep,
                )

            if i + chunk_size < len(tickers):
                time.sleep(inter_chunk_sleep)

        if not frames:
            return pd.DataFrame()
        return pd.concat(frames, axis=1)

    def _download_chunk_with_retry(
        self,
        chunk: list[str],
        period: str,
        interval: str,
        max_retries: int = 3,
    ) -> tuple[pd.DataFrame | None, bool]:
        """
        Download one chunk.  Returns (DataFrame | None, rate_limited: bool).
        On YFRateLimitError sleeps _RATE_LIMIT_SLEEP_S before retrying.
        On generic transient errors uses short exponential backoff.
        """
        rate_limited = False
        for attempt in range(max_retries):
            try:
                data = yf.download(
                    chunk,
                    period=period,
                    interval=interval,
                    group_by="ticker",
                    threads=False,   # serial requests — less likely to trigger 429
                    progress=False,
                    auto_adjust=True,
                    actions=False,   # skip dividend/split events — avoids YFException on out-of-range dates
                )
                if data.empty:
                    return None, rate_limited

                # Single-ticker download returns flat columns; normalise
                if len(chunk) == 1:
                    data.columns = pd.MultiIndex.from_product(
                        [[chunk[0]], data.columns]
                    )
                return data, rate_limited

            except YFRateLimitError:
                rate_limited = True
                sleep_s = _RATE_LIMIT_SLEEP_S + (attempt * 30)
                logger.warning(
                    "  Yahoo rate-limit hit (attempt %d/%d) — sleeping %ds",
                    attempt + 1, max_retries, sleep_s,
                )
                time.sleep(sleep_s)

            except Exception:
                if attempt < max_retries - 1:
                    backoff = 5 * (2 ** attempt)
                    logger.warning(
                        "  Chunk download failed (attempt %d/%d), retrying in %ds",
                        attempt + 1, max_retries, backoff,
                    )
                    time.sleep(backoff)
                else:
                    logger.warning(
                        "  Chunk download failed after %d attempts — skipping",
                        max_retries, exc_info=True,
                    )
        return None, rate_limited

    # ------------------------------------------------------------------
    # Daily OHLCV delta cache (Stage 1)
    # ------------------------------------------------------------------

    def _load_daily_cache(self, tickers: list[str]) -> pd.DataFrame:
        """
        Load/update the persistent daily OHLCV cache for Stage 1.

        Delta update rule:
        - New tickers: fetch full 1y daily history.
        - Existing tickers: fetch only the missing days since last cached date.
        - Result: a MultiIndex DataFrame with (ticker, OHLCV) columns.
        """
        _CACHE_DIR.mkdir(parents=True, exist_ok=True)
        cached_df: pd.DataFrame | None = None

        if _DAILY_CACHE_PATH.exists():
            try:
                cached_df = pd.read_parquet(_DAILY_CACHE_PATH)
                logger.info(
                    "Daily cache loaded: %d rows, %d tickers",
                    len(cached_df),
                    len(cached_df.columns.get_level_values(0).unique())
                    if hasattr(cached_df.columns, "levels") else 0,
                )
            except Exception:
                logger.warning("Daily cache corrupted — full re-download")
                cached_df = None

        ticker_set = set(tickers)
        today = pd.Timestamp.today().normalize()

        # Determine which tickers need full download vs delta
        if cached_df is not None and hasattr(cached_df.columns, "levels"):
            cached_tickers = set(cached_df.columns.get_level_values(0).unique())
            new_tickers = [t for t in tickers if t not in cached_tickers]
            # Delta tickers: existing tickers (may or may not need an update)
            delta_tickers = [t for t in tickers if t in cached_tickers]

            # Find the most recent date in the cache
            last_cached_date = cached_df.index.max()
            cache_is_fresh = pd.Timestamp(last_cached_date).normalize() >= today

            # Only skip all work if the cache covers every requested ticker
            # and is already up-to-date.
            if cache_is_fresh and not new_tickers:
                logger.info("Daily cache is up-to-date — skipping download")
                available = [t for t in tickers if t in cached_tickers]
                return cached_df[available] if available else pd.DataFrame()

            # If cache is fresh but new tickers arrived (SEC EDGAR added new
            # members since last universe refresh), fall through so they get
            # downloaded while existing tickers are served from cache.
            if cache_is_fresh:
                logger.info(
                    "Daily cache is up-to-date for existing tickers; "
                    "downloading %d new ticker(s)",
                    len(new_tickers),
                )
        else:
            new_tickers = tickers
            delta_tickers = []
            cached_df = None

        frames: list[pd.DataFrame] = []

        # Full download for new tickers
        if new_tickers:
            logger.info(
                "Stage 1: Downloading full 1y daily data for %d new tickers …",
                len(new_tickers),
            )
            new_data = self._download_chunked(
                new_tickers, period="1y", interval="1d"
            )
            if not new_data.empty:
                frames.append(new_data)

        # Delta download for existing tickers
        if delta_tickers:
            last_date = cached_df.index.max()
            # Calculate how many days to fetch
            days_missing = (today - pd.Timestamp(last_date)).days
            if days_missing <= 0:
                # Cache is current — just reuse
                frames.append(cached_df[delta_tickers])
            elif days_missing <= 5:
                period_str = "5d"
                logger.info(
                    "Stage 1: Delta-updating %d cached tickers (%d days missing) …",
                    len(delta_tickers), days_missing,
                )
                delta_data = self._download_chunked(
                    delta_tickers, period=period_str, interval="1d"
                )
                # Merge: take cached data + append new rows
                if not delta_data.empty:
                    old = cached_df[delta_tickers]
                    merged = pd.concat([old, delta_data])
                    merged = merged[~merged.index.duplicated(keep="last")]
                    merged.sort_index(inplace=True)
                    # Trim to ~1 year (252 trading days + buffer)
                    cutoff = today - pd.Timedelta(days=370)
                    merged = merged[merged.index >= cutoff]
                    frames.append(merged)
                else:
                    frames.append(cached_df[delta_tickers])
            else:
                # More than 5 days stale — re-download full 1y
                logger.info(
                    "Stage 1: Cache is %d days stale for %d tickers — full re-download",
                    days_missing, len(delta_tickers),
                )
                refreshed = self._download_chunked(
                    delta_tickers, period="1y", interval="1d"
                )
                if not refreshed.empty:
                    frames.append(refreshed)
                else:
                    frames.append(cached_df[delta_tickers])

        if not frames:
            return pd.DataFrame()

        result = pd.concat(frames, axis=1)
        # Deduplicate columns (in case of overlap)
        result = result.loc[:, ~result.columns.duplicated()]

        # Persist updated cache
        try:
            result.to_parquet(_DAILY_CACHE_PATH)
            logger.info("Daily cache saved: %d rows", len(result))
        except Exception:
            logger.warning("Failed to write daily cache", exc_info=True)

        return result

    # ------------------------------------------------------------------

    def _apply_drop_filter(
        self, tickers: list[str], daily_1y: pd.DataFrame
    ) -> list[str]:
        """Keep tickers that have dropped 15–40% from their 52-week high.

        Uses daily 1y data from the persistent cache for precise high detection.
        """
        survivors: list[str] = []

        for ticker in tickers:
            try:
                close = (
                    daily_1y[ticker]["Close"].dropna().values.astype(np.float64)
                )
                if len(close) < 20:  # need at least ~1 month of daily data
                    continue

                high_52w = np.max(close)
                if high_52w <= 0:
                    continue

                drop_pct = (high_52w - close[-1]) / high_52w
                if self.drop_min <= drop_pct <= self.drop_max:
                    survivors.append(ticker)
            except (KeyError, TypeError, IndexError):
                continue

        return survivors

    # ------------------------------------------------------------------
    # Stage 2 — Pop filter + market cap
    # ------------------------------------------------------------------

    def _apply_pop_and_cap(
        self,
        tickers: list[str],
        daily: pd.DataFrame,
        daily_1y: pd.DataFrame,
    ) -> list[ScreenerResult]:
        """Apply recovery-uptrend filter and market-cap gate."""
        # Pre-fetch fundamentals for all survivors in batch to avoid
        # per-ticker HTTP calls inside _evaluate_pop_candidate.
        self._fundamentals_cache = self._batch_fetch_fundamentals(tickers)

        results: list[ScreenerResult] = []
        for ticker in tickers:
            try:
                result = self._evaluate_pop_candidate(ticker, daily, daily_1y)
                if result is not None:
                    results.append(result)
            except Exception:
                logger.debug("Skipping %s", ticker, exc_info=True)

        self._fundamentals_cache = {}
        return results

    def _batch_fetch_fundamentals(
        self, tickers: list[str]
    ) -> dict[str, dict]:
        """
        Fetch market_cap and dividend_yield for a list of tickers.

        Uses yf.Tickers for shared session setup, but makes individual
        attribute accesses with a small sleep between each to avoid
        hammering Yahoo.  Only fetches .info (for dividend yield) for
        tickers that pass the market-cap threshold.
        """
        result: dict[str, dict] = {}
        if not tickers:
            return result

        logger.info("Fetching fundamentals for %d Stage-2 survivors …", len(tickers))
        yt = yf.Tickers(" ".join(tickers))

        for ticker in tickers:
            try:
                t = yt.tickers.get(ticker) or yf.Ticker(ticker)
                fi = t.fast_info
                mc = getattr(fi, "market_cap", None)
                dy = 0.0

                if mc and mc >= self.min_market_cap:
                    try:
                        full = t.info
                        dy = float(full.get("dividendYield") or 0)
                    except YFRateLimitError:
                        logger.warning(
                            "Rate-limited fetching .info for %s — using yield=0", ticker
                        )
                        time.sleep(_RATE_LIMIT_SLEEP_S)
                    except Exception:
                        pass

                result[ticker] = {"market_cap": mc, "dividend_yield": dy}
            except YFRateLimitError:
                logger.warning(
                    "Rate-limited on fast_info for %s — sleeping %ds",
                    ticker, _RATE_LIMIT_SLEEP_S,
                )
                time.sleep(_RATE_LIMIT_SLEEP_S)
                result[ticker] = {"market_cap": None, "dividend_yield": 0.0}
            except Exception:
                result[ticker] = {"market_cap": None, "dividend_yield": 0.0}

            time.sleep(0.25)  # pace individual fast_info calls

        logger.info(
            "Fundamentals fetched: %d/%d tickers have market-cap data",
            sum(1 for v in result.values() if v["market_cap"]),
            len(tickers),
        )
        return result

    def _evaluate_pop_candidate(
        self,
        ticker: str,
        daily: pd.DataFrame,
        daily_1y: pd.DataFrame,
    ) -> ScreenerResult | None:
        """Evaluate a single Drop survivor for Pop + market cap.

        Gate order:
          1. SMA trend check (Stage 2c)
          2. Absolute volume floor (Stage 2a) — forgiving on bad data
          3. Relative volume multiplier (Stage 2b) — forgiving on bad data
          4. Market cap / fundamentals (Stage 3)
        """

        # Extract daily OHLCV
        try:
            df = daily[ticker].dropna(subset=["Close"])
        except (KeyError, TypeError):
            return None

        close = df["Close"].values.astype(np.float64)
        volume = df["Volume"].values.astype(np.float64)

        min_len = self.pop_sma_period + self.pop_slope_lookback
        if len(close) < min_len:
            return None

        last_close = close[-1]

        # --- Stage 2c: Price > 20-day SMA with positive slope ---
        sma = talib.SMA(close, timeperiod=self.pop_sma_period)
        sma_now = sma[-1]
        sma_prev = sma[-(1 + self.pop_slope_lookback)]

        if np.isnan(sma_now) or np.isnan(sma_prev):
            self._stats.dropped_stage2c_sma_trend += 1
            return None
        if last_close <= sma_now:
            self._stats.dropped_stage2c_sma_trend += 1
            return None

        sma_slope = sma_now - sma_prev
        if sma_slope <= 0:
            self._stats.dropped_stage2c_sma_trend += 1
            return None

        # --- Volume checks (forgiving: bypass on bad data) ---
        volume_bypassed = False
        rel_vol = 0.0
        avg_vol_20 = 0.0

        valid_vol = volume[np.isfinite(volume)]
        if len(valid_vol) < 20 or np.all(valid_vol[-20:] == 0):
            # Corrupted / missing volume data → bypass volume gates
            volume_bypassed = True
            self._stats.volume_bypassed += 1
            logger.debug(
                "%s: volume data insufficient/corrupt — bypassing volume gates",
                ticker,
            )
        else:
            avg_vol_20 = float(np.mean(valid_vol[-20:]))

            # Stage 2a: Absolute liquidity floor
            if avg_vol_20 < self.min_avg_volume:
                self._stats.dropped_stage2a_abs_volume += 1
                return None

            # Stage 2b: Relative volume multiplier
            rel_vol = float(valid_vol[-1]) / avg_vol_20
            if rel_vol < self.min_rel_vol:
                self._stats.dropped_stage2b_rel_volume += 1
                return None

        # --- Stage 3: Market cap + dividend yield ---
        cached = getattr(self, "_fundamentals_cache", {}).get(ticker)
        if cached is not None:
            market_cap = cached.get("market_cap")
            dividend_yield = cached.get("dividend_yield", 0.0)
        else:
            # Cache miss — fetch individually with a short sleep to limit rate
            time.sleep(0.3)
            try:
                fi = yf.Ticker(ticker).fast_info
                market_cap = getattr(fi, "market_cap", None)
            except YFRateLimitError:
                logger.warning("Rate-limited on fast_info for %s — skipping", ticker)
                self._stats.dropped_stage3_fundamentals += 1
                return None
            except Exception:
                market_cap = None

            dividend_yield = 0.0
            if market_cap and market_cap >= self.min_market_cap:
                try:
                    time.sleep(0.3)
                    full_info = yf.Ticker(ticker).info
                    dividend_yield = float(full_info.get("dividendYield") or 0)
                except YFRateLimitError:
                    logger.warning("Rate-limited on .info for %s — using yield=0", ticker)
                except Exception:
                    pass

        if market_cap is None or market_cap < self.min_market_cap:
            self._stats.dropped_stage3_fundamentals += 1
            return None

        # Reject suspiciously high dividend yields (data error or liquidating distribution)
        if dividend_yield > self.max_div_yield:
            logger.debug(
                "%s: dividend yield %.2f%% exceeds cap %.2f%% — skipped",
                ticker, dividend_yield * 100, self.max_div_yield * 100,
            )
            self._stats.dropped_stage3_fundamentals += 1
            return None

        # --- Drop % from daily 1y data ---
        try:
            d1y_close = (
                daily_1y[ticker]["Close"].dropna().values.astype(np.float64)
            )
            high_52w = np.max(d1y_close)
            drop_pct = (
                (high_52w - last_close) / high_52w if high_52w > 0 else 0
            )
        except (KeyError, TypeError):
            drop_pct = 0.0

        name = ticker  # fast_info.name unreliable; use ticker symbol

        pct_above = (last_close - sma_now) / sma_now if sma_now > 0 else 0.0

        return ScreenerResult(
            ticker=ticker,
            name=name,
            price=round(last_close, 2),
            market_cap=market_cap,
            relative_volume=round(rel_vol, 2),
            drop_from_high_pct=round(drop_pct, 4),
            sma_value=round(sma_now, 2),
            sma_slope=round(sma_slope, 4),
            dividend_yield=round(dividend_yield, 4),
            pct_above_sma=round(pct_above, 6),
            avg_vol_20=round(avg_vol_20, 0),
        )

    # ------------------------------------------------------------------
    # Ranking  (multi-gate scoring — validated in backtest v5)
    # ------------------------------------------------------------------

    def _rank_candidates(
        self, candidates: list[ScreenerResult]
    ) -> list[ScreenerResult]:
        """
        Score using all four Stage-2 gate signals, cross-sectionally
        min-max normalised to [0,1] before weighting.

        Signals:
          abs_volume    Gate 2a: log1p(avg_vol_20 / min_avg_volume)
          rel_volume    Gate 2b: today_vol / avg_vol_20
          pct_above_sma Gate 2c: (price - SMA) / SMA
          sma_slope     Gate 2c: SMA slope / SMA value (% momentum)
          div_yield     Income:  dividend_yield × 10

        Weights are configurable via config.yaml → screener.score_weights.
        """
        _score_candidates(
            candidates, self.score_weights, self.min_avg_volume
        )
        candidates.sort(key=lambda c: c.rank_score, reverse=True)
        return candidates[: self.max_results]

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _finish(
        self,
        results: list[ScreenerResult],
        t0: float,
    ) -> list[ScreenerResult]:
        elapsed = time.monotonic() - t0
        self._stats.final_candidates = len(results)

        # Pipeline telemetry summary
        s = self._stats
        logger.info(
            "Screener complete: %d candidates from %d tickers in %.1fs",
            len(results), s.universe_size, elapsed,
        )
        summary = (
            "\n--- Drop & Pop Pipeline Summary ---\n"
            f"[+] Starting Universe: {s.universe_size} tickers\n"
            f"[-] Dropped Stage 1 (Not in 15-40%% Drop Zone): {s.dropped_stage1_no_drop}\n"
            f"[-] Dropped Stage 2a (Failed Absolute Liquidity Floor): {s.dropped_stage2a_abs_volume}\n"
            f"[-] Dropped Stage 2b (Failed Relative Volume Test): {s.dropped_stage2b_rel_volume}\n"
            f"[-] Dropped Stage 2c (Failed SMA Trend): {s.dropped_stage2c_sma_trend}\n"
            f"[-] Dropped Stage 3 (Market Cap / Fundamentals): {s.dropped_stage3_fundamentals}\n"
            f"[!] Volume Rule Bypassed (Data Errors): {s.volume_bypassed} tickers\n"
            f"[=] Final Candidates: {s.final_candidates}\n"
            "-----------------------------------"
        )
        logger.info(summary)
        return results


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s  %(name)s  %(message)s",
    )
    screener = PositionScreener()
    results = screener.run()
    if not results:
        print("No Drop & Pop candidates found today.")
    else:
        print(f"\n{'─' * 90}")
        print(f"  DROP & POP CANDIDATES  ({len(results)} found)")
        print(f"{'─' * 90}")
        for i, r in enumerate(results, 1):
            yield_str = f"  yield={r.dividend_yield:.1%}" if r.dividend_yield > 0 else ""
            print(
                f"  {i}. {r.ticker:8s}  ${r.price:>8.2f}  "
                f"cap=${r.market_cap / 1e9:.1f}B  "
                f"relVol={r.relative_volume:.2f}x  "
                f"drop={r.drop_from_high_pct:.1%}  "
                f"SMA({screener.pop_sma_period})={r.sma_value:.2f}  "
                f"slope={r.sma_slope:+.2f}"
                f"{yield_str}"
            )
        print(f"{'─' * 90}")
