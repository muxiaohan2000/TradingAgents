"""
aegis/brain.py — Position-Trading wrapper around TradingAgentsGraph

Thin async interface that:
  1. Builds a TradingAgentsGraph with Aegis config overrides
  2. Runs propagate() in a thread executor (never blocks the event loop)
  3. Parses the full state into a structured ResearchResult
  4. Persists the thesis to the rationales table
  5. Exposes reflect() for post-trade learning
  6. (Phase 7) Queries OpenSpace for evolved skills pre/post research
"""

from __future__ import annotations

import asyncio
import logging
import math
from dataclasses import dataclass, field
from datetime import date

import numpy as np
import talib
import yfinance as yf
import aiosqlite

from tradingagents.default_config import DEFAULT_CONFIG
from tradingagents.graph.trading_graph import TradingAgentsGraph

from . import database as db
from . import price_cache

log = logging.getLogger("aegis.brain")


# ─────────────────────────────────────────────────────────────────────────────
# Result dataclass
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class ResearchResult:
    """Structured output consumed by Telegram gate and execution engine."""

    ticker: str
    signal: str                          # BUY | OVERWEIGHT | HOLD | UNDERWEIGHT | SELL
    thesis_md: str                       # formatted Position Thesis markdown
    bull_score: int                      # 0–10
    bear_score: int                      # 0–10
    price_ctx: PriceContext | None       # deterministic price data (None on failure)
    raw_state: dict = field(repr=False)  # full Tauric state for audit
    swap_suggestion: "SwapSuggestion | None" = None  # Phase 9: swap rotation proposal


@dataclass
class PriceContext:
    """
    Deterministic (zero-LLM) price intelligence derived from yfinance.
    Computed concurrently with the Tauric LLM pipeline (~2 s vs 3-10 min).
    """

    # ── Current state ─────────────────────────────────────────────────────
    current_price: float
    avg_price_1y: float
    high_1y: float
    low_1y: float
    drop_from_high_pct: float           # (high_1y - current) / high_1y

    # ── 5-year context ────────────────────────────────────────────────────
    price_5y_low: float
    price_5y_high: float
    price_narrative: str                # human-readable 3-sentence summary

    # ── Recovery stage ────────────────────────────────────────────────────
    stage: str                          # "Early Pop" | "Mid Recovery" | "Near High"
    stage_detail: str                   # one-liner for the stage

    # ── Entry plan (3 tranches) ───────────────────────────────────────────
    entry_t1: float                     # T1: market order at current price
    entry_t2: float                     # T2: limit at 20-day low (support)
    entry_t3: float                     # T3: limit at 20-day high (breakout)

    # ── Exit targets ──────────────────────────────────────────────────────
    exit_t1_price: float                # +exit_target_1_pct from T1
    exit_t2_price: float                # +exit_target_2_pct from T1
    exit_t1_pct: float                  # e.g. 0.25
    exit_t2_pct: float                  # e.g. 0.55
    exit_t1_eta_weeks: int              # weeks to first sell (data-driven)


# ─────────────────────────────────────────────────────────────────────────────
# Price context computation  (blocking — call via run_in_executor)
# ─────────────────────────────────────────────────────────────────────────────

_DEFAULT_EXIT_T1_PCT = 0.25
_DEFAULT_EXIT_T2_PCT = 0.55


