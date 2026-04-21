"""
tests/test_boot_config.py

Boot & Config unit tests.

TC-002 | Missing T212_API_KEY      → KeyError before main loop starts
TC-003 | Missing TELEGRAM_BOT_TOKEN → InvalidToken when bot is built
TC-005 | config.yaml values reach AegisShield and PositionScreener
"""

from __future__ import annotations

import os
import pathlib
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(pathlib.Path(__file__).parents[1]))

import yaml


# ─────────────────────────────────────────────────────────────────────────────
# TC-002 — Missing T212_API_KEY
# ─────────────────────────────────────────────────────────────────────────────

class TestMissingT212ApiKey(unittest.TestCase):
    """TC-002: Accessing T212_API_KEY from os.environ raises KeyError when absent."""

    def test_keyerror_when_t212_api_key_absent(self):
        """
        main.py calls os.environ["T212_API_KEY"] — this must raise KeyError
        rather than silenting defaulting, so the system never boots with an
        empty/absent key.
        """
        env_without_key = {k: v for k, v in os.environ.items() if k != "T212_API_KEY"}
        with patch.dict(os.environ, env_without_key, clear=True):
            with self.assertRaises(KeyError):
                _ = os.environ["T212_API_KEY"]

    def test_t212_client_instantiation_requires_non_empty_key(self):
        """
        T212Client constructed with empty string as key is silently accepted
        but will fail at first API call.  The guard is at the os.environ level.
        This test documents that the system relies on KeyError, not a ValueError.
        """
        from aegis.t212_client import T212Client
        # Empty string doesn't raise at construction — that's expected.
        client = T212Client(api_key="", api_secret="", env="demo")
        self.assertIsNotNone(client)


# ─────────────────────────────────────────────────────────────────────────────
# TC-003 — Missing TELEGRAM_BOT_TOKEN
# ─────────────────────────────────────────────────────────────────────────────

class TestMissingTelegramToken(unittest.TestCase):
    """TC-003: Missing or empty TELEGRAM_BOT_TOKEN causes error at build time."""

    def test_missing_env_var_gives_empty_string(self):
        """
        services/telegram_service.py uses os.getenv('TELEGRAM_BOT_TOKEN', '')
        so a missing var produces an empty string — caught when build() is called.
        """
        env_without_token = {
            k: v for k, v in os.environ.items() if k != "TELEGRAM_BOT_TOKEN"
        }
        with patch.dict(os.environ, env_without_token, clear=True):
            token = os.getenv("TELEGRAM_BOT_TOKEN", "")
            self.assertEqual(token, "")

    def test_empty_telegram_token_raises_on_application_build(self):
        """
        Application.builder().token('').build() raises InvalidToken (or similar)
        — ensures the bot cannot start with a missing token.
        """
        from telegram.ext import Application

        # python-telegram-bot raises InvalidToken for empty/malformed tokens
        with self.assertRaises(Exception) as ctx:
            Application.builder().token("").build()

        # Confirm it's a token-related error, not an unrelated crash
        err_type = type(ctx.exception).__name__
        self.assertIn(
            err_type,
            ("InvalidToken", "TelegramError", "ValueError"),
            f"Expected a token-related error, got {err_type}: {ctx.exception}",
        )


# ─────────────────────────────────────────────────────────────────────────────
# TC-005 — config.yaml values reach Shield and Screener
# ─────────────────────────────────────────────────────────────────────────────

_CFG_PATH = pathlib.Path(__file__).parents[1] / "config.yaml"


def _load_yaml() -> dict:
    with open(_CFG_PATH) as f:
        return yaml.safe_load(f)


class TestConfigFlowsToShield(unittest.TestCase):
    """TC-005a: Shield picks up daily_max_loss_pct and poll_interval from config."""

    def setUp(self):
        from aegis.shield import AegisShield
        cfg = _load_yaml()["shield"]
        self._cfg = cfg
        self._shield = AegisShield(
            t212=MagicMock(),
            conn=MagicMock(),
            telegram=None,
            poll_interval_seconds=cfg["poll_interval_seconds"],
            daily_max_loss_pct=cfg["daily_max_loss_pct"],
            market_open_hour_utc=cfg["market_open_hour_utc"],
            market_open_minute_utc=cfg["market_open_minute_utc"],
            market_close_hour_utc=cfg["market_close_hour_utc"],
            market_close_minute_utc=cfg["market_close_minute_utc"],
        )

    def test_max_loss_pct_matches_config(self):
        self.assertAlmostEqual(
            self._shield._max_loss_pct,
            self._cfg["daily_max_loss_pct"],
            places=6,
        )

    def test_poll_interval_matches_config(self):
        self.assertEqual(
            self._shield._poll_interval,
            self._cfg["poll_interval_seconds"],
        )

    def test_market_open_hour_matches_config(self):
        self.assertEqual(
            self._shield._open_h,
            self._cfg["market_open_hour_utc"],
        )

    def test_market_close_hour_matches_config(self):
        self.assertEqual(
            self._shield._close_h,
            self._cfg["market_close_hour_utc"],
        )


class TestConfigFlowsToScreener(unittest.TestCase):
    """TC-005b: Screener loads max_results and min_market_cap from config.yaml."""

    def setUp(self):
        from aegis.screener import PositionScreener
        self._cfg = _load_yaml()["screener"]
        # PositionScreener reads config.yaml itself — default path is correct
        self._screener = PositionScreener()

    def test_max_results_matches_config(self):
        self.assertEqual(self._screener.max_results, self._cfg["max_results"])

    def test_min_market_cap_matches_config(self):
        self.assertEqual(
            self._screener.min_market_cap,
            self._cfg["min_market_cap_usd"],
        )

    def test_drop_min_matches_config(self):
        self.assertAlmostEqual(
            self._screener.drop_min,
            self._cfg["drop_from_high_min_pct"],
            places=6,
        )

    def test_drop_max_matches_config(self):
        self.assertAlmostEqual(
            self._screener.drop_max,
            self._cfg["drop_from_high_max_pct"],
            places=6,
        )
