"""
aegis/shield.py — Aegis Shield: portfolio risk monitor & circuit breaker

Runs as a permanent asyncio background task.
Polls Trading 212 account summary every `poll_interval_seconds`.

Responsibilities:
  - Record a portfolio_snapshot on every poll
  - Track start-of-day account value (first poll after market open each day)
  - Compute intraday drawdown; trigger emergency halt at daily_max_loss_pct
  - On halt: cancel ALL open T212 orders + send urgent Telegram alert
  - Reset at midnight UTC for the next trading day
  - Gate: expose is_market_open() so other components can check before trading

The Shield NEVER crashes. Any exception in _check() is caught, logged,
and an alert is sent. The loop continues on the next poll interval.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import TYPE_CHECKING

import exchange_calendars as xcals

from aegis import database as db

if TYPE_CHECKING:
    import aiosqlite
    from aegis.t212_client import T212Client
    from services.telegram_service import AegisTelegramBot

log = logging.getLogger(__name__)

# Exchanges checked for holiday gate — covers the full 08:00–21:00 UTC window.
# If ALL of these are closed (public holiday), is_market_open() returns False.
_HOLIDAY_EXCHANGES = ["XNYS", "XPAR", "XETR", "XLON", "XAMS", "XMAD", "XMIL"]


class AegisShield:
    def __init__(
        self,
        t212: "T212Client",
        conn: "aiosqlite.Connection",
        telegram: "AegisTelegramBot | None" = None,
        *,
        poll_interval_seconds: int = 30,
        daily_max_loss_pct: float = 0.10,
        market_open_hour_utc: int = 8,
        market_open_minute_utc: int = 0,
        market_close_hour_utc: int = 21,
        market_close_minute_utc: int = 0,
    ) -> None:
        self._t212 = t212
        self._conn = conn
        self._telegram = telegram
        self._poll_interval = poll_interval_seconds
        self._max_loss_pct = daily_max_loss_pct
        self._open_h = market_open_hour_utc
        self._open_m = market_open_minute_utc
        self._close_h = market_close_hour_utc
        self._close_m = market_close_minute_utc

        # State
        self._start_of_day_value: float | None = None
        self._triggered: bool = False
        self._last_day_seen: int | None = None  # UTC day-of-year for reset detection

        # Expose last known portfolio value for /status command
        self.last_net_liquidation: float | None = None
        self.last_drawdown_pct: float = 0.0

    # ─────────────────────────────────────────────────────────────────────────
    # Public interface
    # ─────────────────────────────────────────────────────────────────────────

    def is_market_open(self) -> bool:
        """
        Returns True if the current UTC time is within the global trading window:
          Monday–Friday, 08:00–21:00 UTC  (LSE open → NYSE/NASDAQ close)

        Window boundaries are UTC-fixed — no DST conversion needed.
        Also checks exchange_calendars: if ALL major exchanges are closed
        (public holiday), returns False even within the time window.
        """
        now = datetime.now(timezone.utc)
        if now.weekday() >= 5:  # Saturday=5, Sunday=6
            return False
        open_minutes = self._open_h * 60 + self._open_m
        close_minutes = self._close_h * 60 + self._close_m
        current_minutes = now.hour * 60 + now.minute
        if not (open_minutes <= current_minutes < close_minutes):
            return False

        # Holiday gate: reject if every tracked exchange is closed today
        today = now.date()
        any_open = False
        for mic in _HOLIDAY_EXCHANGES:
            try:
                if xcals.get_calendar(mic).is_session(today):
                    any_open = True
                    break
            except Exception:  # noqa: BLE001
                log.warning("Could not check calendar for %s", mic)
        if not any_open:
            log.info("All exchanges closed today (holiday) — market treated as closed")
            return False

        return True

    async def run(self) -> None:
        """Infinite polling loop. Run as an asyncio task."""
        log.info(
            "Aegis Shield started (interval=%ds, max_loss=%.0f%%)",
            self._poll_interval, self._max_loss_pct * 100,
        )
        while True:
            try:
                await self._check()
            except Exception as exc:  # noqa: BLE001
                msg = f"Shield polling error (skipping cycle): {exc}"
                log.exception(msg)
                try:
                    await db.insert_alert(self._conn, alert_type="SHIELD_ERROR", message=msg)
                    if self._telegram:
                        await self._telegram.send_alert(f"⚠️ Shield offline: {exc}", urgent=False)
                except Exception:  # noqa: BLE001
                    log.exception("Failed to record Shield error alert")
            await asyncio.sleep(self._poll_interval)

    # ─────────────────────────────────────────────────────────────────────────
    # Internal
    # ─────────────────────────────────────────────────────────────────────────

    async def _check(self) -> None:
        summary = await self._t212.get_account_summary()

        # T212 returns: { "cash": {...}, "total": {"total": float, ...} }
        # Extract total portfolio value
        current_value = self._extract_portfolio_value(summary)
        if current_value is None:
            log.warning("Could not extract portfolio value from summary: %s", summary)
            return

        self.last_net_liquidation = current_value
        now = datetime.now(timezone.utc)
        today_ordinal = now.toordinal()

        # Midnight UTC reset
        if self._last_day_seen is not None and today_ordinal != self._last_day_seen:
            await self._reset_daily()
        self._last_day_seen = today_ordinal

        # Record start-of-day on first poll after market open
        if self._start_of_day_value is None and self.is_market_open():
            self._start_of_day_value = current_value
            log.info("Start-of-day value set: $%.2f", current_value)

        # Compute drawdown
        if self._start_of_day_value and self._start_of_day_value > 0:
            drawdown = (self._start_of_day_value - current_value) / self._start_of_day_value
        else:
            drawdown = 0.0

        self.last_drawdown_pct = drawdown
        daily_pnl = (current_value - self._start_of_day_value) if self._start_of_day_value else None

        await db.insert_snapshot(
            self._conn,
            net_liquidation=current_value,
            daily_pnl=daily_pnl,
            drawdown_pct=drawdown,
        )

        log.debug(
            "Shield check: value=$%.2f  drawdown=%.2f%%  triggered=%s",
            current_value, drawdown * 100, self._triggered,
        )

        # Circuit breaker
        if drawdown >= self._max_loss_pct and not self._triggered:
            await self._trigger_halt(current_value, drawdown)

    async def _trigger_halt(self, current_value: float, drawdown: float) -> None:
        self._triggered = True
        msg = (
            f"🚨 AEGIS SHIELD TRIGGERED\n"
            f"Drawdown: {drawdown * 100:.2f}% ≥ limit {self._max_loss_pct * 100:.0f}%\n"
            f"Portfolio: ${current_value:,.2f}\n"
            f"Cancelling all open orders now."
        )
        log.critical(msg)

        try:
            cancelled = await self._t212.cancel_all_orders()
            msg += f"\nCancelled {len(cancelled)} order(s)."
        except Exception as exc:  # noqa: BLE001
            msg += f"\n⚠️ Failed to cancel orders: {exc}"
            log.exception("Shield halt: cancel_all_orders failed")

        await db.insert_alert(self._conn, alert_type="SHIELD_TRIGGERED", message=msg)

        if self._telegram:
            await self._telegram.send_alert(msg, urgent=True)

    async def _reset_daily(self) -> None:
        """Called at midnight UTC to reset for the new trading day."""
        log.info("Shield daily reset (previous SOD value: %s)", self._start_of_day_value)
        self._start_of_day_value = None
        self._triggered = False

        # Daily heartbeat — confirms the machine was alive all night.
        # Visible in Telegram without checking logs; critical for catching
        # unexpected auto-stops on Fly.io (or any platform) first thing in the morning.
        if self._telegram:
            try:
                nlv_str = (
                    f"${self.last_net_liquidation:,.2f}"
                    if self.last_net_liquidation is not None
                    else "unknown"
                )
                await self._telegram.send_alert(
                    f"🟢 Aegis Trader alive — daily reset complete.\n"
                    f"Last known NLV: {nlv_str}\n"
                    f"New trading day started (UTC midnight).",
                    urgent=False,
                )
            except Exception:
                log.warning("Shield: failed to send daily heartbeat", exc_info=True)

    @staticmethod
    def _extract_portfolio_value(summary: dict) -> float | None:
        """
        Parse total portfolio value from the T212 account summary response.
        Response shape (as documented):
          {
            "id": int,
            "currency": str,
            "totalValue": float,
            "cash": { "availableToTrade": float, ... },
            "investments": { "currentValue": float, ... }
          }
        """
        # Primary: flat "totalValue" key (current API)
        try:
            return float(summary["totalValue"])
        except (KeyError, TypeError, ValueError):
            pass
        # Fallback: nested "total.total" (legacy / alternative shape)
        try:
            return float(summary["total"]["total"])
        except (KeyError, TypeError, ValueError):
            pass
        return None