def _compute_price_context(
    ticker: str,
    exit_t1_pct: float = _DEFAULT_EXIT_T1_PCT,
    exit_t2_pct: float = _DEFAULT_EXIT_T2_PCT,
) -> PriceContext | None:
    """
    Compute all deterministic price fields from cached yfinance data.

    Uses the shared ``daily_ohlcv_cache.parquet`` (1y) for SMA, entry/exit,
    52-week stats, and ``brain_5y_cache.parquet`` (5y Close) for the
    5-year high/low narrative.

    Falls back to a direct yfinance download only when both caches miss
    (e.g. exotic ticker not in screener universe).
    Returns None when data is insufficient (caller shows "data unavailable").
    """
    # ── 1y data from shared cache ─────────────────────────────────────────
    close_1y_series: "pd.Series | None" = None
    try:
        daily_df = price_cache.read_daily_cache([ticker], min_days=252)
        if not daily_df.empty and hasattr(daily_df.columns, "levels"):
            if ticker in daily_df.columns.get_level_values(0):
                close_1y_series = daily_df[ticker]["Close"].dropna()
    except Exception:
        log.debug("PriceContext: daily cache read failed for %s", ticker, exc_info=True)

    # ── 5y data from 5y cache ─────────────────────────────────────────────
    close_5y_series: "pd.Series | None" = None
    try:
        close_5y_series = price_cache.read_5y_cache(ticker)
    except Exception:
        log.debug("PriceContext: 5y cache read failed for %s", ticker, exc_info=True)

    # ── Fallback: direct yfinance if both caches failed ───────────────────
    if close_1y_series is None or close_1y_series.empty:
        log.info("PriceContext: cache miss for %s — falling back to yfinance 5y download", ticker)
        try:
            raw = yf.download(
                ticker, period="5y", interval="1d", progress=False, auto_adjust=True,
            )
        except Exception:
            log.exception("PriceContext: yfinance fallback failed for %s", ticker)
            return None

        if raw is None or raw.empty or len(raw) < 20:
            log.warning("PriceContext: insufficient history for %s", ticker)
            return None

        if hasattr(raw.columns, "levels"):
            raw.columns = raw.columns.get_level_values(0)

        close_all = raw["Close"].dropna().astype(float)
        if close_all.empty:
            return None

        close_5y_series = close_all
        close_1y_series = close_all.iloc[-252:] if len(close_all) >= 252 else close_all

    # ── Construct close arrays ────────────────────────────────────────────
    import pandas as pd  # local import to avoid circular at module level

    close_1y = close_1y_series.astype(float)
    if len(close_1y) < 20:
        log.warning("PriceContext: insufficient 1y history for %s (%d rows)", ticker, len(close_1y))
        return None

    # Use 5y data if available; otherwise fall back to 1y for the narrative
    if close_5y_series is not None and not close_5y_series.empty:
        close_5y = close_5y_series.astype(float)
    else:
        close_5y = close_1y  # degrade gracefully

    # ── 5-year ────────────────────────────────────────────────────────────
    price_5y_low = float(close_5y.min())
    price_5y_high = float(close_5y.max())
    current_price = float(close_1y.iloc[-1])

    # ── 52-week (1-year) ──────────────────────────────────────────────────
    avg_price_1y = float(close_1y.mean())
    high_1y = float(close_1y.max())
    low_1y = float(close_1y.min())
    drop_from_high_pct = (high_1y - current_price) / high_1y if high_1y > 0 else 0.0

    # ── Recovery stage via SMA(20) ────────────────────────────────────────
    close_arr = close_1y.values.astype(float)
    sma20 = talib.SMA(close_arr, timeperiod=20)
    sma_now = float(sma20[-1]) if not np.isnan(sma20[-1]) else current_price

    sma_recent = sma20[-6:]
    valid_sma = sma_recent[~np.isnan(sma_recent)]
    if len(valid_sma) >= 2:
        sma_slope_pct = float((valid_sma[-1] - valid_sma[0]) / valid_sma[0])
    else:
        sma_slope_pct = 0.0

    pct_above_sma = (current_price - sma_now) / sma_now if sma_now > 0 else 0.0

    if pct_above_sma < 0.03 and sma_slope_pct < 0.01:
        stage = "Early Pop"
        stage_detail = (
            f"Price just crossed above SMA(20) = ${sma_now:.2f} "
            f"— dip-buying opportunity in early stages"
        )
    elif drop_from_high_pct > 0.10:
        stage = "Mid Recovery"
        stage_detail = (
            f"Price {pct_above_sma:.1%} above SMA(20); "
            f"still {drop_from_high_pct:.1%} below 52-week high — uptrend building"
        )
    else:
        stage = "Near High"
        stage_detail = (
            f"Only {drop_from_high_pct:.1%} below 52-week high "
            f"— late-stage recovery; breakout watch"
        )

    # ── Entry tranches ────────────────────────────────────────────────────
    entry_t1 = round(current_price, 2)
    close_20d = close_1y.iloc[-20:]
    entry_t2 = round(float(close_20d.min()), 2)              # 20-day low
    entry_t3 = round(float(close_20d.max()), 2)              # 20-day high

    # ── Exit targets ──────────────────────────────────────────────────────
    exit_t1_price = round(entry_t1 * (1 + exit_t1_pct), 2)
    exit_t2_price = round(entry_t1 * (1 + exit_t2_pct), 2)

    # ── ETA for first exit (data-driven) ──────────────────────────────────
    if len(close_20d) >= 2:
        total_4w_return = float(close_20d.iloc[-1]) / float(close_20d.iloc[0]) - 1
        weekly_return = (1 + total_4w_return) ** (1 / 4) - 1
    else:
        weekly_return = 0.0

    if weekly_return > 0.001:
        raw_eta = math.ceil(exit_t1_pct / weekly_return)
        exit_t1_eta_weeks = min(max(raw_eta, 2), 78)         # clamp 2w – 18mo
    else:
        eta_map = {"Early Pop": 52, "Mid Recovery": 32, "Near High": 16}
        exit_t1_eta_weeks = eta_map.get(stage, 52)

    # ── 5-year narrative ──────────────────────────────────────────────────
    pct_from_5y_low = (current_price - price_5y_low) / price_5y_low if price_5y_low > 0 else 0.0
    price_narrative = (
        f"{ticker} traded between ${price_5y_low:.2f} and ${price_5y_high:.2f} "
        f"over the past 5 years. "
        f"The 52-week average close is ${avg_price_1y:.2f}; today at ${current_price:.2f} "
        f"({'above' if current_price >= avg_price_1y else 'below'} the yearly average "
        f"by {abs(current_price - avg_price_1y) / avg_price_1y:.1%}). "
        f"Currently {drop_from_high_pct:.1%} below its 52-week high of ${high_1y:.2f} "
        f"and {pct_from_5y_low:.0%} above its 5-year low."
    )

    return PriceContext(
        current_price=current_price,
        avg_price_1y=round(avg_price_1y, 2),
        high_1y=round(high_1y, 2),
        low_1y=round(low_1y, 2),
        drop_from_high_pct=round(drop_from_high_pct, 4),
        price_5y_low=round(price_5y_low, 2),
        price_5y_high=round(price_5y_high, 2),
        price_narrative=price_narrative,
        stage=stage,
        stage_detail=stage_detail,
        entry_t1=entry_t1,
        entry_t2=entry_t2,
        entry_t3=entry_t3,
        exit_t1_price=exit_t1_price,
        exit_t2_price=exit_t2_price,
        exit_t1_pct=exit_t1_pct,
        exit_t2_pct=exit_t2_pct,
        exit_t1_eta_weeks=exit_t1_eta_weeks,
    )


