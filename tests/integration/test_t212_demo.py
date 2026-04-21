"""
tests/integration/test_t212_demo.py

Integration tests against the Trading 212 DEMO environment.
Requires T212_API_KEY (and optionally T212_API_SECRET) in .env.

Covers: TC-010, TC-011, TC-012, TC-013, TC-014, TC-015 from TEST_PLAN.md

Run with:
    pytest tests/integration/test_t212_demo.py -v -m integration
"""

from __future__ import annotations

import asyncio
import os
import sys
import time
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from dotenv import load_dotenv
load_dotenv()

from aegis.t212_client import T212Client, CircuitBreakerError


def _run(coro):
    return asyncio.run(coro)


# ─────────────────────────────────────────────────────────────────────────────
# TC-004 — Demo base URL
# ─────────────────────────────────────────────────────────────────────────────

class TestT212DemoBaseUrl(unittest.TestCase):
    """TC-004: T212_ENV=demo routes to demo.trading212.com."""

    def test_demo_base_url(self):
        client = T212Client("key", "secret", env="demo")
        self.assertIn("demo.trading212.com", client._base_url)

    def test_live_base_url(self):
        client = T212Client("key", "secret", env="live")
        self.assertIn("live.trading212.com", client._base_url)

    def test_invalid_env_raises(self):
        with self.assertRaises(ValueError):
            T212Client("key", "secret", env="staging")


# ─────────────────────────────────────────────────────────────────────────────
# TC-013 — Rate-limit backoff (unit — no real network)
# ─────────────────────────────────────────────────────────────────────────────

class TestT212RateLimitBackoff(unittest.TestCase):
    """TC-013: 429 response triggers sleep before retry."""

    def test_429_triggers_sleep_then_retry(self):
        """Mock a 429 followed by 200; assert asyncio.sleep was awaited."""
        client = T212Client("k", "s", env="demo")

        # First response: 429 with reset header 1 second from now
        reset_epoch = int(time.time()) + 1
        resp_429 = httpx.Response(
            429,
            headers={"x-ratelimit-reset": str(reset_epoch)},
            request=httpx.Request("GET", "https://demo.trading212.com/api/v0/test"),
        )
        resp_200 = httpx.Response(
            200,
            content=b'{"totalValue": 10000.0}',
            request=httpx.Request("GET", "https://demo.trading212.com/api/v0/test"),
        )

        responses = iter([resp_429, resp_200])

        async def fake_request(method, path, **kwargs):
            return next(responses)

        client._client.request = fake_request  # type: ignore[method-assign]

        sleep_calls: list[float] = []
        original_sleep = asyncio.sleep

        async def mock_sleep(seconds: float):
            sleep_calls.append(seconds)

        with patch("aegis.t212_client.asyncio.sleep", side_effect=mock_sleep):
            result = _run(client._request("GET", "/test"))

        self.assertIn("totalValue", result)
        self.assertTrue(len(sleep_calls) >= 1, "asyncio.sleep should have been called for 429")


# ─────────────────────────────────────────────────────────────────────────────
# TC-014 — Circuit breaker
# ─────────────────────────────────────────────────────────────────────────────

class TestT212CircuitBreaker(unittest.TestCase):
    """TC-014: CircuitBreakerError raised after retry_max_consecutive_failures."""

    def test_circuit_breaker_after_3_failures(self):
        """Three consecutive 500 errors → CircuitBreakerError on 3rd failure."""
        client = T212Client(
            "k", "s", env="demo",
            retry_max_consecutive_failures=3,
            retry_initial_backoff_seconds=0.001,
        )

        resp_500 = httpx.Response(
            500,
            content=b"Internal Server Error",
            request=httpx.Request("GET", "https://demo.trading212.com/api/v0/test"),
        )

        async def fake_request(method, path, **kwargs):
            return resp_500

        client._client.request = fake_request  # type: ignore[method-assign]

        with patch("aegis.t212_client.asyncio.sleep", new_callable=AsyncMock):
            with self.assertRaises(CircuitBreakerError):
                _run(client._request("GET", "/test"))


# ─────────────────────────────────────────────────────────────────────────────
# TC-015 — cancel_all_orders
# ─────────────────────────────────────────────────────────────────────────────

