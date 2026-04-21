"""
aegis/execution.py — Tranche-based order placement via Trading 212

Entry: 3 tranches (33% / 33% / 34%)
  T1: Market order at current price (immediate fill)
  T2: Limit order at 20-day low (support dip-buy)
  T3: Limit order at 20-day high (breakout confirm)

Exit: 2 automated limit sells placed after T1 fills
  Exit 1: +25% from T1 entry (from config.yaml execution.exit_target_1_pct)
  Exit 2: +55% from T1 entry (runner)
  T3 runner: no automated exit — managed manually via /cancel or T212 app

All quantities are **positive for buy** and **negative for sell**
per Trading 212 convention.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import aiosqlite

from .brain import PriceContext
from .shield import AegisShield
from .t212_client import T212Client
from . import database as db

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .brain import SwapSuggestion

log = logging.getLogger("aegis.execution")


@dataclass
class OrderPlan:
    """Pre-computed order plan derived from PriceContext."""

    ticker: str
    capital: float               # total capital allocated to this position

    # Entry tranches
    t1_price: float              # market (current price)
    t2_price: float              # limit at support
    t3_price: float              # limit at breakout

    # Per-tranche quantities (shares)
    t1_qty: float
    t2_qty: float
    t3_qty: float

    # Exit targets
    exit_1_price: float          # +exit_target_1_pct
    exit_2_price: float          # +exit_target_2_pct


def build_order_plan(
    ticker: str,
    capital: float,
    pc: PriceContext,
) -> OrderPlan:
    """Build an OrderPlan from PriceContext and allocated capital."""
    t1_qty = round((capital * 0.33) / pc.entry_t1, 4)
    t2_qty = round((capital * 0.33) / pc.entry_t2, 4)
    t3_qty = round((capital * 0.34) / pc.entry_t3, 4)

    return OrderPlan(
        ticker=ticker,
        capital=capital,
        t1_price=pc.entry_t1,
        t2_price=pc.entry_t2,
        t3_price=pc.entry_t3,
        t1_qty=t1_qty,
        t2_qty=t2_qty,
        t3_qty=t3_qty,
        exit_1_price=pc.exit_t1_price,
        exit_2_price=pc.exit_t2_price,
    )


class TrancheExecutor:
    """Places entry + exit orders via Trading 212, records everything in DB."""

    def __init__(
        self,
        t212: T212Client,
        shield: AegisShield,
    ) -> None:
        self._t212 = t212
        self._shield = shield

    async def execute_entry(
        self, plan: OrderPlan, conn: aiosqlite.Connection,
    ) -> list[int]:
        """
        Place all 3 entry tranches. Returns list of DB trade row IDs.
        Raises RuntimeError if market is closed.
        """
        if not self._shield.is_market_open():
            raise RuntimeError("Market is closed — order rejected by Shield")

        trade_ids: list[int] = []

        # ── T1: Market order (immediate) ─────────────────────────────────
        log.info("Placing T1 market order: %s qty=%.4f", plan.ticker, plan.t1_qty)
        t1_resp = await self._t212.place_market_order(plan.ticker, plan.t1_qty)
        t1_order_id = str(t1_resp.get("id", ""))
        t1_db_id = await db.insert_trade(
            conn,
            ticker=plan.ticker,
            direction="buy",
            tranche=1,
            quantity=plan.t1_qty,
            price=plan.t1_price,
            order_id=t1_order_id,
        )
        trade_ids.append(t1_db_id)

        # ── T2: Limit order at support ───────────────────────────────────
        log.info(
            "Placing T2 limit order: %s qty=%.4f @ $%.2f",
            plan.ticker, plan.t2_qty, plan.t2_price,
        )
        t2_resp = await self._t212.place_limit_order(
            plan.ticker, plan.t2_qty, plan.t2_price,
        )
        t2_order_id = str(t2_resp.get("id", ""))
        t2_db_id = await db.insert_trade(
            conn,
            ticker=plan.ticker,
            direction="buy",
            tranche=2,
            quantity=plan.t2_qty,
            price=plan.t2_price,
            order_id=t2_order_id,
        )
        trade_ids.append(t2_db_id)

        # ── T3: Limit order at breakout ──────────────────────────────────
        log.info(
            "Placing T3 limit order: %s qty=%.4f @ $%.2f",
            plan.ticker, plan.t3_qty, plan.t3_price,
        )
        t3_resp = await self._t212.place_limit_order(
            plan.ticker, plan.t3_qty, plan.t3_price,
        )
        t3_order_id = str(t3_resp.get("id", ""))
        t3_db_id = await db.insert_trade(
            conn,
            ticker=plan.ticker,
            direction="buy",
            tranche=3,
            quantity=plan.t3_qty,
            price=plan.t3_price,
            order_id=t3_order_id,
        )
        trade_ids.append(t3_db_id)

        log.info(
            "Entry complete: %s  3 tranches placed (DB IDs: %s)",
            plan.ticker, trade_ids,
        )
        return trade_ids

    async def place_exit_orders(
        self,
        plan: OrderPlan,
        total_qty: float,
        conn: aiosqlite.Connection,
    ) -> list[int]:
        """
        Place 2 exit (sell) limit orders after entry.
        Returns list of DB trade row IDs.

        Exit 1: sell 50% at +exit_target_1_pct
        Exit 2: sell 50% at +exit_target_2_pct (runner)
        """
        if not self._shield.is_market_open():
            raise RuntimeError("Market is closed — exit orders rejected by Shield")

        half_qty = round(total_qty / 2, 4)
        trade_ids: list[int] = []

        # Exit 1: first partial take-profit
        log.info(
            "Placing exit-1 sell: %s qty=%.4f @ $%.2f",
            plan.ticker, half_qty, plan.exit_1_price,
        )
        e1_resp = await self._t212.place_limit_order(
            plan.ticker, -half_qty, plan.exit_1_price,
        )
        e1_id = await db.insert_trade(
            conn,
            ticker=plan.ticker,
            direction="sell",
            tranche=1,
            quantity=half_qty,
            price=plan.exit_1_price,
            order_id=str(e1_resp.get("id", "")),
        )
        trade_ids.append(e1_id)

        # Exit 2: runner take-profit
        remaining = round(total_qty - half_qty, 4)
        log.info(
            "Placing exit-2 sell: %s qty=%.4f @ $%.2f",
            plan.ticker, remaining, plan.exit_2_price,
        )
        e2_resp = await self._t212.place_limit_order(
            plan.ticker, -remaining, plan.exit_2_price,
        )
        e2_id = await db.insert_trade(
            conn,
            ticker=plan.ticker,
            direction="sell",
            tranche=2,
            quantity=remaining,
            price=plan.exit_2_price,
            order_id=str(e2_resp.get("id", "")),
        )
        trade_ids.append(e2_id)

        log.info("Exit orders placed: %s (DB IDs: %s)", plan.ticker, trade_ids)
        return trade_ids

    async def execute_swap(
        self,
        swap: "SwapSuggestion",
        buy_plan: OrderPlan,
        conn: aiosqlite.Connection,
    ) -> dict:
        """
        Execute a swap: market-sell existing position, then buy new position.

        Returns dict with sell_order_id, entry_ids, exit_ids.
        Raises RuntimeError if market is closed.
        """
        if not self._shield.is_market_open():
            raise RuntimeError("Market is closed — swap rejected by Shield")

        # 1. Place market sell for existing position (negative qty = sell)
        log.info(
            "Swap: selling %s qty=%.4f @ ~$%.2f (P&L +%.1f%%)",
            swap.sell_ticker, swap.sell_qty,
            swap.sell_current_price, swap.sell_pnl_pct * 100,
        )
        sell_resp = await self._t212.place_market_order(
            swap.sell_ticker, -swap.sell_qty,
        )
        sell_order_id = str(sell_resp.get("id", ""))
        await db.insert_trade(
            conn,
            ticker=swap.sell_ticker,
            direction="sell",
            tranche=0,  # tranche 0 = swap sell
            quantity=swap.sell_qty,
            price=swap.sell_current_price,
            order_id=sell_order_id,
        )

        # 2. Execute entry tranches for new position
        entry_ids = await self.execute_entry(buy_plan, conn)

        # 3. Place exit orders (T1 quantity only — T2/T3 are resting limits)
        exit_ids = await self.place_exit_orders(
            buy_plan, buy_plan.t1_qty, conn,
        )

        log.info(
            "Swap complete: sold %s → bought %s (entry IDs: %s, exit IDs: %s)",
            swap.sell_ticker, buy_plan.ticker, entry_ids, exit_ids,
        )
        return {
            "sell_order_id": sell_order_id,
            "entry_ids": entry_ids,
            "exit_ids": exit_ids,
        }

    async def cancel_ticker_orders(
        self, ticker: str, conn: aiosqlite.Connection,
    ) -> int:
        """Cancel all open orders for a ticker. Returns count cancelled."""
        order_ids = await db.get_open_order_ids(conn, ticker)
        cancelled = 0
        for oid in order_ids:
            if await self._t212.cancel_order(oid):
                # Find the trade row by order_id and mark cancelled
                async with conn.execute(
                    "SELECT id FROM trades WHERE order_id=? AND status='pending'",
                    (oid,),
                ) as cur:
                    row = await cur.fetchone()
                if row:
                    await db.update_trade_status(conn, row["id"], "cancelled")
                cancelled += 1
        log.info("Cancelled %d orders for %s", cancelled, ticker)
        return cancelled
