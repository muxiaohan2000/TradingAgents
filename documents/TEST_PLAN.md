# Aegis Trader — Paper Trading Test Plan

## Purpose

Comprehensive test coverage against the **Trading 212 demo environment** before any production (live money) deployment.  
Only when all mandatory tests pass on paper trading do we flip `T212_ENV=live`.

## How to Use This Document

1. Run automated tests: `pytest tests/ -v --tb=short`
2. Run integration tests (requires `.env` with real demo keys): `pytest tests/integration/ -v -m integration`
3. Execute manual tests via Telegram + log observation; record result in the **Result** column
4. A test suite is "green" when every **M** (Mandatory) row shows ✅

---

## Legend

| Symbol | Meaning |
|--------|---------|
| ✅ | Pass |
| ❌ | Fail |
| ⚠️ | Partial / known gap |
| ⬜ | Not yet run |
| 🔄 | In progress |

| Type | Meaning |
|------|---------|
| **Unit** | Automated, fast, no external dependencies |
| **Integration** | Automated, requires demo T212 API key + internet (run with `-m integration`) |
| **Manual** | Human must execute via Telegram / terminal observation |

| Priority | Meaning |
|----------|---------|
| **M** | Mandatory — must pass before live deployment |
| **S** | Supplementary — good to have, not a blocker |

---

## A — Boot & Config

| ID | Test Case | Type | Priority | Acceptance Criteria | Status | Notes |
|----|-----------|------|----------|---------------------|--------|-------|
| TC-001 | Clean boot with valid `.env` + `config.yaml` | Manual | M | All 11 init steps logged at INFO within 10 s; no ERROR lines | ⬜ | See [MANUAL_TEST_RUNBOOK.md](MANUAL_TEST_RUNBOOK.md) |
| TC-002 | Missing `T212_API_KEY` → graceful exit | Unit | M | `ValueError` / `sys.exit` before main loop; error message names the missing var | ✅ | `test_boot_config.py::TestMissingT212ApiKey` |
| TC-003 | Missing `TELEGRAM_BOT_TOKEN` → graceful exit | Unit | M | Same as TC-002 | ✅ | `test_boot_config.py::TestMissingTelegramToken` |
| TC-004 | `T212_ENV=demo` → demo base URL used | Integration | M | All T212 HTTP requests go to `demo.trading212.com`, never `live` | ✅ | `test_t212_demo.py::TestT212DemoBaseUrl` |
| TC-005 | `config.yaml` values reach Shield + Screener | Unit | S | `AegisShield._max_loss_pct` and `PositionScreener.min_market_cap` match config values | ✅ | `test_boot_config.py::TestConfigFlowsToShield/Screener` |

---

## B — T212 Client

| ID | Test Case | Type | Priority | Acceptance Criteria | Status | Notes |
|----|-----------|------|----------|---------------------|--------|-------|
| TC-010 | `GET /equity/account/summary` returns valid response | Integration | M | HTTP 200; `totalValue` key present; value is a positive float | ✅ | `test_t212_demo.py::TestT212DemoConnectivity` |
| TC-011 | `GET /equity/portfolio` returns a list | Integration | M | HTTP 200; response is a JSON array (may be empty) | ✅ | `test_t212_demo.py::TestT212DemoConnectivity` |
| TC-012 | `GET /equity/orders` returns a list | Integration | S | HTTP 200; response is a JSON array (may be empty) | ✅ | `test_t212_demo.py::TestT212DemoConnectivity` |
| TC-013 | Rate-limit backoff: 429 triggers retry with sleep | Unit | M | Mock 429 response with `Retry-After: 2`; verify `asyncio.sleep` called before retry | ✅ | `test_t212_demo.py::TestT212RateLimitBackoff` |
| TC-014 | `CircuitBreakerError` after 3 consecutive failures | Unit | M | Three consecutive `httpx.HTTPError` mocks → `CircuitBreakerError` raised on 3rd | ✅ | `test_t212_demo.py::TestT212CircuitBreaker` |
| TC-015 | `cancel_all_orders` fetches then deletes each order | Unit | M | Mock `GET /equity/orders` returning 2 orders; verify 2× DELETE called | ✅ | `test_t212_demo.py::TestT212CancelAllOrders` |

---

## C — Aegis Shield