class TestT212CancelAllOrders(unittest.TestCase):
    """TC-015: cancel_all_orders fetches open orders then DELETEs each."""

    def test_cancel_all_orders_calls_delete_for_each(self):
        """Mock 2 open orders; verify cancel_order called twice."""
        client = T212Client("k", "s", env="demo")

        fake_orders = [{"id": "order-1"}, {"id": "order-2"}]

        client.get_open_orders = AsyncMock(return_value=fake_orders)
        client.cancel_order = AsyncMock(return_value=True)

        result = _run(client.cancel_all_orders())

        self.assertEqual(client.cancel_order.await_count, 2)
        # Both IDs should appear in results
        self.assertIn("order-1", result)
        self.assertIn("order-2", result)

    def test_cancel_all_orders_empty_returns_empty_list(self):
        """No open orders → cancel_all_orders returns []."""
        client = T212Client("k", "s", env="demo")
        client.get_open_orders = AsyncMock(return_value=[])
        client.cancel_order = AsyncMock(return_value=True)

        result = _run(client.cancel_all_orders())

        self.assertEqual(result, [])
        client.cancel_order.assert_not_awaited()


# ─────────────────────────────────────────────────────────────────────────────
# TC-010 to TC-012 — Live demo API connectivity
# Skipped when T212_API_KEY not present
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.integration
class TestT212DemoConnectivity:
    """Requires real T212_API_KEY in .env. Run with: pytest -m integration"""

    @staticmethod
    def _make_client():
        """Fresh T212Client for each test (avoids cross-event-loop httpx issues)."""
        from aegis.t212_client import T212Client
        return T212Client(
            os.environ["T212_API_KEY"],
            os.environ.get("T212_API_SECRET", ""),
            env="demo",
        )

    def test_account_summary_returns_total_value(self):
        """TC-010: GET /equity/account/summary returns valid response."""
        async def _run():
            client = self._make_client()
            try:
                return await client.get_account_summary()
            finally:
                await client.close()
        summary = asyncio.run(_run())
        assert "totalValue" in summary
        assert isinstance(summary["totalValue"], (int, float))
        assert summary["totalValue"] > 0, "Demo account should have a positive balance"

    def test_portfolio_returns_list(self):
        """TC-011: GET /equity/portfolio returns a JSON list."""
        async def _run():
            client = self._make_client()
            try:
                return await client.get_positions()
            finally:
                await client.close()
        positions = asyncio.run(_run())
        assert isinstance(positions, list)

    def test_orders_returns_list(self):
        """TC-012: GET /equity/orders returns a JSON list."""
        async def _run():
            client = self._make_client()
            try:
                return await client.get_open_orders()
            finally:
                await client.close()
        orders = asyncio.run(_run())
        assert isinstance(orders, list)

    def test_demo_env_not_live(self):
        """TC-004: client is using demo.trading212.com, never live."""
        client = self._make_client()
        assert "demo.trading212.com" in client._base_url
        assert "live" not in client._base_url


# ─────────────────────────────────────────────────────────────────────────────
# TC-045, TC-046 — Screener data sources
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.integration
class TestScreenerDataSources:
    """Smoke tests for screener data sources (internet required)."""

    def test_eu_tickers_have_correct_suffixes(self):
        """TC-045: EU tickers contain expected exchange suffixes."""
        from aegis.screener import _fetch_eu_tickers
        tickers = _fetch_eu_tickers()
        assert len(tickers) > 50, "Expected at least 50 EU tickers"
        valid_suffixes = (".PA", ".DE", ".L", ".AS", ".MC", ".MI", ".SW")
        assert all(
            any(t.endswith(sfx) for sfx in valid_suffixes) for t in tickers
        ), f"Found ticker without valid suffix: {[t for t in tickers if not any(t.endswith(s) for s in valid_suffixes)][:5]}"

    def test_us_tickers_count_above_5000(self):
        """TC-046: US tickers from SEC EDGAR returns at least 5 000 tickers."""
        from aegis.screener import _fetch_us_tickers
        tickers = _fetch_us_tickers()
        assert len(tickers) >= 5_000, f"Expected ≥5000 US tickers, got {len(tickers)}"