# ─────────────────────────────────────────────────────────────────────────────
# Portfolio context builder (Phase 8)
# ─────────────────────────────────────────────────────────────────────────────

def _build_portfolio_context(
    positions: list[dict],
    nlv: float,
    execution_cfg: dict,
    pending_capital: dict[str, float] | None = None,
) -> str:
    """
    Format live T212 portfolio data into a plain-text summary for the
    Trader and Portfolio Manager agents.

    Returns ``""`` when positions list is empty or NLV is zero
    (brain runs without context — same as pre-Phase 8 behaviour).

    ``pending_capital`` is a {ticker: committed_EUR} dict of capital locked
    in resting limit buy orders (T2/T3 that have not yet filled).  When
    provided, it is deducted from available_cash so the LLM sees the true
    free cash, not the inflated figure that ignores pending orders.
    """
    if nlv <= 0:
        return ""

    pos_pct = float(execution_cfg.get("position_size_pct", 0.10))
    pos_max = float(execution_cfg.get("position_size_max", 5000.0))
    max_position = min(nlv * pos_pct, pos_max)

    # Aggregate per-position details
    lines: list[str] = []
    sector_totals: dict[str, float] = {}
    total_allocated = 0.0

    for pos in positions:
        ticker = pos.get("ticker", "???")
        value = float(pos.get("currentValue", 0) or 0)
        ppl = float(pos.get("ppl", 0) or 0)  # profit/loss
        qty = float(pos.get("quantity", 0) or 0)
        avg_price = float(pos.get("averagePrice", 0) or 0)

        pct_of_nlv = (value / nlv * 100) if nlv > 0 else 0
        pnl_pct = (ppl / (value - ppl) * 100) if (value - ppl) != 0 else 0
        total_allocated += value

        # Best-effort sector from T212 data (may not be present)
        sector = pos.get("sector", "Unknown")
        sector_totals[sector] = sector_totals.get(sector, 0) + value

        lines.append(
            f"  • {ticker} — €{value:,.0f} ({pct_of_nlv:.1f}% of NLV) "
            f"— P&L: {pnl_pct:+.1f}% — Sector: {sector}"
        )

    allocated_pct = (total_allocated / nlv * 100) if nlv > 0 else 0
    available = nlv - total_allocated

    # Deduct capital committed in resting limit buy orders (T2/T3 not yet filled)
    total_pending = sum((pending_capital or {}).values())
    truly_available = max(available - total_pending, 0.0)

    # Sector exposure lines
    sector_lines = []
    for sector, val in sorted(sector_totals.items(), key=lambda x: -x[1]):
        sector_lines.append(f"{sector} {val / nlv * 100:.1f}%")

    parts = [
        f"Portfolio Summary (live):",
        f"- NLV: €{nlv:,.0f}",
        f"- Allocated: €{total_allocated:,.0f} ({allocated_pct:.0f}%) across {len(positions)} position(s)",
        f"- Available capital: €{truly_available:,.0f} ({truly_available / nlv * 100:.0f}%)",
        f"- Max position size (config): €{max_position:,.0f} ({pos_pct:.0%} of NLV, cap €{pos_max:,.0f})",
    ]
    if total_pending > 0:
        parts.append(
            f"- Capital in resting limit orders (T2/T3 pending fills): €{total_pending:,.0f}"
            f" — NOT available for new trades"
        )
    if lines:
        parts.append("- Holdings:")
        parts.extend(lines)
    if sector_lines:
        parts.append(f"- Sector exposure: {', '.join(sector_lines)}")

    return "\n".join(parts)