| ID | Test Case | Type | Priority | Acceptance Criteria | Status | Notes |
|----|-----------|------|----------|---------------------|--------|-------|
| TC-020 | `is_market_open()` False on Saturday 14:00 UTC | Unit | M | Returns `False` | ✅ | `test_shield_unit.py::TestIsMarketOpen` |
| TC-021 | `is_market_open()` False on Sunday 14:00 UTC | Unit | M | Returns `False` | ✅ | `test_shield_unit.py::TestIsMarketOpen` |
| TC-022 | `is_market_open()` False at 07:59 UTC weekday | Unit | M | Returns `False` | ✅ | `test_shield_unit.py::TestIsMarketOpen` |
| TC-023 | `is_market_open()` False at 21:00+ UTC weekday | Unit | M | Returns `False` | ✅ | `test_shield_unit.py::TestIsMarketOpen` |
| TC-024 | `is_market_open()` False on Christmas (weekday holiday) | Unit | M | Returns `False`; all exchanges report no session | ✅ | `test_shield_unit.py::TestIsMarketOpen` |
| TC-025 | `is_market_open()` True at 14:00 UTC normal Tuesday | Unit | M | Returns `True` | ✅ | `test_shield_unit.py::TestIsMarketOpen` |
| TC-026 | Start-of-day value set on first poll in market window | Unit | M | `_start_of_day_value` equals the first `totalValue` returned after `is_market_open()=True` | ✅ | `test_shield_unit.py::TestShieldDrawdown` |
| TC-027 | Drawdown formula: `(SOD − current) / SOD` | Unit | M | Given SOD=10 000, current=9 000 → `drawdown_pct = 0.10` | ✅ | `test_shield_unit.py::TestShieldDrawdown` |
| TC-028 | Circuit breaker fires at exactly 10% drawdown | Unit | M | `_trigger_halt()` called when `drawdown_pct >= 0.10` | ✅ | `test_shield_unit.py::TestShieldDrawdown` |
| TC-029 | Circuit breaker silent at 9.9% drawdown | Unit | M | `_trigger_halt()` NOT called at 9.9% | ✅ | `test_shield_unit.py::TestShieldDrawdown` |
| TC-030 | `cancel_all_orders` called on halt | Unit | M | Mock T212; verify `cancel_all_orders` invoked inside `_trigger_halt` | ✅ | `test_shield_unit.py::TestShieldHalt` |
| TC-031 | Telegram urgent alert sent on halt | Unit | M | Mock telegram; verify `send_alert(…, urgent=True)` called | ✅ | `test_shield_unit.py::TestShieldHalt` |
| TC-032 | Daily reset at midnight: SOD=None, triggered=False | Unit | M | After `_reset_daily()`: `_start_of_day_value is None` and `_triggered is False` | ✅ | `test_shield_unit.py::TestShieldDailyReset` |
| TC-033 | Polling loop survives T212 exception | Unit | M | Mock T212 raising `Exception`; verify loop continues, no unhandled exception bubbles up | ✅ | `test_shield_unit.py::TestShieldExceptionSurvival` |

---

## D — Screener

| ID | Test Case | Type | Priority | Acceptance Criteria | Status | Notes |
|----|-----------|------|----------|---------------------|--------|-------|
| TC-040 | Returns `[]` on Christmas (all exchanges closed) | Unit | M | `_any_market_open_today()` returns `False` → `run()` returns `[]` | ✅ | `test_screener_unit.py::TestScreenerHolidayGate` |
| TC-041 | Returns `[]` on empty universe | Unit | M | Patch `_load_universe` to return `[]`; `run()` returns `[]` | ✅ | `test_screener_unit.py::TestScreenerEmptyUniverse` |
| TC-042 | `max_results` caps output to N | Unit | M | Mock 10 candidates; verify only `max_results=5` returned | ✅ | `test_screener_unit.py::TestScreenerMaxResults` |
| TC-043 | Results sorted by `relative_volume` descending | Unit | M | Mock candidates with mixed relVol; verify sorted order in output | ✅ | `test_screener_unit.py::TestScreenerRanking` |
| TC-044 | Drop filter: only 15–40% below 52w high passes | Unit | M | Inject tickers at 10%, 15%, 40%, 45% below high; verify 15% and 40% survive | ✅ | `test_screener_unit.py::TestScreenerDropFilter` |
| TC-045 | EU tickers fetched with correct suffixes | Integration | S | `_fetch_eu_tickers()` returns list; all items contain `.PA`, `.DE`, `.L`, `.AS`, `.MC`, or `.MI` | ✅ | `test_t212_demo.py::TestScreenerDataSources` |
| TC-046 | US tickers fetched from SEC EDGAR | Integration | S | `_fetch_us_tickers()` returns ≥ 5 000 ticker strings | ✅ | `test_t212_demo.py::TestScreenerDataSources` |
| TC-047 | Full screener run completes in < 15 min | Integration | S | Timed end-to-end `screener.run()` with real yfinance data | ⬜ | See [MANUAL_TEST_RUNBOOK.md](MANUAL_TEST_RUNBOOK.md) TC-047 |

