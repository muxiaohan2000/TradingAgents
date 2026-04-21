"""
aegis/database.py — SQLite persistence layer (aiosqlite)

Tables:
  trades              — order lifecycle tracking (entry + exit tranches)
  rationales          — AI thesis + bull/bear scores per ticker
  portfolio_snapshots — periodic Shield health records
  alerts              — circuit-breaker and system events

All public functions are async and accept an aiosqlite.Connection.
Call init_db() once at startup; reuse the connection everywhere.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import aiosqlite

log = logging.getLogger(__name__)

DB_PATH = "data/aegis_trades.db"


# ─────────────────────────────────────────────────────────────────────────────
# Schema
# ─────────────────────────────────────────────────────────────────────────────

_SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS trades (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker        TEXT    NOT NULL,
    direction     TEXT    NOT NULL CHECK(direction IN ('buy', 'sell')),
    status        TEXT    NOT NULL DEFAULT 'pending'
                          CHECK(status IN ('pending', 'filled', 'cancelled', 'rejected')),
    tranche       INTEGER NOT NULL CHECK(tranche IN (0, 1, 2, 3)),
    quantity      REAL    NOT NULL,
    price         REAL,               -- limit price (NULL for market orders)
    order_id      TEXT,               -- Trading 212 order ID
    approved_at   TEXT,               -- ISO-8601 UTC
    executed_at   TEXT                -- ISO-8601 UTC (set when filled/cancelled)
);

CREATE TABLE IF NOT EXISTS rationales (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker           TEXT    NOT NULL,
    thesis_md        TEXT    NOT NULL,
    bull_score       INTEGER NOT NULL CHECK(bull_score BETWEEN 0 AND 10),
    bear_score       INTEGER NOT NULL CHECK(bear_score BETWEEN 0 AND 10),
    screener_score   REAL,                 -- composite screener rank score (nullable for manual runs)
    openspace_enabled INTEGER NOT NULL DEFAULT 0, -- 1 = OpenSpace was active during research
    created_at       TEXT    NOT NULL      -- ISO-8601 UTC
);

CREATE TABLE IF NOT EXISTS portfolio_snapshots (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    net_liquidation  REAL    NOT NULL,
    daily_pnl        REAL,
    drawdown_pct     REAL    NOT NULL,
    recorded_at      TEXT    NOT NULL  -- ISO-8601 UTC
);

CREATE TABLE IF NOT EXISTS alerts (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    alert_type   TEXT    NOT NULL,
    message      TEXT    NOT NULL,
    acknowledged INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT    NOT NULL      -- ISO-8601 UTC
);

CREATE TABLE IF NOT EXISTS dividends (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker       TEXT    NOT NULL,
    amount       REAL    NOT NULL,   -- gross dividend credited (account currency)
    quantity     REAL    NOT NULL,   -- shares held at ex-dividend date
    per_share    REAL    NOT NULL,   -- amount / quantity
    t212_ref     TEXT,               -- Trading 212 transaction reference (dedup key)
    paid_at      TEXT    NOT NULL    -- ISO-8601 UTC (ex-dividend or payment date)
);
"""


# ─────────────────────────────────────────────────────────────────────────────
# Connection factory
# ─────────────────────────────────────────────────────────────────────────────

async def open_db(path: str = DB_PATH) -> aiosqlite.Connection:
    """Open (or create) the database and return the connection."""
    import os
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = await aiosqlite.connect(path)
    conn.row_factory = aiosqlite.Row
    return conn


async def init_db(conn: aiosqlite.Connection) -> None:
    """Create all tables (idempotent — safe to call on every startup)."""
    await conn.executescript(_SCHEMA)
    # Migration: add openspace_enabled column to existing DBs (SQLite 3.37+)
    try:
        await conn.execute(
            "ALTER TABLE rationales ADD COLUMN openspace_enabled INTEGER NOT NULL DEFAULT 0"
        )
        await conn.commit()
        log.info("DB migration: added rationales.openspace_enabled")
    except Exception:
        pass  # Column already exists — ignore
    log.info("Database initialised at %s", DB_PATH)


# ─────────────────────────────────────────────────────────────────────────────
# trades
# ─────────────────────────────────────────────────────────────────────────────

async def insert_trade(
    conn: aiosqlite.Connection,
    *,
    ticker: str,
    direction: str,
    tranche: int,
    quantity: float,
    price: float | None = None,
    order_id: str | None = None,
    approved_at: str | None = None,
) -> int:
    now = _utcnow()
    cur = await conn.execute(
        """
        INSERT INTO trades (ticker, direction, status, tranche, quantity,
                            price, order_id, approved_at, executed_at)
        VALUES (?, ?, 'pending', ?, ?, ?, ?, ?, NULL)
        """,
        (ticker, direction, tranche, quantity, price, order_id,
         approved_at or now),
    )
    await conn.commit()
    return cur.lastrowid  # type: ignore[return-value]