# ─────────────────────────────────────────────────────────────────────────────
# Swap suggestion (Phase 9)
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class SwapSuggestion:
    """Deterministic swap proposal: sell an existing position to fund a new one."""

    # ── What to sell ──────────────────────────────────────────────
    sell_ticker: str
    sell_qty: float                   # shares to sell (full position or partial)
    sell_current_price: float         # live market price at computation time
    sell_avg_price: float             # average cost basis from T212
    sell_pnl_pct: float              # unrealised P&L % (>= swap_min_profit_pct)
    sell_proceeds: float             # estimated cash freed: sell_qty × sell_current_price

    # ── What to buy ───────────────────────────────────────────────
    buy_ticker: str
    buy_capital: float               # capital allocated to new position (≤ sell_proceeds)

    # ── Why ───────────────────────────────────────────────────────
    reason: str                       # human-readable one-liner


def _compute_swap_suggestion(
    new_ticker: str,
    required_capital: float,
    available_cash: float,
    positions: list[dict],
    swap_min_profit_pct: float = 0.05,
    swap_prefer_same_sector: bool = True,
    new_ticker_sector: str = "",
) -> SwapSuggestion | None:
    """
    Deterministic candidate selection for swap rotation (zero LLM).

    Returns None when no swap is needed (enough cash) or when no position
    meets the minimum profit threshold.
    """
    if available_cash >= required_capital:
        return None

    shortfall = required_capital - available_cash

    # Build list of swap-eligible positions
    candidates: list[dict] = []
    for pos in positions:
        ticker = pos.get("ticker", "")
        if not ticker or ticker == new_ticker:
            continue

        qty = float(pos.get("quantity", 0) or 0)
        avg_price = float(pos.get("averagePrice", 0) or 0)
        current_price = float(pos.get("currentPrice", 0) or 0)

        if qty <= 0 or avg_price <= 0 or current_price <= 0:
            continue

        pnl_pct = (current_price - avg_price) / avg_price

        # THE KEY GUARD: skip if below minimum profit threshold
        if pnl_pct < swap_min_profit_pct:
            continue

        value = qty * current_price
        sector = pos.get("sector", "Unknown")

        candidates.append({
            "ticker": ticker,
            "qty": qty,
            "avg_price": avg_price,
            "current_price": current_price,
            "pnl_pct": pnl_pct,
            "value": value,
            "sector": sector,
        })

    if not candidates:
        return None

    # Sort: same-sector first (if preferred), then by pnl_pct ascending
    # (sell lowest-profit eligible first, preserving high-performers)
    def _sort_key(c: dict) -> tuple:
        same_sector = 0 if (swap_prefer_same_sector and c["sector"] == new_ticker_sector) else 1
        return (same_sector, c["pnl_pct"])

    candidates.sort(key=_sort_key)

    best = candidates[0]

    # Compute sell quantity to cover the shortfall
    if best["value"] >= shortfall:
        # Partial sell — just enough to cover the shortfall
        import math
        sell_qty = math.ceil(shortfall / best["current_price"])
        sell_qty = min(sell_qty, best["qty"])  # don't exceed holdings
    else:
        # Sell entire position
        sell_qty = best["qty"]

    sell_proceeds = round(sell_qty * best["current_price"], 2)
    buy_capital = min(required_capital, available_cash + sell_proceeds)

    reason = (
        f"Selling {best['ticker']} (P&L: +{best['pnl_pct']:.1%}) "
        f"to free ${sell_proceeds:,.0f} for {new_ticker} entry"
    )
    if swap_prefer_same_sector and best["sector"] == new_ticker_sector:
        reason += f" (same sector: {best['sector']})"

    return SwapSuggestion(
        sell_ticker=best["ticker"],
        sell_qty=sell_qty,
        sell_current_price=best["current_price"],
        sell_avg_price=best["avg_price"],
        sell_pnl_pct=best["pnl_pct"],
        sell_proceeds=sell_proceeds,
        buy_ticker=new_ticker,
        buy_capital=buy_capital,
        reason=reason,
    )