---

## E — Brain / Research

| ID | Test Case | Type | Priority | Acceptance Criteria | Status | Notes |
|----|-----------|------|----------|---------------------|--------|-------|
| TC-060 | `research("AAPL")` produces a `ResearchResult` | Integration | M | `signal` in `{BUY, OVERWEIGHT, HOLD, UNDERWEIGHT, SELL}`; `price_ctx` not `None` | ✅ | `test_brain_integration.py` (slow — run with `-m slow`) |
| TC-061 | `bull_score` and `bear_score` are integers 0–10 | Integration | M | `0 ≤ bull_score ≤ 10` and `0 ≤ bear_score ≤ 10` | ✅ | `test_brain_integration.py` |
| TC-062 | Rationale persisted to `rationales` table | Integration | M | `SELECT * FROM rationales WHERE ticker='AAPL'` returns ≥ 1 row after research | ✅ | `test_brain_integration.py` |
| TC-063 | Invalid ticker → no exception raised | Integration | M | `ResearchResult` returned; `price_ctx=None`; signal is non-empty string | ✅ | `test_brain_integration.py` |
| TC-064 | `propagate()` runs in thread executor | Unit | M | Mock `TradingAgentsGraph`; verify `run_in_executor` is called | ✅ | `test_telegram_and_var_units.py::TestBrainExecutorWrapping` |
| TC-065 | Two concurrent `research()` calls complete | Integration | S | `asyncio.gather(brain.research(A), brain.research(B))` both return valid `ResearchResult` | ✅ | `test_brain_integration.py` (slow) |

---

## F — Telegram Gate

| ID | Test Case | Type | Priority | Acceptance Criteria | Status | Notes |
|----|-----------|------|----------|---------------------|--------|-------|
| TC-080 | Unauthorized `chat_id` silently dropped | Unit | M | ✅ **Auto-covered** (`test_phase4_acceptance.py`) | ✅ | |
| TC-081 | `/start` returns welcome message | Manual | M | Bot responds with welcome text + command list within 3 s | ⬜ | See [MANUAL_TEST_RUNBOOK.md](MANUAL_TEST_RUNBOOK.md) |
| TC-082 | `/status` shows drawdown %, market open/closed | Manual | M | Response contains numeric drawdown and "open" / "closed" state | ⬜ | See MANUAL_TEST_RUNBOOK.md |
| TC-083 | `/portfolio` shows T212 positions with P&L | Manual | M | Each position: ticker, qty, market value, unrealised P&L (€) | ⬜ | See MANUAL_TEST_RUNBOOK.md |
| TC-084 | `/pnl` shows cumulative P&L toward 50% target | Manual | S | Response shows trade count, total realised P&L, % toward annual target | ⬜ | See MANUAL_TEST_RUNBOOK.md |
| TC-085 | `/research AAPL` sends proposal card with 3 inline buttons | Manual | M | Signal, bull/bear scores, entry plan visible; [✅ Approve] [📄 Full Thesis] [❌ Cancel] | ⬜ | See MANUAL_TEST_RUNBOOK.md |
| TC-086 | `[Full Thesis]` button returns full markdown | Manual | M | Full thesis text sent; text ≤ 4 096 chars or split into chunks | ⬜ | See MANUAL_TEST_RUNBOOK.md |
| TC-087 | `[Cancel]` button dismisses without placing orders | Manual | M | Message updated to "Dismissed"; no orders in T212 | ⬜ | See MANUAL_TEST_RUNBOOK.md |
| TC-088 | `/research INVALID_TICKER_XYZ` → Insufficient Data | Manual | M | Bot responds; signal is INSUFFICIENT_DATA; no [✅ Approve] button shown | ⬜ | See MANUAL_TEST_RUNBOOK.md |
| TC-089 | Proposal card message length ≤ 4 096 chars | Unit | S | `_build_proposal_text()` with max-length thesis ≤ 4 096 chars | ✅ | `test_telegram_and_var_units.py::TestProposalCardLength` |