async def update_trade_status(
    conn: aiosqlite.Connection,
    trade_id: int,
    status: str,
    order_id: str | None = None,
) -> None:
    now = _utcnow()
    if order_id is not None:
        await conn.execute(
            "UPDATE trades SET status=?, order_id=?, executed_at=? WHERE id=?",
            (status, order_id, now, trade_id),
        )
    else:
        await conn.execute(
            "UPDATE trades SET status=?, executed_at=? WHERE id=?",
            (status, now, trade_id),
        )
    await conn.commit()


async def get_open_order_ids(
    conn: aiosqlite.Connection, ticker: str
) -> list[str]:
    """Return T212 order IDs for all pending trades for a given ticker."""
    async with conn.execute(
        "SELECT order_id FROM trades WHERE ticker=? AND status='pending' AND order_id IS NOT NULL",
        (ticker,),
    ) as cur:
        rows = await cur.fetchall()
    return [row["order_id"] for row in rows]


async def get_tickers_with_pending_orders(
    conn: aiosqlite.Connection,
) -> set[str]:
    """Return the set of tickers that have at least one pending (unfilled) order."""
    async with conn.execute(
        "SELECT DISTINCT ticker FROM trades WHERE status='pending'"
    ) as cur:
        rows = await cur.fetchall()
    return {row["ticker"] for row in rows}


async def get_pending_orders_summary(
    conn: aiosqlite.Connection,
) -> list[dict]:
    """
    Return all pending trades, structured for display.
    Each row: {ticker, direction, tranche, quantity, price, order_id, approved_at}
    """
    async with conn.execute(
        """
        SELECT ticker, direction, tranche, quantity, price, order_id, approved_at
        FROM trades
        WHERE status = 'pending'
        ORDER BY ticker, tranche
        """,
    ) as cur:
        rows = await cur.fetchall()
    return [dict(row) for row in rows]


async def get_committed_capital_by_ticker(
    conn: aiosqlite.Connection,
) -> dict[str, float]:
    """
    Return estimated capital committed in pending buy orders, grouped by ticker.
    Capital = quantity * price for limit orders; uses quantity * price for market
    orders (price may be None — treated as 0 in that edge case).
    Used to correct available_cash calculation in portfolio context.
    """
    async with conn.execute(
        """
        SELECT ticker, SUM(quantity * COALESCE(price, 0)) AS committed
        FROM trades
        WHERE status = 'pending' AND direction = 'buy'
        GROUP BY ticker
        """,
    ) as cur:
        rows = await cur.fetchall()
    return {row["ticker"]: float(row["committed"]) for row in rows}


async def get_all_pending_trades(conn: aiosqlite.Connection) -> list[dict]:
    """
    Fetch all pending trades with their order_ids for monitoring.
    Returns list of dicts: {id, ticker, direction, tranche, order_id, quantity, price}
    """
    async with conn.execute(
        """
        SELECT id, ticker, direction, tranche, order_id, quantity, price
        FROM trades
        WHERE status = 'pending' AND order_id IS NOT NULL
        ORDER BY ticker, tranche
        """,
    ) as cur:
        rows = await cur.fetchall()
    return [dict(row) for row in rows]


async def mark_trade_filled(
    conn: aiosqlite.Connection,
    trade_id: int,
    fill_price: float,
    fill_qty: float,
) -> None:
    """
    Update trade status to 'filled' and record actual execution details.
    Used by order monitoring loop when T212 confirms fill.
    """
    now = _utcnow()
    await conn.execute(
        """
        UPDATE trades
        SET status = 'filled',
            price = ?,
            quantity = ?,
            executed_at = ?
        WHERE id = ?
        """,
        (fill_price, fill_qty, now, trade_id),
    )
    await conn.commit()


async def get_filled_entry_trades(
    conn: aiosqlite.Connection, ticker: str
) -> list[dict]:
    """
    Get all filled buy trades for a ticker (for cost basis calculation).
    Returns list of dicts: {tranche, quantity, price}
    """
    async with conn.execute(
        """
        SELECT tranche, quantity, price
        FROM trades
        WHERE ticker = ? AND direction = 'buy' AND status = 'filled'
        ORDER BY tranche
        """,
        (ticker,),
    ) as cur:
        rows = await cur.fetchall()
    return [dict(row) for row in rows]


# ─────────────────────────────────────────────────────────────────────────────
# rationales
# ─────────────────────────────────────────────────────────────────────────────