# ─────────────────────────────────────────────────────────────────────────────
# Config builder
# ─────────────────────────────────────────────────────────────────────────────

def _build_tauric_config(brain_cfg: dict) -> dict:
    """Merge brain section from config.yaml into Tauric DEFAULT_CONFIG."""
    cfg = DEFAULT_CONFIG.copy()
    cfg["llm_provider"] = brain_cfg.get("llm_provider", "deepseek")
    cfg["deep_think_llm"] = brain_cfg.get("deep_think_llm", "deepseek-reasoner")
    cfg["quick_think_llm"] = brain_cfg.get("quick_think_llm", "deepseek-chat")
    cfg["max_debate_rounds"] = brain_cfg.get("max_debate_rounds", 2)
    cfg["max_risk_discuss_rounds"] = brain_cfg.get("max_risk_discuss_rounds", 1)
    cfg["output_language"] = brain_cfg.get("output_language", "English")

    backend_url = brain_cfg.get("backend_url")
    if backend_url:
        cfg["backend_url"] = backend_url

    # yfinance for all data — no external API keys required
    cfg["data_vendors"] = {
        "core_stock_apis": "yfinance",
        "technical_indicators": "yfinance",
        "fundamental_data": "yfinance",
        "news_data": "yfinance",
    }
    return cfg


# ─────────────────────────────────────────────────────────────────────────────
# Score extraction
# ─────────────────────────────────────────────────────────────────────────────