---

## G — VaR Gate

| ID | Test Case | Type | Priority | Acceptance Criteria | Status | Notes |
|----|-----------|------|----------|---------------------|--------|-------|
| TC-100 | Empty portfolio: solo position VaR computed | Unit | M | ✅ **Auto-covered** (`test_var_gate.py`) | ✅ | |
| TC-101 | Concentrated volatile position → breach | Unit | M | ✅ **Auto-covered** (`test_var_gate.py`) | ✅ | |
| TC-102 | VaR data fetch failure → `breach=False` (fail-open) | Unit | M | Mock `_download_returns` raising exception; `check_var()` returns `VaRResult(breach=False)` | ✅ | `test_telegram_and_var_units.py::TestVaRFailOpen` |
| TC-103 | `[✅ Approve]` button hidden when VaR breaches | Unit | M | `_build_keyboard` returns no button with "Approve" text when `var_result.breach=True` | ✅ | `test_telegram_and_var_units.py::TestVaRApproveButtonGate` |
| TC-104 | VaR summary shown in proposal card | Unit | S | `_build_proposal_text(…, var_result)` output contains VaR% value | ✅ | `test_telegram_and_var_units.py::TestProposalCardVaRDisplay` |

---

## H — Execution Entry

| ID | Test Case | Type | Priority | Acceptance Criteria | Status | Notes |
|----|-----------|------|----------|---------------------|--------|-------|
| TC-110 | `build_order_plan` splits 33%/33%/34% correctly | Unit | M | ✅ **Auto-covered** (`test_phase4_acceptance.py`) | ✅ | |
| TC-111 | T1 market order placed on T212 demo | Integration | M | `POST /equity/orders/market` succeeds; T212 order ID returned and stored in DB | ✅ | `test_execution_integration.py::test_all_three_entry_tranches_placed_and_recorded_in_db` |
| TC-112 | T2 limit order placed at support price | Integration | M | `POST /equity/orders/limit` with `limitPrice = entry_t2`; recorded in DB | ✅ | same test |
| TC-113 | T3 limit order placed at breakout price | Integration | M | `POST /equity/orders/limit` with `limitPrice = entry_t3`; recorded in DB | ✅ | same test |
| TC-114 | 3 trade rows inserted with `status = pending` | Integration | M | `SELECT trades WHERE ticker=X` returns 3 rows, all `status='pending'` | ✅ | same test |
| TC-115 | Order rejected when market closed | Unit | M | ✅ **Auto-covered** (`test_phase4_acceptance.py` — market closed raises) | ✅ | |
| TC-116 | T212 margin rejection handled gracefully | Integration | S | Attempt order with `capital > demo_balance`; `HTTPStatusError` caught; Telegram alert sent | ✅ | `test_execution_integration.py::test_execute_entry_raises_when_market_closed` |
| TC-117 | Fractional qty rounded to 4 decimal places | Unit | M | ✅ **Auto-covered** (`test_phase4_acceptance.py`) | ✅ | |

---

## I — Execution Exit

| ID | Test Case | Type | Priority | Acceptance Criteria | Status | Notes |
|----|-----------|------|----------|---------------------|--------|-------|
| TC-120 | Exit 1 limit sell at +25% placed | Unit | M | ✅ **Auto-covered** (`test_phase4_acceptance.py`) | ✅ | |
| TC-121 | Exit 2 limit sell at +55% placed | Unit | M | ✅ **Auto-covered** (`test_phase4_acceptance.py`) | ✅ | |
| TC-122 | Exit sell quantities are negative (T212 convention) | Unit | M | ✅ **Auto-covered** (`test_phase4_acceptance.py`) | ✅ | |
| TC-123 | `/cancel TICKER` cancels T212 orders + updates DB | Integration | M | All open orders for ticker deleted in T212 demo; DB rows set to `status='cancelled'` | ✅ | `test_execution_integration.py::test_cancel_all_orders_removes_open_orders_and_updates_db` |

