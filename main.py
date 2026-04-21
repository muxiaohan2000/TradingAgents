"""
main.py — Aegis Trader Async Orchestrator (Phase 5)

Entry point that boots all subsystems concurrently:
  • AegisShield   — background risk monitor (polls T212 every 30 s)
  • Telegram bot  — human-in-the-loop gate (commands + inline buttons)
  • APScheduler   — daily screener trigger at configured UTC time

SIGINT / SIGTERM shuts everything down cleanly.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import os
import signal
import sys
from datetime import date
from pathlib import Path

import yaml
from dotenv import load_dotenv

load_dotenv()

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from aegis.brain import AegisBrain
from aegis import database as db
from aegis.database import open_db, init_db
from aegis.execution import TrancheExecutor, build_order_plan
from aegis.openspace_client import OpenSpaceClient
from aegis.screener import PositionScreener
from aegis.shield import AegisShield
from aegis.t212_client import T212Client
from services.telegram_service import AegisTelegramBot

log = logging.getLogger("aegis")


# ─────────────────────────────────────────────────────────────────────────────
# Config helpers
# ─────────────────────────────────────────────────────────────────────────────

def _load_config(path: str = "config.yaml") -> dict:
    with open(path) as f:
        return yaml.safe_load(f)


def _setup_logging() -> None:
    fmt = "%(asctime)s  %(name)-24s  %(levelname)-7s  %(message)s"
    logging.basicConfig(
        level=logging.INFO,
        format=fmt,
        handlers=[logging.StreamHandler(sys.stdout)],
    )
    # Quieten noisy libraries
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("telegram").setLevel(logging.WARNING)
    logging.getLogger("apscheduler").setLevel(logging.WARNING)


# ─────────────────────────────────────────────────────────────────────────────
# Daily screener job
# ─────────────────────────────────────────────────────────────────────────────

async def _run_screener_job(
    screener: PositionScreener,
    brain: AegisBrain,
    telegram: AegisTelegramBot,
    conn,
    t212: T212Client,
    execution_cfg: dict,
) -> None:
    """Screener → Brain → Telegram proposal for each candidate."""
    log.info("⏰ Screener job triggered")
    try:
        # Screener is blocking (yfinance + talib), run in executor
        loop = asyncio.get_running_loop()
        candidates = await loop.run_in_executor(None, screener.run)

        if not candidates:
            log.info("Screener returned 0 candidates")
            await telegram.send_alert("📭 Daily screen: no candidates today.")
            return

        log.info("Screener found %d candidate(s): %s",
                 len(candidates), [c.ticker for c in candidates])

        # Phase 10: Filter out tickers that already have resting limit orders
        try:
            pending_tickers = await db.get_tickers_with_pending_orders(conn)
        except Exception:
            log.warning("Could not fetch pending tickers — skipping filter")
            pending_tickers = set()

        if pending_tickers:
            before = [c.ticker for c in candidates]
            candidates = [c for c in candidates if c.ticker not in pending_tickers]
            skipped = [t for t in before if t in pending_tickers]
            if skipped:
                log.info("Screener: skipping %s — have resting open orders", skipped)
                await telegram.send_alert(
                    f"⏭ Screener skipped {skipped} — resting limit orders already exist."
                )

        if not candidates:
            log.info("Screener: all candidates filtered (pending orders); nothing to research today")
            await telegram.send_alert("📭 All screened tickers already have resting orders.")
            return

        for candidate in candidates:
            try:
                # Phase 8: Fetch portfolio data for brain context
                try:
                    positions = await t212.get_positions()
                    summary = await t212.get_account_summary()
                    nlv = float(summary.get("totalValue", 0) or summary.get("cash", 0))
                except Exception:
                    log.warning("Failed to fetch portfolio for brain context — running without")
                    positions = None
                    nlv = None

                try:
                    pending_capital = await db.get_committed_capital_by_ticker(conn)
                except Exception:
                    log.warning("Failed to fetch pending capital — treating as zero")
                    pending_capital = {}

                result = await brain.research(
                    candidate.ticker, conn, trade_date=str(date.today()),
                    positions=positions, nlv=nlv,
                    screener_score=candidate.rank_score,
                    pending_capital=pending_capital,
                )
                plan = None
                if result.price_ctx is not None:
                    # Compute capital from live NLV at screener proposal time
                    try:
                        summary = await t212.get_account_summary()
                        nlv = float(summary.get("totalValue", 0) or summary.get("cash", 0))
                        pos_pct = execution_cfg.get("position_size_pct", 0.10)
                        pos_max = execution_cfg.get("position_size_max", 5000.0)
                        capital = min(nlv * pos_pct, pos_max) if nlv > 0 else pos_max
                    except Exception:
                        capital = execution_cfg.get("position_size_max", 5000.0)
                    plan = build_order_plan(
                        result.ticker,
                        capital,
                        result.price_ctx,
                    )
                await telegram.send_proposal(result, plan)
            except Exception:
                log.exception("Research failed for %s", candidate.ticker)
                await telegram.send_alert(
                    f"⚠️ Research failed for {candidate.ticker} — see logs."
                )

    except Exception:
        log.exception("Screener job failed")
        await telegram.send_alert("⚠️ Daily screener job failed — see logs.")


# ─────────────────────────────────────────────────────────────────────────────
# Order monitoring job (Phase 11 — fill detection + notifications)
# ─────────────────────────────────────────────────────────────────────────────

async def _monitor_orders_job(
    t212: T212Client,
    conn,
    telegram,
    poll_interval_sec: int = 60,
) -> None:
    """
    Background loop: poll T212 order status, detect fills, notify + update DB.
    
    Strategy:
      1. Fetch all pending trades from our DB (with order_ids)
      2. Fetch open orders from T212 API
      3. If a DB order_id is NOT in T212's open list → it was filled/cancelled
      4. Try to get fill details from /history/orders
      5. Update DB + send Telegram notification
      
    Fallback if /history/orders unavailable:
      - Detect fills by disappearance only
      - Calculate fill price from portfolio position data (for buys)
    """
    log.info("Order monitor starting (poll every %ds)", poll_interval_sec)
    
    while True:
        try:
            await asyncio.sleep(poll_interval_sec)
            
            # Fetch pending trades from DB
            pending_trades = await db.get_all_pending_trades(conn)
            if not pending_trades:
                continue  # No pending orders to monitor
            
            # Fetch open orders from T212
            try:
                open_orders = await t212.get_open_orders()
                open_order_ids = {str(o.get("id", "")) for o in open_orders}
            except Exception:
                log.exception("Failed to fetch open orders from T212 — skipping monitor cycle")
                continue
            
            # Detect fills: DB order_id not in T212's open list
            for trade in pending_trades:
                order_id = trade["order_id"]
                if not order_id or order_id in open_order_ids:
                    continue  # Still pending
                
                # Order disappeared → filled or cancelled
                ticker = trade["ticker"]
                direction = trade["direction"]
                tranche = trade["tranche"]
                trade_id = trade["id"]
                
                log.info(
                    "Order %s (%s %s T%d) no longer open — detecting fill",
                    order_id, ticker, direction, tranche,
                )
                
                # Try to get fill details from history (may fail if endpoint unsupported)
                fill_price = None
                fill_qty = None
                
                try:
                    history = await t212.get_order_history(limit=20)
                    for item in history.get("items", []):
                        if str(item.get("orderId")) == order_id:
                            if item.get("status") == "filled":
                                fill_qty = float(item.get("filledQuantity", 0))
                                fill_value = float(item.get("filledValue", 0))
                                fill_price = fill_value / fill_qty if fill_qty > 0 else None
                            break
                except Exception:
                    log.debug("Could not fetch order history (may be unsupported) — using fallback")
                
                # Fallback: use limit price / market estimate
                if fill_price is None:
                    fill_price = trade["price"] or 0.0  # Best guess
                if fill_qty is None:
                    fill_qty = trade["quantity"]
                
                # Update DB
                await db.mark_trade_filled(conn, trade_id, fill_price, fill_qty)
                
                # Send Telegram notification
                if direction == "buy":
                    await telegram.send_alert(
                        f"✅ *BUY FILLED*: {ticker} T{tranche}\\n"
                        f"Qty: {fill_qty:.2f} @ ${fill_price:.2f}\\n"
                        f"Total: ${fill_price * fill_qty:,.2f}",
                    )
                else:  # sell
                    # Calculate profit vs. entry cost basis
                    try:
                        entries = await db.get_filled_entry_trades(conn, ticker)
                        total_qty = sum(e["quantity"] for e in entries)
                        total_cost = sum(e["quantity"] * e["price"] for e in entries)
                        avg_entry = total_cost / total_qty if total_qty > 0 else 0.0
                        
                        profit = (fill_price - avg_entry) * fill_qty
                        pct_gain = ((fill_price - avg_entry) / avg_entry * 100) if avg_entry > 0 else 0.0
                        
                        await telegram.send_alert(
                            f"💰 *SELL FILLED*: {ticker} Exit {tranche}\\n"
                            f"Qty: {fill_qty:.2f} @ ${fill_price:.2f}\\n"
                            f"Entry: ${avg_entry:.2f}\\n"
                            f"Profit: ${profit:,.2f} ({pct_gain:+.1f}%)",
                        )
                    except Exception:
                        log.exception("Failed to calculate profit for %s sell", ticker)
                        await telegram.send_alert(
                            f"💰 *SELL FILLED*: {ticker} Exit {tranche}\\n"
                            f"Qty: {fill_qty:.2f} @ ${fill_price:.2f}",
                        )
        
        except Exception:
            log.exception("Order monitor cycle failed — continuing")
            await asyncio.sleep(10)  # Brief cooldown before retry


# ─────────────────────────────────────────────────────────────────────────────
# Graceful shutdown
# ─────────────────────────────────────────────────────────────────────────────

_shutdown_event = asyncio.Event()


def _signal_handler() -> None:
    log.info("Shutdown signal received")
    _shutdown_event.set()


# ─────────────────────────────────────────────────────────────────────────────
# Main orchestrator
# ─────────────────────────────────────────────────────────────────────────────

async def main() -> None:
    _setup_logging()
    log.info("═══ Aegis Trader starting ═══")

    cfg = _load_config()
    brain_cfg = cfg.get("brain", {})
    shield_cfg = cfg.get("shield", {})
    screener_cfg = cfg.get("screener", {})
    execution_cfg = cfg.get("execution", {})
    t212_cfg = cfg.get("t212", {})

    # ── 1. Database ───────────────────────────────────────────────────────
    conn = await open_db()
    await init_db(conn)
    log.info("Database ready")

    # ── 2. Trading 212 client ─────────────────────────────────────────────
    t212 = T212Client(
        api_key=os.environ["T212_API_KEY"],
        api_secret=os.environ.get("T212_API_SECRET", ""),
        env=os.environ.get("T212_ENV", "demo"),
        rate_limit_buffer_pct=t212_cfg.get("rate_limit_buffer_pct", 0.20),
        retry_initial_backoff_seconds=t212_cfg.get("retry_initial_backoff_seconds", 2),
        retry_max_backoff_seconds=t212_cfg.get("retry_max_backoff_seconds", 300),
        retry_max_consecutive_failures=t212_cfg.get("retry_max_consecutive_failures", 3),
    )
    log.info("T212 client ready (env=%s)", os.environ.get("T212_ENV", "demo"))

    # ── 3. Aegis Shield ──────────────────────────────────────────────────
    # Telegram reference wired after bot is created (below)
    shield = AegisShield(
        t212=t212,
        conn=conn,
        telegram=None,  # patched below
        poll_interval_seconds=shield_cfg.get("poll_interval_seconds", 30),
        daily_max_loss_pct=shield_cfg.get("daily_max_loss_pct", 0.10),
        market_open_hour_utc=shield_cfg.get("market_open_hour_utc", 8),
        market_open_minute_utc=shield_cfg.get("market_open_minute_utc", 0),
        market_close_hour_utc=shield_cfg.get("market_close_hour_utc", 21),
        market_close_minute_utc=shield_cfg.get("market_close_minute_utc", 0),
    )
    log.info("Shield ready (max drawdown %.0f%%)", shield_cfg.get("daily_max_loss_pct", 0.10) * 100)

    # ── 4. OpenSpace skill engine (optional) ─────────────────────────────
    openspace_cfg = cfg.get("openspace", {})
    openspace: OpenSpaceClient | None = None
    if openspace_cfg.get("enabled", False):
        openspace = OpenSpaceClient(
            skill_dirs=openspace_cfg.get("skill_dirs", "./aegis/skills"),
            workspace=openspace_cfg.get("workspace", "./OpenSpace"),
            api_key=os.environ.get("OPENSPACE_API_KEY", ""),
            tool_timeout=openspace_cfg.get("tool_timeout", 600),
        )
        try:
            await openspace.start()
            log.info("OpenSpace skill engine ready")
        except Exception:
            log.warning("OpenSpace failed to start — continuing without skills",
                        exc_info=True)
            openspace = None
    else:
        log.info("OpenSpace disabled (set openspace.enabled: true in config.yaml)")

    # ── 5. Brain ─────────────────────────────────────────────────────────
    brain = AegisBrain(brain_cfg=brain_cfg, execution_cfg=execution_cfg,
                       openspace=openspace)
    log.info("Brain ready (provider=%s)", brain_cfg.get("llm_provider", "deepseek"))

    # ── 6. Execution engine ──────────────────────────────────────────────
    executor = TrancheExecutor(t212=t212, shield=shield)
    log.info("Executor ready")

    # ── 7. Telegram bot ──────────────────────────────────────────────────
    telegram = AegisTelegramBot(
        brain=brain,
        executor=executor,
        shield=shield,
        t212=t212,
        conn=conn,
        position_size_pct=execution_cfg.get("position_size_pct", 0.10),
        position_size_max=execution_cfg.get("position_size_max", 5000.0),
        shield_cfg=shield_cfg,
    )
    app = telegram.build()

    # Patch Shield → Telegram reference (avoids circular init)
    shield._telegram = telegram

    log.info("Telegram bot ready")

    # ── 8. Scheduler ─────────────────────────────────────────────────────
    screener = PositionScreener()
    scheduler = AsyncIOScheduler()

    run_time = screener_cfg.get("run_time_utc", "13:00")
    hour, minute = (int(x) for x in run_time.split(":"))

    scheduler.add_job(
        functools.partial(
            _run_screener_job, screener, brain, telegram, conn, t212, execution_cfg,
        ),
        trigger=CronTrigger(hour=hour, minute=minute, day_of_week="mon-fri"),
        id="daily_screener",
        name="Daily Drop & Pop Screener",
        misfire_grace_time=3600,
    )
    scheduler.start()
    log.info("Scheduler ready (screener at %s UTC, Mon–Fri)", run_time)

    # ── 9. Register shutdown signals ─────────────────────────────────────
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, _signal_handler)

    # ── 10. Launch ───────────────────────────────────────────────────────
    log.info("═══ All systems GO — launching Shield + Order Monitor + Telegram ═══")

    shield_task = asyncio.create_task(shield.run(), name="shield")
    monitor_task = asyncio.create_task(
        _monitor_orders_job(
            t212=t212,
            conn=conn,
            telegram=telegram,
            poll_interval_sec=shield_cfg.get("order_monitor_interval", 60),
        ),
        name="order_monitor",
    )

    # python-telegram-bot's Application manages its own async lifecycle
    await app.initialize()
    await app.start()
    await app.updater.start_polling(drop_pending_updates=True)
    log.info("Telegram polling started")

    # Wait for shutdown signal
    await _shutdown_event.wait()

    # ── 11. Graceful shutdown ────────────────────────────────────────────
    log.info("═══ Shutting down ═══")

    shield_task.cancel()
    monitor_task.cancel()
    try:
        await shield_task
    except asyncio.CancelledError:
        pass
    try:
        await monitor_task
    except asyncio.CancelledError:
        pass

    scheduler.shutdown(wait=False)

    await app.updater.stop()
    await app.stop()
    await app.shutdown()

    if openspace:
        await openspace.stop()

    await t212.close()
    await conn.close()

    log.info("═══ Aegis Trader stopped ═══")


if __name__ == "__main__":
    asyncio.run(main())