# Tauric doesn't produce numerical scores — agents debate in prose.
# We derive bull/bear conviction scores from the final signal rating,
# which is the Portfolio Manager's synthesis of all agent arguments.
_SIGNAL_SCORES: dict[str, tuple[int, int]] = {
    # signal    → (bull, bear)
    "BUY":        (8, 3),
    "OVERWEIGHT":  (7, 4),
    "HOLD":        (5, 5),
    "UNDERWEIGHT": (3, 7),
    "SELL":        (2, 8),
}


def _scores_from_signal(signal: str) -> tuple[int, int]:
    """Return (bull_score, bear_score) derived from the clean signal."""
    return _SIGNAL_SCORES.get(signal.strip().upper(), (5, 5))


# ─────────────────────────────────────────────────────────────────────────────
# Thesis formatter
# ─────────────────────────────────────────────────────────────────────────────

def _format_thesis(
    ticker: str, signal: str, state: dict, pc: PriceContext | None,
) -> str:
    """Build a Markdown Position Thesis from the Tauric state + price context."""

    debate = state.get("investment_debate_state", {})
    risk = state.get("risk_debate_state", {})

    bull_case = debate.get("bull_history", "No bull case available.")
    bear_case = debate.get("bear_history", "No bear case available.")
    judge = debate.get("judge_decision", "")
    risk_discussion = risk.get("history", "")
    final_decision = state.get("final_trade_decision", "")

    bull_score, bear_score = _scores_from_signal(signal)

    # Truncate excessively long sections (some debates run >5k tokens)
    def _cap(text: str, limit: int = 3000) -> str:
        return text[:limit] + "\n\n*(truncated)*" if len(text) > limit else text

    # ── Price Intelligence block ──────────────────────────────────────────
    if pc:
        eta_str = (
            f"~{pc.exit_t1_eta_weeks} weeks"
            if pc.exit_t1_eta_weeks < 78
            else "12+ months"
        )
        price_block = f"""### Price Intelligence
{pc.price_narrative}

| Field | Value |
|---|---|
| **Current Price** | ${pc.current_price:.2f} |
| **52-week Average** | ${pc.avg_price_1y:.2f} |
| **52-week High / Low** | ${pc.high_1y:.2f} / ${pc.low_1y:.2f} |
| **Drop from 52w High** | {pc.drop_from_high_pct:.1%} |
| **Recovery Stage** | {pc.stage} |

**Stage:** {pc.stage_detail}

#### Entry Plan — 3 Tranches
| Tranche | Type | Price | Sizing |
|---|---|---|---|
| T1 | Market — enter now | **${pc.entry_t1:.2f}** | 33% of position |
| T2 | Limit — support dip | **${pc.entry_t2:.2f}** | 33% of position |
| T3 | Limit — breakout confirm | **${pc.entry_t3:.2f}** | 34% of position |

#### Exit Targets
| Target | Price | Return | ETA |
|---|---|---|---|
| **First sell** | **${pc.exit_t1_price:.2f}** | +{pc.exit_t1_pct:.0%} | {eta_str} |
| **Runner exit** | **${pc.exit_t2_price:.2f}** | +{pc.exit_t2_pct:.0%} | Hold |
"""
    else:
        price_block = (
            "### Price Intelligence\n"
            "*Data unavailable — verify manually before trading.*\n"
        )

    return f"""## Position Thesis: {ticker}
**Signal:** {signal}
**Bull Score:** {bull_score}/10 | **Bear Score:** {bear_score}/10

---

{price_block}
---

### The Bull Case
{_cap(bull_case)}

### The Bear Case
{_cap(bear_case)}

### Investment Plan
{_cap(judge)}

### Risk Discussion
{_cap(risk_discussion)}

### Final Decision
{_cap(final_decision)}
"""


# ─────────────────────────────────────────────────────────────────────────────
# Brain class
# ─────────────────────────────────────────────────────────────────────────────

