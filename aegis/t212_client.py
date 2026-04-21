"""
aegis/t212_client.py — Trading 212 REST API client (async, httpx)

Single shared instance; all Aegis components go through this class.
No other file in the project talks to Trading 212 directly.

Auth: HTTP Basic (api_key:api_secret Base64-encoded) — per T212 API v0 docs.

Quantity sign convention (no separate buy/sell endpoints):
  positive quantity → buy / entry
  negative quantity → sell / exit

Rate-limit strategy:
  1. Proactive: before each request, sleep until reset if remaining < buffer.
  2. Reactive 429: sleep until x-ratelimit-reset, then retry.
  3. 5xx / timeout: exponential back-off with jitter, up to retry_max_backoff_seconds.
  4. After retry_max_consecutive_failures in a row → raise CircuitBreakerError.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from typing import Any

import httpx

log = logging.getLogger(__name__)


class CircuitBreakerError(RuntimeError):
    """Raised after too many consecutive API failures."""


class T212Client:
    """Async Trading 212 REST API client."""

    _BASE_URLS = {
        "demo": "https://demo.trading212.com/api/v0",
        "live": "https://live.trading212.com/api/v0",
    }

    def __init__(
        self,
        api_key: str,
        api_secret: str,
        env: str = "demo",
        *,
        rate_limit_buffer_pct: float = 0.20,
        retry_initial_backoff_seconds: float = 2.0,
        retry_max_backoff_seconds: float = 300.0,
        retry_max_consecutive_failures: int = 3,
    ) -> None:
        if env not in self._BASE_URLS:
            raise ValueError(f"env must be 'demo' or 'live', got {env!r}")
        self._base_url = self._BASE_URLS[env]
        self._env = env
        self._rate_limit_buffer_pct = rate_limit_buffer_pct
        self._retry_initial_backoff = retry_initial_backoff_seconds
        self._retry_max_backoff = retry_max_backoff_seconds
        self._retry_max_failures = retry_max_consecutive_failures

        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            auth=httpx.BasicAuth(api_key, api_secret),
            headers={"Content-Type": "application/json"},
            timeout=httpx.Timeout(30.0),
        )

        # Rate-limit state (updated from response headers)
        self._rl_limit: int = 1000
        self._rl_remaining: int = 1000
        self._rl_reset: float = 0.0   # epoch seconds

        self._consecutive_failures: int = 0

    # ─────────────────────────────────────────────────────────────────────────
    # Public API methods
    # ─────────────────────────────────────────────────────────────────────────

    async def get_account_summary(self) -> dict[str, Any]:
        """GET /equity/account/summary"""
        return await self._request("GET", "/equity/account/summary")

    async def get_open_orders(self) -> list[dict[str, Any]]:
        """GET /equity/orders — returns all open/pending orders."""
        data = await self._request("GET", "/equity/orders")
        # API returns {"items": [...]} or a plain list depending on version
        if isinstance(data, dict):
            return data.get("items", [])
        return data  # type: ignore[return-value]

    async def cancel_order(self, order_id: str) -> bool:
        """DELETE /equity/orders/{id} — returns True on success."""
        try:
            await self._request("DELETE", f"/equity/orders/{order_id}")
            return True
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                log.warning("Order %s not found (already filled/cancelled?)", order_id)
                return False
            raise

    async def cancel_all_orders(self) -> list[str]:
        """Cancel every open order. Returns list of successfully cancelled IDs."""
        orders = await self.get_open_orders()
        cancelled: list[str] = []
        for order in orders:
            oid = str(order.get("id", ""))
            if oid and await self.cancel_order(oid):
                cancelled.append(oid)
        log.info("Cancelled %d orders", len(cancelled))
        return cancelled

    async def place_market_order(
        self, ticker: str, quantity: float
    ) -> dict[str, Any]:
        """
        POST /equity/orders/market
        quantity > 0 → buy; quantity < 0 → sell
        """
        payload = {"ticker": ticker, "quantity": quantity}
        return await self._request("POST", "/equity/orders/market", json=payload)

    async def place_limit_order(
        self, ticker: str, quantity: float, limit_price: float
    ) -> dict[str, Any]:
        """
        POST /equity/orders/limit
        quantity > 0 → buy; quantity < 0 → sell
        """
        payload = {
            "ticker": ticker,
            "quantity": quantity,
            "limitPrice": limit_price,
            "timeValidity": "GOOD_TILL_CANCEL",
        }
        return await self._request("POST", "/equity/orders/limit", json=payload)

    async def get_positions(self) -> list[dict[str, Any]]:
        """GET /equity/portfolio — open positions with P&L."""
        data = await self._request("GET", "/equity/portfolio")
        if isinstance(data, dict):
            return data.get("items", [])
        return data  # type: ignore[return-value]

    async def get_order_history(self, cursor: str | None = None, limit: int = 50) -> dict:
        """
        GET /history/orders — paginated order execution history.

        Returns filled/cancelled orders with execution details.
        Response structure:
        {
            "items": [
                {
                    "orderId": "12345",
                    "status": "filled" | "cancelled",
                    "ticker": "AAPL_US_EQ",
                    "filledQuantity": 10.0,
                    "filledValue": 1750.50,
                    "dateExecuted": "2026-04-15T14:35:20Z"
                },
                ...
            ],
            "nextPagePath": "/history/orders?cursor=xyz"  # None if last page
        }

        Note: If T212 API doesn't support this endpoint yet, this will fail.
        Fallback: detect fills by order disappearance from /equity/orders.
        """
        params: dict[str, Any] = {"limit": limit}
        if cursor:
            params["cursor"] = cursor
        return await self._request("GET", "/history/orders", params=params)

    async def get_dividends(self, cursor: str | None = None) -> dict:
        """
        GET /history/dividends — paginated dividend payment history.

        Returns the raw T212 response dict:
        {
            "items": [
                {
                    "ticker":      "AAPL_US_EQ",
                    "amount":      12.34,       # gross dividend credited
                    "quantity":    10.5,         # shares held at ex-div date
                    "grossAmountPerShare": 1.18,
                    "paidOn":      "2025-11-15T00:00:00Z"
                },
                ...
            ],
            "nextPagePath": "/history/dividends?cursor=xyz"  # None if last page
        }

        Pass the cursor from a previous response's nextPagePath to paginate.
        """
        params: dict[str, str] = {}
        if cursor:
            params["cursor"] = cursor
        return await self._request("GET", "/history/dividends", params=params)

    async def get_all_dividends(self) -> list[dict]:
        """Fetch all dividend history pages and return a flat list of items."""
        items: list[dict] = []
        cursor: str | None = None

        while True:
            page = await self.get_dividends(cursor=cursor)
            items.extend(page.get("items", []))
            next_path: str | None = page.get("nextPagePath")
            if not next_path:
                break
            # Extract cursor value from path, e.g. "/history/dividends?cursor=xyz"
            from urllib.parse import urlparse, parse_qs
            qs = parse_qs(urlparse(next_path).query)
            cursors = qs.get("cursor", [])
            cursor = cursors[0] if cursors else None
            if not cursor:
                break

        return items

    async def close(self) -> None:
        """Gracefully close the underlying httpx client."""
        await self._client.aclose()

    # ─────────────────────────────────────────────────────────────────────────
    # Request engine
    # ─────────────────────────────────────────────────────────────────────────

    async def _request(
        self,
        method: str,
        path: str,
        **kwargs: Any,
    ) -> Any:
        """
        Execute an HTTP request with:
          - Proactive rate-limit throttling
          - 429 reactive retry
          - 5xx / timeout exponential back-off with jitter
          - CircuitBreakerError after too many consecutive failures
        """
        attempt = 0
        while True:
            await self._maybe_sleep_for_rate_limit()

            try:
                response = await self._client.request(method, path, **kwargs)
                self._update_rate_limit_state(response)

                if response.status_code == 429:
                    wait = self._seconds_until_rate_limit_reset()
                    log.warning("429 rate-limited on %s %s — sleeping %.1fs", method, path, wait)
                    await asyncio.sleep(wait + 1)
                    continue  # retry without counting as a failure

                response.raise_for_status()
                self._consecutive_failures = 0

                if response.content:
                    return response.json()
                return {}

            except (httpx.TimeoutException, httpx.ConnectError) as exc:
                self._consecutive_failures += 1
                self._check_circuit_breaker(method, path)
                wait = self._backoff(attempt, base=self._retry_initial_backoff)
                log.warning(
                    "Network error on %s %s (attempt %d): %s — retrying in %.1fs",
                    method, path, attempt + 1, exc, wait,
                )
                await asyncio.sleep(wait)
                attempt += 1

            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                if status >= 500:
                    self._consecutive_failures += 1
                    self._check_circuit_breaker(method, path)
                    wait = self._backoff(attempt, base=self._retry_initial_backoff)
                    log.warning(
                        "%d error on %s %s (attempt %d) — retrying in %.1fs",
                        status, method, path, attempt + 1, wait,
                    )
                    await asyncio.sleep(wait)
                    attempt += 1
                else:
                    # 4xx (except 429 handled above) — do not retry
                    self._consecutive_failures = 0
                    log.error("%d on %s %s: %s", status, method, path, exc.response.text)
                    raise

    # ─────────────────────────────────────────────────────────────────────────
    # Rate-limit helpers
    # ─────────────────────────────────────────────────────────────────────────

    def _update_rate_limit_state(self, response: httpx.Response) -> None:
        headers = response.headers
        try:
            if "x-ratelimit-limit" in headers:
                self._rl_limit = int(headers["x-ratelimit-limit"])
            if "x-ratelimit-remaining" in headers:
                self._rl_remaining = int(headers["x-ratelimit-remaining"])
            if "x-ratelimit-reset" in headers:
                # Value is epoch seconds or milliseconds — normalise
                raw = int(headers["x-ratelimit-reset"])
                self._rl_reset = raw / 1000 if raw > 1e10 else float(raw)
        except (ValueError, TypeError):
            pass  # Malformed headers — keep previous state

    async def _maybe_sleep_for_rate_limit(self) -> None:
        buffer = self._rate_limit_buffer_pct * self._rl_limit
        if self._rl_remaining < buffer:
            wait = self._seconds_until_rate_limit_reset()
            if wait > 0:
                log.info(
                    "Proactive rate-limit throttle: %d remaining (buffer=%.0f) — sleeping %.1fs",
                    self._rl_remaining, buffer, wait,
                )
                await asyncio.sleep(wait + 0.5)

    def _seconds_until_rate_limit_reset(self) -> float:
        return max(0.0, self._rl_reset - time.time())

    # ─────────────────────────────────────────────────────────────────────────
    # Back-off & circuit breaker
    # ─────────────────────────────────────────────────────────────────────────

    def _backoff(self, attempt: int, *, base: float) -> float:
        """Exponential back-off with ±20% jitter, capped at max."""
        raw = base * (2 ** attempt)
        jitter = random.uniform(-0.2 * raw, 0.2 * raw)
        return min(raw + jitter, self._retry_max_backoff)

    def _check_circuit_breaker(self, method: str, path: str) -> None:
        if self._consecutive_failures >= self._retry_max_failures:
            raise CircuitBreakerError(
                f"T212 API unreachable after {self._consecutive_failures} "
                f"consecutive failures on {method} {path}"
            )