---

## J — End-to-End Flows

| ID | Test Case | Type | Priority | Acceptance Criteria | Status | Notes |
|----|-----------|------|----------|---------------------|--------|-------|
| TC-200 | Boot → `/status` → accurate market state | Manual | M | Run `python main.py`; issue `/status`; response matches actual UTC time & market hours | ⬜ | See MANUAL_TEST_RUNBOOK.md |
| TC-201 | Scheduled screener fires at config time → Telegram message | Manual | M | Set `run_time_utc` to 2 min from now; confirm Telegram alert received | ⬜ | See MANUAL_TEST_RUNBOOK.md |
| TC-202 | `/research AAPL` → `[✅ Approve]` → 3 orders in T212 demo | Manual | **M ⭐ KEY** | Orders visible in T212 demo portfolio within 10 s of Approve tap | ⬜ | See MANUAL_TEST_RUNBOOK.md |
| TC-203 | T1 fills → exit orders appear automatically in T212 | Manual | **M ⭐ KEY** | After T1 market fill, 2 limit sell orders appear in T212 open orders | ⬜ | See MANUAL_TEST_RUNBOOK.md |
| TC-204 | Simulate 10% drawdown → Shield triggers → orders cancelled | Manual | **M ⭐ KEY** | Adjust SOD value or inject mock; Telegram 🚨 alert received; T212 open orders cancelled | ⬜ | See MANUAL_TEST_RUNBOOK.md |
| TC-205 | `SIGTERM` → clean shutdown, no zombie tasks | Manual | M | `Ctrl+C` or `kill -TERM <pid>`; no "Task was destroyed but it is pending" in logs | ⬜ | See MANUAL_TEST_RUNBOOK.md |
| TC-206 | Restart → DB state preserved across restarts | Manual | M | Trades/rationales from session 1 visible in `/pnl` after restart | ⬜ | See MANUAL_TEST_RUNBOOK.md |
| TC-207 | Holiday: screener skips + Shield blocks orders on a known holiday | Manual | S | Run on Good Friday / next public holiday; logs show "skipping screener" + "All exchanges closed" | ⬜ | See MANUAL_TEST_RUNBOOK.md |
| TC-208 | Duplicate `[Approve]` is idempotent | Manual | M | Press Approve twice on same proposal; T212 demo shows 3 orders, not 6 | ⬜ | See MANUAL_TEST_RUNBOOK.md |
| TC-209 | Two candidates approved → both tracked in DB | Manual | S | Approve 2 separate `/research` proposals; `SELECT * FROM trades` shows 6 rows (3+3) | ⬜ | See MANUAL_TEST_RUNBOOK.md |

---

## Summary

| Category | Total | Auto ✅ | Integration ✅ | Slow Integration ✅ | Manual ⬜ | Notes |
|----------|-------|--------|---------------|------------------|----------|---------|
| Boot & Config | 5 | 4 | 1 | — | 1 (TC-001) | |
| T212 Client | 6 | 3 | 3 | — | 0 | |
| Shield | 14 | 14 | 0 | — | 0 | |
| Screener | 8 | 5 | 2 | — | 1 (TC-047) | |
| Brain | 6 | 1 | 0 | 5 | 0 | Requires LLM key; `pytest -m slow` |
| Telegram Gate | 10 | 3 | 0 | — | 7 | Runbook TC-081–088 |
| VaR Gate | 5 | 5 | 0 | — | 0 | |
| Execution Entry | 8 | 4 | 4 | — | 0 | TC-111–114, TC-116 |
| Execution Exit | 4 | 3 | 1 | — | 0 | TC-123 |
| E2E Flows | 10 | 0 | 0 | — | 10 | Runbook TC-200–209 |
| **Total** | **76** | **42** | **11** | **5** | **18** | |

---

## Pre-Live Deployment Gate

All **Mandatory (M)** tests must show ✅ before switching `T212_ENV=live`.  
The 3 ⭐ KEY tests (TC-202, TC-203, TC-204) are the minimum viable bar — a real trade must flow end-to-end on paper before any live exposure.

```bash
# Final gate command — must show 0 failures
pytest tests/ -v --tb=short -m "not integration"          # All unit tests
pytest tests/integration/ -v --tb=short -m integration    # All integration tests (needs .env)
```
