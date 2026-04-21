"""
tests/test_shield_unit.py — Unit tests for AegisShield

Covers TC-020 through TC-033 in TEST_PLAN.md.

Uses unittest.mock to avoid real T212, Telegram, and DB calls.
Uses frozen datetime to test time-dependent logic deterministically.
"""

from __future__ import annotations

import asyncio
import sys
import os
import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ.setdefault("T212_API_KEY", "fake")
os.environ.setdefault("T212_API_SECRET", "fake")

from aegis.shield import AegisShield


def _make_shield(**kwargs) -> AegisShield:
    """Return a minimally-configured Shield with mock deps."""
    return AegisShield(
        t212=AsyncMock(),
        conn=AsyncMock(),
        telegram=None,
        poll_interval_seconds=30,
        daily_max_loss_pct=0.10,
        market_open_hour_utc=8,
        market_open_minute_utc=0,
        market_close_hour_utc=21,
        market_close_minute_utc=0,
        **kwargs,
    )


def _run(coro):
    return asyncio.run(coro)


# ─────────────────────────────────────────────────────────────────────────────
# TC-020 to TC-025 — is_market_open() time / holiday logic
# ─────────────────────────────────────────────────────────────────────────────

class TestIsMarketOpen(unittest.TestCase):
    """Verify is_market_open() correctly gates on weekends, hours, and holidays."""

    def _open_with_frozen_time(self, fake_dt: datetime) -> bool:
        """Helper: call is_market_open() with datetime.now frozen to fake_dt."""
        shield = _make_shield()
        with patch("aegis.shield.datetime") as mock_dt:
            mock_dt.now.return_value = fake_dt
            return shield.is_market_open()

    def test_shield_closed_saturday(self):
        """TC-020: Saturday 14:00 UTC → closed."""
        # 2026-04-11 is a Saturday
        fake = datetime(2026, 4, 11, 14, 0, tzinfo=timezone.utc)
        self.assertFalse(self._open_with_frozen_time(fake))

    def test_shield_closed_sunday(self):
        """TC-021: Sunday 14:00 UTC → closed."""
        # 2026-04-12 is a Sunday
        fake = datetime(2026, 4, 12, 14, 0, tzinfo=timezone.utc)
        self.assertFalse(self._open_with_frozen_time(fake))

    def test_shield_closed_before_open(self):
        """TC-022: Tuesday 07:59 UTC → closed (before LSE open)."""
        # 2026-04-07 is a Tuesday
        fake = datetime(2026, 4, 7, 7, 59, tzinfo=timezone.utc)
        self.assertFalse(self._open_with_frozen_time(fake))

    def test_shield_closed_at_21_utc(self):
        """TC-023: Tuesday 21:00 UTC → closed (NYSE close is exclusive bound)."""
        fake = datetime(2026, 4, 7, 21, 0, tzinfo=timezone.utc)
        self.assertFalse(self._open_with_frozen_time(fake))

    def test_shield_closed_after_close(self):
        """TC-023b: Tuesday 22:00 UTC → closed."""
        fake = datetime(2026, 4, 7, 22, 0, tzinfo=timezone.utc)
        self.assertFalse(self._open_with_frozen_time(fake))

    def test_shield_closed_christmas(self):
        """TC-024: Thursday 2025-12-25 14:00 UTC (Christmas) → closed (holiday)."""
        # Christmas 2025 is a Thursday — weekday check passes, holiday check fails it
        fake = datetime(2025, 12, 25, 14, 0, tzinfo=timezone.utc)
        self.assertFalse(self._open_with_frozen_time(fake))

    def test_shield_open_normal_tuesday(self):
        """TC-025: Tuesday 2026-04-07 14:00 UTC → open."""
        fake = datetime(2026, 4, 7, 14, 0, tzinfo=timezone.utc)
        self.assertTrue(self._open_with_frozen_time(fake))

    def test_shield_open_at_08_00_utc(self):
        """Boundary: 08:00 UTC exactly on a normal weekday → open."""
        fake = datetime(2026, 4, 7, 8, 0, tzinfo=timezone.utc)
        self.assertTrue(self._open_with_frozen_time(fake))


# ─────────────────────────────────────────────────────────────────────────────
# TC-026 to TC-029 — start-of-day and drawdown logic
# ─────────────────────────────────────────────────────────────────────────────