async def insert_rationale(
    conn: aiosqlite.Connection,
    *,
    ticker: str,
    thesis_md: str,
    bull_score: int,
    bear_score: int,
    screener_score: float | None = None,
    openspace_enabled: bool = False,
) -> int:
    cur = await conn.execute(
        """
        INSERT INTO rationales
            (ticker, thesis_md, bull_score, bear_score, screener_score, openspace_enabled, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (ticker, thesis_md, bull_score, bear_score, screener_score,
         1 if openspace_enabled else 0, _utcnow()),
    )
    await conn.commit()
    return cur.lastrowid  # type: ignore[return-value]


# ─────────────────────────────────────────────────────────────────────────────
# portfolio_snapshots
# ─────────────────────────────────────────────────────────────────────────────

async def insert_snapshot(
    conn: aiosqlite.Connection,
    *,
    net_liquidation: float,
    daily_pnl: float | None,
    drawdown_pct: float,
) -> int:
    cur = await conn.execute(
        """
        INSERT INTO portfolio_snapshots (net_liquidation, daily_pnl, drawdown_pct, recorded_at)
        VALUES (?, ?, ?, ?)
        """,
        (net_liquidation, daily_pnl, drawdown_pct, _utcnow()),
    )
    await conn.commit()
    return cur.lastrowid  # type: ignore[return-value]


# ─────────────────────────────────────────────────────────────────────────────
# alerts
# ─────────────────────────────────────────────────────────────────────────────

async def insert_alert(
    conn: aiosqlite.Connection,
    *,
    alert_type: str,
    message: str,
) -> int:
    cur = await conn.execute(
        """
        INSERT INTO alerts (alert_type, message, acknowledged, created_at)
        VALUES (?, ?, 0, ?)
        """,
        (alert_type, message, _utcnow()),
    )
    await conn.commit()
    return cur.lastrowid  # type: ignore[return-value]


async def acknowledge_alert(conn: aiosqlite.Connection, alert_id: int) -> None:
    await conn.execute(
        "UPDATE alerts SET acknowledged=1 WHERE id=?", (alert_id,)
    )
    await conn.commit()


# ─────────────────────────────────────────────────────────────────────────────
# dividends
# ─────────────────────────────────────────────────────────────────────────────

async def insert_dividend(
    conn: aiosqlite.Connection,
    *,
    ticker: str,
    amount: float,
    quantity: float,
    per_share: float,
    t212_ref: str | None = None,
    paid_at: str | None = None,
) -> int:
    """Record a dividend payment. Skips silently if t212_ref already exists."""
    if t212_ref is not None:
        async with conn.execute(
            "SELECT id FROM dividends WHERE t212_ref=?", (t212_ref,)
        ) as cur:
            if await cur.fetchone():
                return -1  # duplicate — already recorded
    cur = await conn.execute(
        """
        INSERT INTO dividends (ticker, amount, quantity, per_share, t212_ref, paid_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (ticker, amount, quantity, per_share, t212_ref, paid_at or _utcnow()),
    )
    await conn.commit()
    return cur.lastrowid  # type: ignore[return-value]


async def get_total_dividends(conn: aiosqlite.Connection) -> float:
    """Sum of all dividend income received (account currency)."""
    async with conn.execute("SELECT COALESCE(SUM(amount), 0) FROM dividends") as cur:
        row = await cur.fetchone()
    return float(row[0])


# ─────────────────────────────────────────────────────────────────────────────
# P&L summary — capital gains + dividends toward 50% annual target
# ─────────────────────────────────────────────────────────────────────────────

async def get_pnl_summary(
    conn: aiosqlite.Connection, starting_capital: float
) -> dict:
    """
    Compute total return attribution split between capital gains and dividends.

    Capital gain = sum of (sell_price - buy_price) * quantity for matched
    filled buy+sell pairs per ticker.  Uses average cost basis.

    Returns:
        {
            'realised_gain':     float,   # capital gains from closed trades
            'dividend_income':   float,   # total dividends received
            'total_return':      float,   # realised_gain + dividend_income
            'total_return_pct':  float,   # as % of starting_capital
            'target_pct':        50.0,
            'remaining_pct':     float,   # how far still to go
        }
    """
    # Capital gains: for each ticker, compute avg cost basis of filled buys,
    # then attribute gain from filled sells.
    async with conn.execute(
        """
        SELECT ticker,
               SUM(CASE WHEN direction='buy'  THEN quantity * price ELSE 0 END) AS cost_basis,
               SUM(CASE WHEN direction='buy'  THEN quantity         ELSE 0 END) AS bought_qty,
               SUM(CASE WHEN direction='sell' THEN quantity * price ELSE 0 END) AS sell_proceeds,
               SUM(CASE WHEN direction='sell' THEN quantity         ELSE 0 END) AS sold_qty
        FROM trades
        WHERE status = 'filled' AND price IS NOT NULL
        GROUP BY ticker
        """
    ) as cur:
        rows = await cur.fetchall()

    realised_gain = 0.0
    for row in rows:
        bought_qty = row["bought_qty"] or 0
        if bought_qty <= 0:
            continue
        avg_cost = (row["cost_basis"] or 0) / bought_qty
        sold_qty = row["sold_qty"] or 0
        sell_proceeds = row["sell_proceeds"] or 0
        realised_gain += sell_proceeds - (avg_cost * sold_qty)

    dividend_income = await get_total_dividends(conn)
    total_return = realised_gain + dividend_income
    total_return_pct = (
        (total_return / starting_capital * 100) if starting_capital > 0 else 0.0
    )

    return {
        "realised_gain": round(realised_gain, 2),
        "dividend_income": round(dividend_income, 2),
        "total_return": round(total_return, 2),
        "total_return_pct": round(total_return_pct, 2),
        "target_pct": 50.0,
        "remaining_pct": round(max(0.0, 50.0 - total_return_pct), 2),
    }


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()