class AegisBrain:
    """Async wrapper around TradingAgentsGraph for position-trading research."""

    def __init__(
        self,
        brain_cfg: dict,
        execution_cfg: dict | None = None,
        openspace: "OpenSpaceClient | None" = None,
    ) -> None:
        tauric_cfg = _build_tauric_config(brain_cfg)
        exec_cfg = execution_cfg or {}
        self._execution_cfg = exec_cfg
        self._exit_t1_pct = float(exec_cfg.get("exit_target_1_pct", _DEFAULT_EXIT_T1_PCT))
        self._exit_t2_pct = float(exec_cfg.get("exit_target_2_pct", _DEFAULT_EXIT_T2_PCT))
        self._openspace = openspace
        log.info(
            "Initialising Tauric graph  provider=%s  deep=%s  quick=%s",
            tauric_cfg["llm_provider"],
            tauric_cfg["deep_think_llm"],
            tauric_cfg["quick_think_llm"],
        )
        self._graph = TradingAgentsGraph(
            selected_analysts=["market", "social", "news", "fundamentals"],
            debug=False,
            config=tauric_cfg,
        )

    # ── Public API ────────────────────────────────────────────────────────

    async def research(
        self,
        ticker: str,
        conn: aiosqlite.Connection,
        trade_date: str | None = None,
        positions: list[dict] | None = None,
        nlv: float | None = None,
        screener_score: float | None = None,
        pending_capital: dict[str, float] | None = None,
    ) -> ResearchResult:
        """
        Run the full Tauric multi-agent pipeline for *ticker*.

        This is the expensive call (30–120 s of LLM reasoning).  It runs
        ``propagate()`` in a thread-pool executor so the asyncio event loop
        (Shield, Telegram) stays responsive.

        The thesis is persisted to the ``rationales`` table automatically.

        Phase 8: Pass *positions* (T212 open positions) and *nlv* (net
        liquidation value) to inject portfolio context into the Trader
        and Portfolio Manager agents.  When omitted, agents run without
        portfolio awareness (backward-compatible).

        Phase 10: Pass *pending_capital* ({ticker: EUR committed}) so
        available cash in the portfolio context reflects capital already
        locked in resting limit orders (T2/T3 pending fills).
        """
        if trade_date is None:
            trade_date = date.today().isoformat()

        log.info("Brain: researching %s for %s …", ticker, trade_date)

        # ── Phase 7: Pre-research skill search ────────────────────────────
        skill_context = ""
        if self._openspace and self._openspace.is_running:
            try:
                hits = await self._openspace.search_skills(
                    f"{ticker} financial analysis position trading",
                    limit=5,
                )
                if hits:
                    skill_names = [h.name for h in hits]
                    log.info("Brain: OpenSpace found %d relevant skills: %s",
                             len(hits), skill_names)
                    skill_context = "\n".join(
                        f"- {h.name}: {h.description}" for h in hits
                    )
            except Exception:
                log.debug("Brain: OpenSpace skill search failed (non-fatal)",
                          exc_info=True)

        loop = asyncio.get_running_loop()

        # ── Phase 8: Build portfolio context for Trader & PM agents ───────
        portfolio_ctx = ""
        if positions and nlv and nlv > 0:
            portfolio_ctx = _build_portfolio_context(
                positions, nlv, self._execution_cfg, pending_capital,
            )
            log.info("Brain: portfolio context injected (%d positions, NLV=%.0f)",
                     len(positions), nlv)

        # Launch price context fetch and LLM pipeline concurrently.
        # Price context is fast (~2 s yfinance); propagate is slow (3–10 min).
        price_future = loop.run_in_executor(
            None, _compute_price_context, ticker,
            self._exit_t1_pct, self._exit_t2_pct,
        )

        try:
            state, signal = await loop.run_in_executor(
                None, self._graph.propagate, ticker, trade_date,
                portfolio_ctx, screener_score,
            )
        except Exception:
            log.exception("Brain: propagate() failed for %s", ticker)
            price_future.cancel()
            return ResearchResult(
                ticker=ticker,
                signal="HOLD",
                thesis_md=f"## Position Thesis: {ticker}\n\n**Insufficient Data** — "
                          "the research pipeline failed. Do not trade.",
                bull_score=0,
                bear_score=0,
                price_ctx=None,
                raw_state={},
            )

        # Await price context (should already be done by now)
        try:
            price_ctx = await price_future
        except Exception:
            log.exception("Brain: price context fetch failed for %s", ticker)
            price_ctx = None

        # Parse structured fields from the raw state
        bull_score, bear_score = _scores_from_signal(signal)
        thesis_md = _format_thesis(ticker, signal, state, price_ctx)

        result = ResearchResult(
            ticker=ticker,
            signal=signal.strip().upper(),
            thesis_md=thesis_md,
            bull_score=bull_score,
            bear_score=bear_score,
            price_ctx=price_ctx,
            raw_state=state,
        )

        # ── Phase 9: Compute swap suggestion if applicable ────────────────
        if (
            result.signal in ("BUY", "OVERWEIGHT")
            and positions
            and nlv
            and nlv > 0
            and self._execution_cfg.get("swap_enabled", False)
        ):
            pos_pct = float(self._execution_cfg.get("position_size_pct", 0.10))
            pos_max = float(self._execution_cfg.get("position_size_max", 5000.0))
            required_capital = min(nlv * pos_pct, pos_max)

            # Estimate available cash = NLV - sum of position values
            total_allocated = sum(
                float(p.get("currentValue", 0) or p.get("quantity", 0) * p.get("currentPrice", 0) or 0)
                for p in positions
            )
            total_pending = sum((pending_capital or {}).values())
            available_cash = max(nlv - total_allocated - total_pending, 0.0)

            result.swap_suggestion = _compute_swap_suggestion(
                new_ticker=ticker,
                required_capital=required_capital,
                available_cash=available_cash,
                positions=positions,
                swap_min_profit_pct=float(
                    self._execution_cfg.get("swap_min_profit_pct", 0.05)
                ),
                swap_prefer_same_sector=bool(
                    self._execution_cfg.get("swap_prefer_same_sector", True)
                ),
            )
            if result.swap_suggestion:
                log.info(
                    "Brain: swap suggestion for %s — sell %s (P&L %.1f%%) to free $%.0f",
                    ticker,
                    result.swap_suggestion.sell_ticker,
                    result.swap_suggestion.sell_pnl_pct * 100,
                    result.swap_suggestion.sell_proceeds,
                )

        # Persist
        try:
            await db.insert_rationale(
                conn,
                ticker=ticker,
                thesis_md=thesis_md,
                bull_score=bull_score,
                bear_score=bear_score,
                screener_score=screener_score,
                openspace_enabled=self._openspace is not None and self._openspace.is_running,
            )
            log.info(
                "Brain: %s → %s  (bull=%d, bear=%d) — saved to DB",
                ticker, result.signal, bull_score, bear_score,
            )
        except Exception:
            log.exception("Brain: failed to persist rationale for %s", ticker)

        # ── Phase 7: Post-research evolution logging ──────────────────────
        if self._openspace and self._openspace.is_running:
            try:
                await self._openspace.execute_task(
                    task=(
                        f"Log research execution for {ticker}: "
                        f"signal={result.signal}, bull={bull_score}, bear={bear_score}. "
                        f"Analyse patterns for skill evolution."
                    ),
                    context=(
                        f"Skill context used: {skill_context or 'none'}\n"
                        f"Thesis length: {len(thesis_md)} chars"
                    ),
                )
                log.debug("Brain: OpenSpace evolution log sent for %s", ticker)
            except Exception:
                log.debug("Brain: OpenSpace evolution log failed (non-fatal)",
                          exc_info=True)

        return result

    async def reflect(self, returns_pct: float) -> None:
        """
        After a trade outcome is known, tell Tauric to reflect and update
        its agent memories so future decisions improve.

        *returns_pct* is the position return as a percentage (e.g. 12.5
        for +12.5 %).  Pass negative for losses.
        """
        if self._graph.curr_state is None:
            log.warning("Brain: reflect() called but no prior state — skipping")
            return

        log.info("Brain: reflecting on %.1f%% return …", returns_pct)
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(
            None, self._graph.reflect_and_remember, returns_pct,
        )
        log.info("Brain: reflection complete — agent memories updated")