class TestShieldDrawdown(unittest.TestCase):

    def _make_summary(self, total_value: float) -> dict:
        return {"totalValue": total_value}

    def test_start_of_day_set_on_first_poll(self):
        """TC-026: _start_of_day_value set on first poll when market is open."""
        shield = _make_shield()
        shield._t212.get_account_summary = AsyncMock(
            return_value=self._make_summary(10_000.0)
        )

        with patch("aegis.shield.db") as mock_db, \
             patch.object(shield, "is_market_open", return_value=True):
            mock_db.insert_snapshot = AsyncMock()
            mock_db.insert_alert = AsyncMock()

            _run(shield._check())

        self.assertEqual(shield._start_of_day_value, 10_000.0)
        self.assertEqual(shield.last_net_liquidation, 10_000.0)

    def test_drawdown_formula(self):
        """TC-027: drawdown = (SOD - current) / SOD."""
        shield = _make_shield()
        shield._start_of_day_value = 10_000.0
        shield._last_day_seen = datetime.now(timezone.utc).toordinal()
        shield._t212.get_account_summary = AsyncMock(
            return_value=self._make_summary(9_000.0)
        )

        with patch("aegis.shield.db") as mock_db, \
             patch.object(shield, "is_market_open", return_value=True), \
             patch.object(shield, "_trigger_halt", new_callable=AsyncMock):
            mock_db.insert_snapshot = AsyncMock()

            _run(shield._check())

        self.assertAlmostEqual(shield.last_drawdown_pct, 0.10, places=6)

    def test_circuit_breaker_fires_at_10pct(self):
        """TC-028: _trigger_halt called when drawdown >= 10%."""
        shield = _make_shield()
        shield._start_of_day_value = 10_000.0
        shield._last_day_seen = datetime.now(timezone.utc).toordinal()
        shield._t212.get_account_summary = AsyncMock(
            return_value=self._make_summary(9_000.0)  # exactly 10% down
        )

        mock_halt = AsyncMock()
        with patch("aegis.shield.db") as mock_db, \
             patch.object(shield, "is_market_open", return_value=True), \
             patch.object(shield, "_trigger_halt", mock_halt):
            mock_db.insert_snapshot = AsyncMock()
            _run(shield._check())

        mock_halt.assert_called_once()
        args = mock_halt.call_args[0]
        self.assertAlmostEqual(args[1], 0.10, places=6)  # drawdown arg

    def test_circuit_breaker_silent_at_9point9pct(self):
        """TC-029: _trigger_halt NOT called at 9.9% drawdown."""
        shield = _make_shield()
        shield._start_of_day_value = 10_000.0
        shield._last_day_seen = datetime.now(timezone.utc).toordinal()
        # 9.9% drop: 10000 * (1 - 0.099) = 9010
        shield._t212.get_account_summary = AsyncMock(
            return_value=self._make_summary(9_010.0)
        )

        mock_halt = AsyncMock()
        with patch("aegis.shield.db") as mock_db, \
             patch.object(shield, "is_market_open", return_value=True), \
             patch.object(shield, "_trigger_halt", mock_halt):
            mock_db.insert_snapshot = AsyncMock()
            _run(shield._check())

        mock_halt.assert_not_called()


# ─────────────────────────────────────────────────────────────────────────────
# TC-030 to TC-031 — halt behaviour
# ─────────────────────────────────────────────────────────────────────────────

class TestShieldHalt(unittest.TestCase):

    def test_halt_cancels_all_orders(self):
        """TC-030: cancel_all_orders called when Shield triggers."""
        t212 = AsyncMock()
        t212.cancel_all_orders = AsyncMock(return_value=[])
        shield = AegisShield(t212, AsyncMock(), telegram=None)

        with patch("aegis.shield.db") as mock_db:
            mock_db.insert_alert = AsyncMock()
            _run(shield._trigger_halt(9_000.0, 0.10))

        t212.cancel_all_orders.assert_awaited_once()

    def test_halt_sends_telegram_alert(self):
        """TC-031: Telegram send_alert(urgent=True) called on halt."""
        t212 = AsyncMock()
        t212.cancel_all_orders = AsyncMock(return_value=[])
        telegram = AsyncMock()
        telegram.send_alert = AsyncMock()
        shield = AegisShield(t212, AsyncMock(), telegram=telegram)

        with patch("aegis.shield.db") as mock_db:
            mock_db.insert_alert = AsyncMock()
            _run(shield._trigger_halt(9_000.0, 0.10))

        telegram.send_alert.assert_awaited_once()
        _, kwargs = telegram.send_alert.call_args
        self.assertTrue(kwargs.get("urgent", False))

    def test_halt_triggered_flag_set(self):
        """After _trigger_halt, _triggered is True (no double-trigger)."""
        t212 = AsyncMock()
        t212.cancel_all_orders = AsyncMock(return_value=[])
        shield = AegisShield(t212, AsyncMock(), telegram=None)

        with patch("aegis.shield.db") as mock_db:
            mock_db.insert_alert = AsyncMock()
            _run(shield._trigger_halt(9_000.0, 0.10))

        self.assertTrue(shield._triggered)


# ─────────────────────────────────────────────────────────────────────────────
# TC-032 — daily reset
# ─────────────────────────────────────────────────────────────────────────────

class TestShieldDailyReset(unittest.TestCase):

    def test_daily_reset_clears_state(self):
        """TC-032: After _reset_daily, SOD value is None and triggered is False."""
        shield = _make_shield()
        shield._start_of_day_value = 10_000.0
        shield._triggered = True

        _run(shield._reset_daily())

        self.assertIsNone(shield._start_of_day_value)
        self.assertFalse(shield._triggered)


# ─────────────────────────────────────────────────────────────────────────────
# TC-033 — exception survival
# ─────────────────────────────────────────────────────────────────────────────

class TestShieldExceptionSurvival(unittest.TestCase):

    def test_run_loop_survives_t212_exception(self):
        """TC-033: polling loop continues after T212 throws an exception."""
        t212 = AsyncMock()
        t212.get_account_summary.side_effect = RuntimeError("T212 unreachable")
        telegram = AsyncMock()
        telegram.send_alert = AsyncMock()
        shield = AegisShield(
            t212, AsyncMock(), telegram=telegram, poll_interval_seconds=0
        )

        async def _run_one_cycle():
            with patch("aegis.shield.db") as mock_db:
                mock_db.insert_alert = AsyncMock()
                mock_db.insert_snapshot = AsyncMock()
                task = asyncio.create_task(shield.run())
                await asyncio.sleep(0.05)
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                # Alert was recorded — loop handled the error gracefully
                mock_db.insert_alert.assert_called()

        asyncio.run(_run_one_cycle())


if __name__ == "__main__":
    unittest.main()
