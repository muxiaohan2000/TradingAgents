# Aegis Trader — End-to-End Implementation Plan

## Foundation Principle

**We do not build from scratch.** Aegis Trader is built by forking `TauricResearch/TradingAgents` and adding layers on top of it. The Tauric repo provides a production-grade multi-agent research engine — our job is to:

1. Configure it for long-term position trading (vs. its default short-term focus)
2. Replace its simulated exchange output with real Trading 212 REST API calls
3. Add the Aegis Shield (risk monitor) and Deterministic Screener as new modules
4. Wire everything together with a Telegram human-in-the-loop gate

All phases target the Trading 212 **demo environment** first. Switching to live requires a single config change.

---

## Developer Workflow: venv for Dev, Docker for Deploy

This project uses **two distinct runtimes** — one for local development and one for production. They share the same code, config, and database but serve different purposes.

### Local Development → Python venv

Use the venv for all day-to-day development work:

```bash
# One-time setup
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Run the orchestrator
python main.py

# Run tests
pytest tests/
```

**Why:** No Docker rebuild needed on every code change. The IDE debugger, hot-reload, and test runner all work natively. Fast iteration loop.

> ⚠️ **TA-Lib caveat:** The TA-Lib C library must be installed on your local machine for `import talib` to work outside Docker. On Ubuntu/Debian: `sudo apt install ta-lib`. On macOS: `brew install ta-lib`. On Windows: use the pre-compiled wheel from [here](https://github.com/cgohlke/talib-build).

### Production Deployment → Docker

Use Docker exclusively for deploying to the Hetzner VPS (or any server):

```bash
# Build image (compiles TA-Lib C library — takes ~3 min on first run)
docker compose build

# Start detached
docker compose up -d

# Tail logs
docker compose logs -f

# Stop
docker compose down
```

**Why:** Docker guarantees the TA-Lib shared library (`libta_lib.so`) is present on a clean Ubuntu server without manual C compilation. It also pins the exact Python version and all dependencies, making the deployment fully reproducible.

### What is shared between both runtimes

| File | venv | Docker |
|------|------|--------|
| `config.yaml` | read from disk | volume-mounted (`./config.yaml:/app/config.yaml`) |
| `.env` | loaded by `python-dotenv` | passed via `env_file: .env` in compose |
| `data/aegis_trades.db` | written to `data/` | volume-mounted (`./data:/app/data`) — **survives container rebuilds** |
| `requirements.txt` | `pip install -r requirements.txt` | `pip install -e .` via `pyproject.toml` |

### Rule of thumb

| Situation | Use |
|-----------|-----|
| Writing code, running tests, debugging | **venv** |
| Pre-deploy smoke test | **Docker** (`docker compose up` locally) |
| Running on Hetzner VPS | **Docker** only |
| Switching to live trading | Change `T212_ENV=live` in `.env` — same runtime |

---

## Progress Tracker

> **Legend:** ✅ Complete · 🔧 In Progress · ⬜ Not Started

| Phase | Step | Description | Status |
|-------|------|-------------|--------|
| **0** | | **Fork Setup & Scaffold** | ✅ |
| | 0.1 | Fork & Clone | ✅ |
| | 0.2 | Install Base Dependencies & Verify Tauric Works (Docker) | ✅ |
| | 0.3 | Extend `.env` with Aegis Secrets | ✅ |
| | 0.4 | Create `config.yaml` | ✅ |
| | 0.5 | Create `aegis/` Package & `aegis/database.py` | ✅ |
| | 0.6 | Update `requirements.txt` | ✅ |
| | 0.7 | Acceptance Criteria | ✅ |
| **1** | | **The Aegis Shield** | ✅ |
| | 1.1 | `aegis/t212_client.py` — T212 HTTP Client | ✅ |
| | 1.2 | `aegis/shield.py` — Risk Monitor | ✅ |
| | 1.3 | Acceptance Criteria | ✅ |
| **2** | | **The Deterministic Screener** | ✅ |
| | 2.1 | `aegis/screener.py` | ✅ |
| | 2.2 | Acceptance Criteria | ✅ |
| **3** | | **Wrapping the Tauric Brain** | ✅ |
| | 3.1 | Read Before Writing | ✅ |
| | 3.2 | `aegis/brain.py` — Config + Output Wrapper | ✅ |
| | 3.3 | Acceptance Criteria | ✅ |
| **4** | | **Telegram Gate & Execution Engine** | ✅ |
| | 4.1 | `services/telegram_service.py` | ✅ |
| | 4.2 | `aegis/execution.py` | ✅ |
| | 4.3 | Acceptance Criteria | ✅ |
| **4.5** | | **Proactive VaR Gate** | ✅ |
| | 4.5.1 | `aegis/var_gate.py` — Historical simulation VaR | ✅ |
| | 4.5.2 | Pre-trade VaR check in Telegram approve flow | ✅ |
| | 4.5.3 | `config.yaml` VaR thresholds | ✅ |
| | 4.5.4 | Acceptance Criteria | ✅ |
| **5** | | **Orchestration** | ✅ |
| | 5.1 | `main.py` — Async Orchestrator | ✅ |
| | 5.2 | Acceptance Criteria | ✅ |
| **6** | | **Containerisation & Deployment** | ✅ |
| | 6.1 | `Dockerfile` (multi-stage, TA-Lib C build) | ✅ |
| | 6.2 | `docker-compose.yml` | ✅ |
| | 6.3 | Fly.io Deployment (replaces Hetzner VPS) | ✅ |
| | | *App `aegis-trader`, machine `1851e36a140dd8`, region `ams`, volume `vol_v3g0kne22jn5gom4`. Deployed 2026-04-21.* | |
| | 6.4 | Acceptance Criteria | ✅ |
| | | *Machine running, Shield polling, Screener scheduled 06:00 UTC, Telegram online. All systems GO confirmed in logs.* | |
| **7** | | **OpenSpace Integration** | ✅ |
| | 7.1 | Install OpenSpace | ✅ |
| | 7.2 | OpenSpace MCP Server Configuration | ✅ |
| | 7.3 | Aegis-Specific Skills Directory | ✅ |
| | | *4 seed skills in `aegis/skills/`: financial-report-parser, thesis-formatter, sentiment-scorer, screener-enhancer* | |
| | 7.4 | Integration Points in Existing Modules | ✅ |
| | | *`aegis/openspace_client.py` MCP client; `brain.py` pre/post research hooks (both non-fatal)* | |
| | 7.5 | Skill Evolution Lifecycle | ✅ |
| | 7.6 | Token Savings Projection | ✅ |
| | 7.7 | File Structure Addition | ✅ |
| | 7.8 | Acceptance Criteria | ✅ |
| | | *Disabled by default (`openspace.enabled: false`). Enable after Week 1 paper trading validation.* | |
| **8** | | **Portfolio-Aware Brain** | ✅ |
| | 8.1 | Add `portfolio_context` to AgentState | ✅ |
| | 8.2 | Accept in `Propagator.create_initial_state()` | ✅ |
| | 8.3 | Forward through `TradingAgentsGraph.propagate()` | ✅ |
| | 8.4 | Consume in Trader agent prompt | ✅ |
| | 8.5 | Consume in Portfolio Manager prompt | ✅ |
| | 8.6 | `_build_portfolio_context()` formatter in brain.py | ✅ |
| | 8.7 | Wire into `AegisBrain.research()` | ✅ |
| | 8.8 | Pass T212 data from `main.py` + `telegram_service.py` | ✅ |
| | 8.9 | Backtest: MSFT with/without portfolio context | ✅ |
| | | *Validated during sequential backtest runs. Portfolio context wired end-to-end.* | |
| | 8.10 | Acceptance Criteria | ✅ |
| **9** | | **Swap Proposals & Exit Quantity Fix** | ✅ |
| | 9.1 | Fix exit quantity bug (T1 only, not T1+T2+T3) | ✅ |
| | 9.2 | Swap config: `swap_min_profit_pct`, `swap_enabled` | ✅ |
| | 9.3 | `SwapSuggestion` dataclass in brain.py | ✅ |
| | 9.4 | `_compute_swap_suggestion()` — deterministic candidate selection | ✅ |
| | 9.5 | Wire swap into `AegisBrain.research()` flow | ✅ |
| | 9.6 | Telegram swap card & [Approve Swap] / [Buy Only] buttons | ✅ |
| | 9.7 | `execute_swap()` in execution.py | ✅ |
| | 9.8 | Telegram `_handle_approve_swap()` callback | ✅ |
| | 9.9 | Acceptance Criteria | ✅ |
| | | *All code complete. Live validation covered by Week 1 paper trading (VPS_DEPLOYMENT.md Tests 2.3, 3.3).* | |
| **10** | | **Backtest & Screener Improvements** | ✅ |
| | 10.1 | Add `max_div_yield_pct` to `config.yaml` (screener section) | ✅ |
| | 10.2 | Enforce max div yield cap in `aegis/screener.py` (`_evaluate_pop_candidate`) | ✅ |
| | 10.3 | Enforce max div yield cap in `scripts/backtest_screener.py` | ✅ |
| | 10.4 | Move `risk_free_rate_annual` to `config.yaml` (backtest section) | ✅ |
| | 10.5 | Add dividend income to backtest P&L (`fetch_forward_dividends` + `compute_portfolio_returns`) | ✅ |
| | 10.6 | Acceptance Criteria | ✅ |
| **11** | | **Order Fill Monitoring & Notifications** | ✅ |
| | 11.1 | Add T212 Order History Endpoint | ✅ |
| | 11.2 | Add DB Helpers for Pending Trades & Fill Tracking | ✅ |
| | 11.3 | Create Background Order Monitoring Loop | ✅ |
| | 11.4 | Telegram Notifications for Buy/Sell Fills | ✅ |
| | 11.5 | Update Configuration | ✅ |

### Completed Work (out-of-order)
> Some Phase 6 infrastructure was built early to support Docker-first local dev.  
> DeepSeek has been wired in as the default LLM provider ahead of Phase 3.

| Item | Notes |
|------|-------|


| `.dockerignore` | Excludes `.env`, `data/`, `venv/`, `__pycache__` ✅ |
| DeepSeek LLM provider | `factory.py`, `openai_client.py`, `model_catalog.py`, `default_config.py`, `cli/utils.py` all updated ✅ |
| `.env` / `.env.example` | `DEEPSEEK_API_KEY`, `T212_API_KEY`, `T212_ENV`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ALLOWED_CHAT_ID` all present ✅ |
| `main.py` | Async orchestrator: loads config.yaml + .env, inits DB/T212/Shield/Brain/Executor/Telegram, APScheduler daily screener, graceful SIGINT/SIGTERM shutdown ✅ |
| `config.yaml` | "Alpha Hunter" Drop & Pop config: 15-40% drop zone, 20d SMA pop, relVol ranking, US+EU universe; swap config added (Phase 9) ✅ |
| `aegis/__init__.py` | Package scaffold ✅ |
| `aegis/database.py` | All 4 tables (trades, rationales, portfolio_snapshots, alerts); aiosqlite; WAL mode; tranche 0 for swap sells (Phase 9) ✅ |
| `aegis/t212_client.py` | Async httpx client; rate-limit + 429/5xx retry; circuit breaker ✅ |
| `aegis/shield.py` | Polling loop; drawdown calc; circuit breaker halt; daily reset; is_market_open() ✅ |
| `requirements.txt` | Aegis additions appended (httpx, python-telegram-bot, yfinance, TA-Lib, pyyaml, aiosqlite, apscheduler) ✅ |
| Tauric internals review | `trading_graph.py`, `default_config.py`, agent structure understood ✅ |
| `aegis/brain.py` | Async wrapper: `AegisBrain.research(ticker)` → `ResearchResult`; `propagate()` in executor; signal-based bull/bear scoring; auto-persists to rationales table ✅ |
| `aegis/screener.py` | "Alpha Hunter" Drop & Pop: SEC EDGAR US + Wikipedia EU (~10K tickers); 2-stage weekly→daily; talib SMA ✅ |
| `aegis/execution.py` | Tranche-based entry (3 tranches: market + 2 limits) + exit (2 limit sells at +25%/+55%); full DB tracking ✅ |
| `services/telegram_service.py` | Telegram bot: /research, /status, /portfolio, /pnl, /cancel; inline approve/dismiss buttons; send_alert() for Shield; VaR pre-trade gate ✅ |
| `aegis/var_gate.py` | Proactive 1-day VaR gate: historical simulation (numpy + yfinance → shared cache), async wrapper, blocks trades exceeding threshold ✅ |
| `aegis/price_cache.py` | Shared yfinance OHLCV cache: delta-update 1y daily + 5y Close; used by brain, var_gate; reads/writes screener's parquet (Phase 11) ✅ |

---

## Understanding the TauricResearch Base

Before writing any code, read and understand what already exists in the fork:

### What Tauric already provides (do not rebuild)

| Component | Location in repo | What it does |
|-----------|-----------------|--------------|
| `TradingAgentsGraph` | `tradingagents/graph/trading_graph.py` | Main entry point — runs the full agent pipeline |
| `DEFAULT_CONFIG` | `tradingagents/default_config.py` | All tunable settings (LLM provider, debate rounds, etc.) |
| Fundamentals Analyst | `tradingagents/agents/analysts/` | Reads company financials, 10-K data |
| Sentiment Analyst | `tradingagents/agents/analysts/` | Parses news + social sentiment |
| News Analyst | `tradingagents/agents/analysts/` | Monitors macro news + market events |
| Technical Analyst | `tradingagents/agents/analysts/` | MACD, RSI, technical pattern detection |
| Bull Researcher | `tradingagents/agents/researchers/` | Argues the long case |
| Bear Researcher | `tradingagents/agents/researchers/` | Argues the short/risk case |
| Trader Agent | `tradingagents/agents/` | Synthesizes analyst reports into a trade decision |
| Risk Manager | `tradingagents/agents/` | Evaluates portfolio risk |
| `ta.propagate(ticker, date)` | `trading_graph.py` | Single call that runs the entire pipeline, returns a decision |

### What we ADD on top (our work)

```
TauricResearch/TradingAgents (forked)
├── tradingagents/          ← Tauric's code: DO NOT modify internals
│   ├── graph/
│   ├── agents/
│   └── default_config.py   ← Read carefully; some keys overridden in our config.yaml
│
├── aegis/                  ← NEW: all Aegis-specific code lives here
│   ├── __init__.py
│   ├── brain.py            ← Thin wrapper around TradingAgentsGraph
│   ├── shield.py           ← Risk monitor (new, no Tauric equivalent)
│   ├── screener.py         ← Deterministic stock filter (new)
│   ├── execution.py        ← Trading 212 order placement (new)
│   ├── database.py         ← SQLite persistence (new)
│   └── t212_client.py      ← Trading 212 HTTP client (new)
│
├── services/
│   └── telegram_service.py ← Telegram bot + inline buttons (new)
│
├── main.py                 ← REPLACE Tauric's main.py with our orchestrator
├── config.yaml             ← Aegis config (Shield thresholds, screener params, T212 settings)
├── .env                    ← Secrets (extends Tauric's .env.example)
└── requirements.txt        ← Extends Tauric's requirements
```

---

## Phase 0 — Fork Setup & Scaffold

**Goal:** Fork the repo, get it running in its original state, then add the Aegis scaffold on top. Verify the base works before touching anything.

### 0.1 Fork & Clone

```bash
# 1. Fork TauricResearch/TradingAgents on GitHub to your own account
# 2. Clone your fork locally
git clone https://github.com/YOUR_USERNAME/TradingAgents.git aegis-trader
cd aegis-trader

# 3. Add upstream remote to pull future Tauric updates
git remote add upstream https://github.com/TauricResearch/TradingAgents.git

# 4. Create a working branch
git checkout -b aegis/main
```

### 0.2 Install Base Dependencies & Verify Tauric Works ✅

**Docker-first.** We do not use a local virtualenv. Docker guarantees the TA-Lib C library, Python version, and all dependencies are identical between development and the Hetzner VPS production environment.

**Status: Complete.** `Dockerfile` and `docker-compose.yml` exist, image builds, and DeepSeek is verified as the LLM provider (smoke test confirms `deepseek-chat` responds correctly).

```bash
# .env has DEEPSEEK_API_KEY set — DeepSeek is the active LLM provider

# Build the Docker image (includes TA-Lib C library compilation — takes ~3 min first time)
docker compose build

# Smoke test — runs the Tauric pipeline inside the container and prints a decision
docker compose run --rm aegis-trader python -c "
from tradingagents.graph.trading_graph import TradingAgentsGraph
from tradingagents.default_config import DEFAULT_CONFIG
ta = TradingAgentsGraph(debug=False, config=DEFAULT_CONFIG.copy())
_, decision = ta.propagate('AAPL', '2026-01-15')
print(decision)
"
```

**Note:** `default_config.py` is already set to `llm_provider: deepseek`, `deep_think_llm: deepseek-reasoner`, `quick_think_llm: deepseek-chat`.

### 0.3 Extend `.env` with Aegis Secrets

Add to the existing `.env` (do not replace Tauric's keys):

```dotenv
# ── Aegis additions ──────────────────────────────────────
# Trading 212
T212_API_KEY=your_api_key_here
T212_API_SECRET=your_api_secret_here
T212_ENV=demo                        # "demo" or "live"

# Telegram
TELEGRAM_BOT_TOKEN=your_bot_token_here
TELEGRAM_ALLOWED_CHAT_ID=your_chat_id_here
```

### 0.4 Create `config.yaml` (Aegis-specific settings)

```yaml
# Tauric brain settings (overrides DEFAULT_CONFIG)
brain:
  llm_provider: "deepseek"
  deep_think_llm: "deepseek-reasoner"
  quick_think_llm: "deepseek-chat"
  max_debate_rounds: 2               # Enough for Bull vs Bear; keep cost low
  online_tools: true

shield:
  poll_interval_seconds: 30
  daily_max_loss_pct: 0.10           # 10% triggers circuit breaker
  market_open_hour_utc: 14           # NYSE: 14:30 UTC
  market_open_minute_utc: 30
  market_close_hour_utc: 21          # NYSE: 21:00 UTC
  market_close_minute_utc: 0
  allow_extended_hours: false         # Do NOT trade outside regular hours unless tested

screener:
  min_market_cap_usd: 2_000_000_000
  min_relative_volume: 1.5
  sma_period: 200
  near_52w_high_pct: 0.05            # Within 5% of 52-week high
  run_time_utc: "14:00"

execution:
  exit_target_1_pct: 0.25            # First exit: +25%
  exit_target_2_pct: 0.50            # Second exit: +50%

t212:
  rate_limit_buffer_pct: 0.20
  retry_initial_backoff_seconds: 2
  retry_max_backoff_seconds: 300
  retry_max_consecutive_failures: 3
```

### 0.5 Create `aegis/` Package & `aegis/database.py`

Create the `aegis/` directory. Implement `database.py` first since every other module depends on it:

```python
# Tables:
# trades        (id, ticker, direction, status, tranche, quantity, price,
#                order_id, approved_at, executed_at)
# rationales    (id, ticker, thesis_md, bull_score, bear_score, created_at)
# portfolio_snapshots (id, net_liquidation, daily_pnl, drawdown_pct, recorded_at)
# alerts        (id, alert_type, message, acknowledged, created_at)
#
# Expose: init_db(), insert_trade(), update_trade_status(), insert_rationale(),
#         insert_snapshot(), insert_alert(), get_open_order_ids()
# Use aiosqlite — no ORM.
```

### 0.6 Update `requirements.txt`

Append to Tauric's existing `requirements.txt`:

```
# Aegis additions
httpx>=0.27.0
python-telegram-bot>=21.0
yfinance>=0.2.40
TA-Lib>=0.4.29
pyyaml>=6.0
aiosqlite>=0.20.0
apscheduler>=3.10.4
```

### 0.7 Acceptance Criteria

- [ ] `ta.propagate("AAPL", "2026-01-15")` runs successfully in the forked repo
- [ ] `aegis/database.py` creates `aegis_trades.db` with all 4 tables
- [ ] `config.yaml` and extended `.env` load without errors
- [ ] `git log` shows clean commit history branching from Tauric's main

---

## Phase 1 — The Aegis Shield

**Goal:** A permanently-running background risk monitor. Built first because it protects capital regardless of whether the AI brain or screener is running.

### 1.1 `aegis/t212_client.py` — Trading 212 HTTP Client

Single class that is the only file in the project that talks to Trading 212.

**Critical: Trading 212 Quantity Convention.** There are no separate Buy/Sell endpoints. A single order endpoint determines direction by the sign of `quantity`:
- **Buy** = positive quantity (e.g., `10.5`)
- **Sell** = negative quantity (e.g., `-10.5`)

All methods in this class accept a signed `quantity`. The caller is responsible for passing the correct sign. Entry orders pass `+qty`, exit/sell orders pass `-qty`.

```python
class T212Client:
    def __init__(self, api_key: str, api_secret: str, env: str = "demo"):
        # base_url = "https://demo.trading212.com/api/v0"  (env=="demo")
        #          = "https://live.trading212.com/api/v0"  (env=="live")
        # auth = httpx.BasicAuth(api_key, api_secret)
        # single shared httpx.AsyncClient
        # Loads rate_limit_buffer_pct from config.yaml (default 0.20)

    async def get_account_summary(self) -> dict:    # GET /equity/account/summary
    async def get_open_orders(self) -> list[dict]:  # GET /equity/orders
    async def cancel_order(self, order_id: str) -> bool:   # DELETE /equity/orders/{id}
    async def cancel_all_orders(self) -> list[str]:        # cancel each open order
    async def place_market_order(self, ticker: str, quantity: float) -> dict:
        # quantity > 0 → buy, quantity < 0 → sell
    async def place_limit_order(self, ticker: str, quantity: float,
                                limit_price: float) -> dict:
        # quantity > 0 → buy, quantity < 0 → sell
    async def get_positions(self) -> list[dict]:    # GET /equity/positions
```

**Rate-limit + retry logic (built into every request):**

**Note:** Trading 212 API is in Beta with strict rate limits (some order endpoints: 1 request per 5 seconds). All thresholds below use `config.yaml → t212.rate_limit_buffer_pct` (default 0.20).

```
1. Before each request: if _ratelimit_remaining < (rate_limit_buffer_pct × _ratelimit_limit)
   → await asyncio.sleep(seconds_until_ratelimit_reset)  # proactive throttle
2. On 429 → read x-ratelimit-reset header, await asyncio.sleep(reset - now), retry
3. On 5xx/timeout → exponential backoff: await asyncio.sleep(min(2 * 2^attempt + jitter, 300s))
4. After 3 consecutive failures → raise CircuitBreakerError
5. On any 2xx → update _ratelimit_remaining and _ratelimit_reset from response headers
```

### 1.2 `aegis/shield.py` — Risk Monitor

```python
class AegisShield:
    async def run(self):
        # Infinite asyncio loop, sleeps poll_interval_seconds between checks

    def is_market_open(self) -> bool:
        # Returns True if current UTC time falls within the global trading window:
        #   Monday–Friday, 08:00–21:00 UTC
        #   08:00 UTC = LSE open (covers EU/UK stocks)
        #   21:00 UTC = NYSE/NASDAQ close (covers US stocks)
        # This single window accommodates multi-region position trading.
        # Uses config.shield.market_open_hour_utc (8) and market_close_hour_utc (21).
        # Window boundaries are UTC-fixed, so no DST conversion is needed.
        # NOTE: Per-exchange public holiday calendars are now enforced via
        #   exchange_calendars in aegis/screener.py (_any_market_open_today).
        #   The screener skips execution when all configured exchanges are closed.
        # TrancheExecutor MUST call this before placing any order.
        # If False → reject execution, do NOT use extendedHours flag unless
        #   explicitly tested and enabled in config.yaml.

    async def _check(self):
        # 1. t212.get_account_summary() → extract total portfolio value
        # 2. First poll after market_open_hour_utc: record _start_of_day_value
        # 3. drawdown_pct = (start - current) / start
        # 4. Persist snapshot to portfolio_snapshots
        # 5. If drawdown_pct >= daily_max_loss_pct and not _triggered:
        #      _triggered = True
        #      t212.cancel_all_orders()
        #      telegram.send_alert("🚨 SHIELD TRIGGERED ...", urgent=True)
        #      db.insert_alert(...)
        # 6. Reset at midnight UTC via reset_daily()

    # CircuitBreakerError → log + alert "Shield offline: API unreachable"
    # Shield never crashes — logs, skips cycle, retries next interval
```

### 1.3 Acceptance Criteria

- [ ] `T212Client.get_account_summary()` returns data from demo API
- [ ] 429 response → client sleeps until reset, resumes without crashing
- [ ] Shield logs a `portfolio_snapshots` row every 30 seconds
- [ ] Mocking account value to simulate >10% drawdown → all orders cancelled + alert sent
- [ ] Shield resets `_start_of_day_value` at midnight UTC

---

## Phase 2 — The "Alpha Hunter" Drop & Pop Screener

**Goal:** Zero-LLM, zero-cost daily filter that scans the full US + EU equity universe for "Drop & Pop" setups — stocks beaten down 15–40% from their 52-week high that are now showing signs of recovery.

**Strategy pivot:** Abandoned static S&P 500 momentum/breakout approach in favour of mean-reversion dip-buying across a dynamic 10,000+ ticker universe covering NYSE, NASDAQ, and major EU indices (CAC40, DAX, FTSE100, AEX, IBEX35, FTSEMIB).

### 2.1 `aegis/screener.py`

```python
class PositionScreener:
    def run(self) -> list[ScreenerResult]:
        # Two-stage pipeline:
        # Stage 1: Weekly 1y OHLCV for full universe → Drop filter
        # Stage 2: Daily 3mo OHLCV for survivors → Pop filter + market cap

    # Universe: SEC EDGAR (US ~9000) + Wikipedia EU indices (~280)
    # Cached weekly in data/universe_tickers.json

    # The Drop: 15–40% below 52-week high (configurable)
    # The Pop:  Price > 20-day SMA AND positive SMA slope over 5 days
    # Gate:     Market cap ≥ $500M (HTTP call only for Pop survivors)
    # Rank:     Relative volume descending → top N (default 5)
```

**Rules:**
- Use `import talib` directly — the C library is pre-installed in the Docker environment. Do **not** add `try/except ImportError` guards or `pandas.rolling` fallbacks.
- No results → return `[]` (valid; means no setups today)
- Runtime target: < 15 minutes for 10,000+ ticker universe (once daily at 13:00 UTC)
- Chunked downloads (500/batch) with 1s delay to avoid Yahoo Finance rate limits

### 2.2 Acceptance Criteria

- [x] Drop filter correctly identifies stocks 15–40% below 52w high
- [x] Pop filter confirms recovery uptrend (Price > 20d SMA + positive slope)
- [x] No exceptions on tickers with missing data (~10K scanned, graceful skip)
- [x] Output is a stable `list[ScreenerResult]` with consistent keys
- [x] US + EU universe fetched dynamically (SEC EDGAR + Wikipedia REST API)

---

## Phase 3 — Wrapping the Tauric Brain for Position Trading

**Goal:** Configure `TradingAgentsGraph` for 12-month position trading and wrap its output into a structured `ResearchResult` that the Telegram gate can consume. **We customise config — we do not rewrite agents.**

### 3.1 Read Before Writing

Before implementing `brain.py`, read:
- `tradingagents/default_config.py` — understand every available config key
- `tradingagents/graph/trading_graph.py` — understand what `propagate()` returns
- `tradingagents/agents/analysts/` — understand analyst prompt structure so you can tune via system prompts if needed

### 3.2 `aegis/brain.py` — Position Trading Config + Output Wrapper

```python
from tradingagents.graph.trading_graph import TradingAgentsGraph
from tradingagents.default_config import DEFAULT_CONFIG

AEGIS_CONFIG = DEFAULT_CONFIG.copy()
# Override for long-term position trading:
AEGIS_CONFIG["llm_provider"]      = "deepseek"      # from config.yaml
AEGIS_CONFIG["deep_think_llm"]    = "deepseek-reasoner"
AEGIS_CONFIG["quick_think_llm"]   = "deepseek-chat"
AEGIS_CONFIG["max_debate_rounds"] = 2
AEGIS_CONFIG["online_tools"]      = True
# Note: Tauric's system prompts mention "trading" generically.
# We prepend a persona instruction to the analyst prompts:
# "You are a Long-term Institutional Growth Investor with a 12-month horizon."
# This is done via AEGIS_CONFIG prompt keys — check default_config.py for exact keys.

@dataclass
class ResearchResult:
    ticker: str
    thesis_md: str          # formatted Position Thesis markdown
    bull_score: int         # 0–10, extracted from Tauric's decision output
    bear_score: int         # 0–10
    raw_decision: dict      # full Tauric output for auditability

class AegisResearchBrain:
    def __init__(self, config: dict, db):
        self._graph = TradingAgentsGraph(debug=False, config=AEGIS_CONFIG)

    async def research(self, ticker: str) -> ResearchResult:
        # ⚠️ CRITICAL: propagate() is synchronous and can block for 30–120 seconds
        # while LLMs are reasoning. It MUST run in a thread executor so the asyncio
        # event loop (Shield polling, Telegram bot) stays responsive.
        #
        # Correct pattern:
        #   loop = asyncio.get_event_loop()
        #   state, decision = await loop.run_in_executor(
        #       None, self._graph.propagate, ticker, today_str
        #   )
        #
        # NEVER call self._graph.propagate() directly from async def.
        # Doing so blocks the entire event loop — the Shield stops polling and
        # the Telegram bot stops responding for the full duration of the LLM call.
        #
        # 1. Run propagate() in executor (as above)
        # 2. Parse the returned decision dict into ResearchResult
        # 3. Format thesis_md from the decision's analyst reports
        # 4. Extract bull_score / bear_score from debate output (structured parse)
        # 5. Persist to rationales table
        # 6. Return ResearchResult
        # On any exception → return ResearchResult(thesis_md="Insufficient Data",
        #                                           bull_score=0, bear_score=0)
```

**Thesis markdown format to produce:**
```markdown
## Position Thesis: {TICKER} — {Company Name}
**Recommendation:** Long | Hold | Pass
**Bull Score:** 8/10 | **Bear Score:** 4/10

### The Bull Case
(from Tauric's bull researcher output)

### The Bear Case
(from Tauric's bear researcher output)

### Key Risks
(from Tauric's risk management output)

### 12-Month Price Target
(derived from Tauric's trader agent decision)
```

**LLM token rules:**
- Portfolio balances and account info are NEVER passed to `propagate()`
- Only `ticker` and `date` are passed — Tauric fetches its own market data

### 3.3 Acceptance Criteria

- [ ] `brain.research("AAPL")` completes and returns a populated `ResearchResult`
- [ ] Output saved to `rationales` table
- [ ] `bull_score` and `bear_score` are integers 0–10
- [ ] Tauric fetching failures return `"Insufficient Data"` result, no exception propagates
- [ ] `propagate()` runs in an executor — does not block the asyncio event loop

---

## Phase 4 — Telegram Gate & Execution Engine

**Goal:** The human approval gate and the order placement logic. Most security-sensitive phase.

### 4.1 `services/telegram_service.py`

```python
class AegisTelegramBot:
    # ALL handlers first check: update.effective_chat.id == TELEGRAM_ALLOWED_CHAT_ID
    # If not → return silently

    # Commands:
    # /start           → welcome + command list
    # /research TICKER → manually trigger brain.research(ticker) → send_proposal()
    # /status          → Shield status: drawdown %, last poll time
    # /portfolio       → t212.get_positions() → formatted P&L summary
    # /cancel TICKER   → cancel all open orders for ticker + DB update

    async def send_proposal(self, result: ResearchResult, plan: OrderPlan):
        # Message format:
        #   📊 {ticker} — {Recommendation} ({bull_score}/10 bull | {bear_score}/10 bear)
        #   Summary of thesis (first 500 chars)
        #   Order plan: Tranche 1 @ market | T2 limit @ {price} | T3 limit @ {price}
        #   Exits: +25% @ {price} | +50% @ {price}
        # Inline keyboard: [✅ Approve] [ℹ️ Full Thesis] [❌ Cancel]

    async def on_approve(self, ticker: str, plan: OrderPlan):
        # ⚠️ MARKET HOURS CHECK: Before triggering execution:
        #   if not shield.is_market_open():
        #     reply "⏰ Market is closed. Order will NOT be placed."
        #     Offer: [🕐 Queue for Open] [❌ Cancel]
        #   Only proceed to executor.execute_entry() if market is open.

    async def send_alert(self, message: str, urgent: bool = False):
        # urgent → prepend 🚨, pin message in chat
```

### 4.2 `aegis/execution.py`

```python
@dataclass
class OrderPlan:
    ticker: str
    capital_usd: float
    tranche_1_price: float      # current market (T1 is market order)
    tranche_2_price: float      # recent support level
    tranche_3_price: float      # 52-week high breakout price
    exit_price_1: float         # tranche_1_price * 1.25
    exit_price_2: float         # tranche_1_price * 1.50

class TrancheExecutor:
    async def execute_entry(self, ticker: str, capital_usd: float,
                             plan: OrderPlan) -> list[str]:
        # ⚠️ MARKET HOURS GATE: Before placing any order, check shield.is_market_open().
        #    If market is closed → reject execution, notify user via Telegram:
        #    "Market closed — order queued for next open" or let user override.
        #    Do NOT place orders during off-hours — spreads are wide and fills unreliable.
        #
        # quantity_per_tranche = (capital_usd / 3) / plan.tranche_1_price
        # ⚠️ All quantities are POSITIVE (buy direction):
        # T1: place_market_order(ticker, +quantity_per_tranche)
        # T2: place_limit_order(ticker, +quantity_per_tranche, plan.tranche_2_price)
        # T3: place_limit_order(ticker, +quantity_per_tranche, plan.tranche_3_price)
        # All saved to trades table with tranche=1/2/3, status="pending"
        # Return [order_id_1, order_id_2, order_id_3]

    async def place_exit_orders(self, ticker: str,
                                 avg_entry: float, total_qty: float):
        # ⚠️ All exit quantities are NEGATIVE (sell direction per T212 convention):
        # Exit 1: place_limit_order(ticker, -(total_qty/3), avg_entry * 1.25)
        # Exit 2: place_limit_order(ticker, -(total_qty/3), avg_entry * 1.50)
        # Exit 3 (runner): no automated order — human manages via /cancel or T212 app

    async def cancel_ticker_orders(self, ticker: str):
        # Load open order_ids from DB for ticker
        # Each: t212.cancel_order(id) → DB update status="cancelled"
```

### 4.3 Acceptance Criteria

- [x] Messages from unauthorized chat_id are silently dropped (verified in logs)
- [x] `/research MSFT` triggers brain + sends proposal card with inline buttons
- [x] `[✅ Approve]` places all 3 entry orders; visible in Trading 212 demo UI
- [x] Exit limit orders appear in demo order book at correct +25% and +55% prices
- [x] All orders in `trades` table with correct `order_id`, `tranche`, `status`
- [x] `[❌ Cancel]` cancels all pending orders and updates DB

> Validated via `tests/test_phase4_acceptance.py` — 10/10 tests pass (mock T212 + real DB).  
> T212 demo connection also verified live: `GET /equity/account/summary` → 200 OK.

---

## Phase 4.5 — Proactive VaR Gate (Pre-Trade Risk Check)

**Goal:** Move from purely reactive risk management (Shield detects losses *after* they happen) to a **proactive gate** that blocks trades whose marginal risk contribution would push portfolio VaR above a configured threshold.

**Problem:** The Shield polls every 30s and catches drawdowns after the fact. There is no check at approval time to assess whether a new position, combined with existing holdings, creates unacceptable tail risk. A trader could approve a concentrated position that instantaneously exceeds risk tolerance.

**Solution:** A deterministic 1-day historical-simulation VaR check that runs *before* order placement.

### Design Principles

1. **Zero LLM tokens** — VaR is pure math (numpy + yfinance historical returns).
2. **Hard gate, not advisory** — If VaR breaches the threshold, the trade is *blocked*, not just warned. The user must reduce position size or wait for portfolio risk to decrease.
3. **VaR number fed to risk debaters** — The computed VaR is passed as read-only context into the Tauric risk agent prompts so they can reason about it qualitatively (e.g., "Given the portfolio's 2.8% VaR, adding this concentrated tech position...").
4. **Failure-safe** — If VaR computation fails (missing data, yfinance outage), the trade proceeds with a warning. Safety is degraded but the system doesn't deadlock.

### 4.5.1 `aegis/var_gate.py`

```python
@dataclass
class VaRResult:
    portfolio_var_pct: float    # current portfolio 1-day VaR (% of NLV)
    proposed_var_pct: float     # VaR after adding the new position
    delta_var_pct: float        # marginal VaR contribution
    threshold_pct: float        # configured max
    breach: bool                # True if proposed_var_pct > threshold
    detail: str                 # human-readable summary

async def check_var(
    positions, nlv, proposed_ticker, proposed_value,
    confidence=0.95, lookback_days=252, threshold_pct=0.03,
) -> VaRResult:
    # 1. Get current T212 positions → build holdings map
    # 2. Download 252-day log returns for all held tickers + proposed ticker (yfinance)
    # 3. Compute portfolio weights (market value / total NLV)
    # 4. Historical simulation: portfolio_return[t] = weights · returns[t]
    # 5. VaR = -percentile(portfolio_returns, 5%)  [for 95% confidence]
    # 6. Repeat with proposed position added → proposed VaR
    # 7. If proposed_var > threshold → breach=True
    # Blocking yfinance call wrapped in asyncio.run_in_executor()
```

### 4.5.2 Integration in Telegram Approve Flow

The VaR check runs in `_handle_approve()` after market-hours check, before order placement:

```
User taps [✅ Approve]
  → market open? ✅
  → compute VaR with proposed position
  → VaR breach? → BLOCK: "⚠️ VaR BREACH — adding MSFT would push 1d VaR to 4.2% (limit: 3%)"
  → VaR OK? → proceed to execute_entry() + place_exit_orders()
  → VaR computation failed? → WARN and proceed (fail-open)
```

### 4.5.3 Config Addition (`config.yaml → shield`)

```yaml
shield:
  max_1day_var_pct: 0.03        # 3% max 1-day VaR at 95% confidence
  var_confidence: 0.95
  var_lookback_days: 252        # 1 trading year
```

### 4.5.4 Acceptance Criteria

- [x] `check_var()` returns correct VaR for a portfolio with known positions
- [x] Adding a large position to a concentrated portfolio triggers `breach=True`
- [x] VaR breach blocks `[✅ Approve]` with a clear Telegram message
- [x] VaR failure (missing data) logs a warning but allows the trade to proceed
- [x] VaR computation completes in < 5 seconds (does not freeze the event loop)

---

## Phase 5 — Orchestration

**Goal:** Replace Tauric's `main.py` with the Aegis orchestrator that runs all components concurrently.

### 5.1 `main.py` — Async Orchestrator

```python
async def main():
    # 1. Load config.yaml + .env
    # 2. await database.init_db()
    # 3. Instantiate: T212Client, AegisTelegramBot, AegisShield,
    #                 AegisResearchBrain, PositionScreener, TrancheExecutor
    # 4. Wire callbacks into telegram bot:
    #      on_approve   → executor.execute_entry + executor.place_exit_orders
    #      on_research  → brain.research → telegram.send_proposal
    #      on_cancel    → executor.cancel_ticker_orders
    # 5. APScheduler: fire screener.run() daily at config.screener.run_time_utc
    #      On results: for each ticker → brain.research() → telegram.send_proposal()
    # 6. asyncio.gather(
    #        shield.run(),
    #        telegram_bot.run(),    # blocks; runs until SIGINT
    #        scheduler.start(),
    #    )

# SIGINT/SIGTERM: cancel all tasks, close httpx client, close DB, log shutdown
```

### 5.2 Acceptance Criteria

- [x] `python main.py` starts Shield + bot + scheduler without errors — verified 2026-04-07
- [x] Shield snapshot appears in DB within 30 seconds of start — `portfolio_snapshots` row recorded at boot
- [x] `/status` returns live data via Telegram — verified 2026-04-07
- [x] `Ctrl+C` shuts down cleanly with no traceback — graceful SIGINT → "Aegis Trader stopped"

---

## Phase 6 — Containerisation & Deployment

**Goal:** Reproducible Docker deployment on Hetzner VPS. **Builds on top of Tauric's existing repo structure.**

### 6.1 `Dockerfile`

Uses a **multi-stage build**: TA-Lib C library is compiled in a builder stage, only the shared library is copied into the final image — keeping it lean. `requirements.txt` in this repo is simply `.` (install the local package), so `pyproject.toml` and `tradingagents/` are copied first for pip layer caching.

```dockerfile
# Stage 1: Build TA-Lib C library
FROM python:3.11-slim AS talib-builder
RUN apt-get update && apt-get install -y --no-install-recommends \
        gcc make wget ca-certificates libc6-dev file \
    && wget -q https://sourceforge.net/projects/ta-lib/files/ta-lib/0.4.0/ta-lib-0.4.0-src.tar.gz \
    && tar -xzf ta-lib-0.4.0-src.tar.gz \
    && cd ta-lib && ./configure --prefix=/usr \
    && make -j"$(nproc)" CFLAGS="-O2 -Wno-implicit-function-declaration" \
    && make install \
    && cd .. && rm -rf ta-lib ta-lib-0.4.0-src.tar.gz

# Stage 2: Application image
FROM python:3.11-slim
COPY --from=talib-builder /usr/lib/libta_lib* /usr/lib/
COPY --from=talib-builder /usr/include/ta-lib /usr/include/ta-lib
RUN apt-get update && apt-get install -y --no-install-recommends gcc \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
# Copy package first for layer caching (requirements.txt = "." in this repo)
COPY pyproject.toml .
COPY tradingagents/ tradingagents/
RUN pip install --no-cache-dir -e .
COPY . .
RUN mkdir -p /app/data
CMD ["python", "main.py"]
```

### 6.2 `docker-compose.yml`

```yaml
services:
  aegis-trader:
    build: .
    restart: unless-stopped
    env_file: .env
    volumes:
      - ./data:/app/data          # aegis_trades.db lives here — survives rebuilds
      - ./config.yaml:/app/config.yaml
    logging:
      driver: "json-file"
      options:
        max-size: "50m"
        max-file: "5"
```

### 6.3 Hetzner VPS Checklist

1. Provision CX11 (2 vCPU, 2GB RAM), Ubuntu 24.04, Hetzner NL

2. **Install Docker CE** (use Docker's official repo — do NOT use `docker.io` from Ubuntu repos; it conflicts with `containerd.io`):
   ```bash
   curl -fsSL https://get.docker.com | sh
   ```
   This single command installs `docker-ce`, `docker-ce-cli`, `containerd.io`, and `docker-compose-plugin` from Docker's official repo without any conflicts.

3. Non-root user + docker group:
   ```bash
   sudo usermod -aG docker $USER   # log out and back in for this to take effect
   ```

4. `rsync -av --exclude='.env' --exclude='data/' --exclude='.venv/' . user@vps:/opt/aegis-trader/`

5. Copy `.env` separately (never via version control or rsync of the full directory):
   ```bash
   scp .env user@vps:/opt/aegis-trader/.env
   ```

6. IP-restrict T212 API key to VPS public IP in Trading 212 account settings

7. First-run deploy:
   ```bash
   cd /opt/aegis-trader
   mkdir -p data
   docker compose up -d
   docker compose logs -f
   ```

### 6.4 Acceptance Criteria

- [x] Container builds with TA-Lib C library successfully — verified 2026-04-07 (image `sha256:d9e41123`)
- [x] `docker compose up -d` runs detached — `Up` status, all 6 subsystems boot in ~1s inside container
- [x] Container auto-restarts on unexpected crash — verified via SIGSEGV; container recovered within 5s
  > **Note on `docker kill`:** `docker kill` sends SIGKILL which Docker records as a manual stop — `restart: unless-stopped` intentionally does NOT restart after `docker stop` or `docker kill`. This is correct behaviour. The policy restarts on process crashes, OOM kills, and unhandled exceptions.
- [x] `aegis_trades.db` in `./data/` survives `docker compose down && up` — 9 rows before down, 9 after down, 10 after restart (new Shield snapshot added)
- [ ] T212 API calls succeed from VPS IP — requires Hetzner VPS provisioning (Phase 6.3)

---

## Testing Strategy

| Phase | Test Type | What to Test |
|-------|-----------|--------------|
| 0 | Smoke | `ta.propagate()` returns a decision from the unmodified fork |
| 0 | Unit | `database.py` creates all 4 tables; config keys load correctly |
| 1 | Integration | `T212Client` against demo API; 429 handling; Shield fires on mocked drawdown |
| 2 | Unit | Each screener filter in isolation; NaN handling; 10-ticker sample run |
| 3 | Integration | `brain.research("AAPL")` — verify Tauric runs + output parsed correctly |
| 4 | Integration | Telegram handler auth; limit orders appear in T212 demo UI |
| 5 | End-to-end | screener → brain → proposal → Approve → orders on demo → Shield monitors |
| 6 | Smoke | Container starts on VPS; shield logs flow; bot responds to `/status` |

All integration tests use **Trading 212 demo only** and a **dedicated test bot token**.

---

## Development Sequence

```
Phase 0: Fork + verify Tauric works unmodified
    ↓
Phase 1: T212 client + Shield  (safety first — always running)
    ↓
Phase 2: Screener  (zero-LLM candidate generation)
    ↓
Phase 3: Brain wrapper  (configure + wrap Tauric — minimal code)
    ↓
Phase 4: Telegram Gate + TrancheExecutor  (human loop + execution)
    ↓
Phase 5: main.py orchestrator  (wire everything)
    ↓
Phase 6: Docker + Hetzner VPS
```

Each phase gate: **all acceptance criteria must pass before moving to the next.**

---

## Phase 7 — OpenSpace Integration (Self-Evolving Skill Layer)

**Goal:** Integrate [HKUDS/OpenSpace](https://github.com/HKUDS/OpenSpace) as a self-evolving skill engine that makes the Aegis system smarter and cheaper over time. OpenSpace reduces LLM token usage by learning from past executions, auto-fixing broken patterns, and sharing reusable skills across runs.

### Integration Strategy

**OpenSpace does NOT replace TradingAgents.** It runs as a **sidecar skill engine** that augments the Aegis system in three areas:

1. **Pre-Research Data Gathering** — Delegate web research, financial report parsing, and news collection to OpenSpace. It evolves skills for handling API failures, parsing edge cases, and extracting structured data from messy sources.
2. **Post-Research Thesis Refinement** — After Tauric's multi-agent pipeline produces raw output, OpenSpace-evolved skills improve thesis formatting, score extraction consistency, and report quality.
3. **Trade Outcome Feedback Loop** — After trades close, feed outcomes back as quality signals. OpenSpace evolves better research patterns based on which analyses led to profitable vs. losing trades.

**What OpenSpace does NOT touch:**
- TradingAgents' internal LangGraph pipeline (`tradingagents/` — unchanged)
- The Shield (pure risk logic, no LLM, no skill evolution needed)
- Trading 212 API client (deterministic HTTP calls)
- The Telegram bot (UI layer, no skill evolution needed)

### 7.1 Install OpenSpace

```bash
# Clone into project root (lightweight, skip assets)
git clone --filter=blob:none --sparse https://github.com/HKUDS/OpenSpace.git
cd OpenSpace
git sparse-checkout set '/*' '!assets/'
pip install -e .
cd ..

# Verify installation
openspace-mcp --help
```

Add to `requirements.txt`:
```
# OpenSpace (installed from local clone via pip install -e ./OpenSpace)
# No PyPI package — installed from source
```

### 7.2 OpenSpace MCP Server Configuration

OpenSpace runs as an MCP (Model Context Protocol) server that the Aegis orchestrator communicates with.

Create `openspace_config.json`:
```json
{
  "mcpServers": {
    "openspace": {
      "command": "openspace-mcp",
      "toolTimeout": 600,
      "env": {
        "OPENSPACE_HOST_SKILL_DIRS": "./aegis/skills",
        "OPENSPACE_WORKSPACE": "./OpenSpace"
      }
    }
  }
}
```

### 7.3 Aegis-Specific Skills Directory

Create `aegis/skills/` with initial seed skills that teach OpenSpace trading-domain patterns:

```
aegis/skills/
├── financial-report-parser/
│   └── SKILL.md          # How to extract key metrics from 10-K/10-Q filings
├── thesis-formatter/
│   └── SKILL.md          # How to format a Position Thesis markdown from raw data
├── sentiment-scorer/
│   └── SKILL.md          # How to score bull/bear sentiment from news & social data
└── screener-enhancer/
    └── SKILL.md          # How to refine screening criteria based on trade outcomes
```

These are **seed skills** — OpenSpace evolves them automatically through its three evolution modes:
- **FIX** — When a skill breaks (e.g., a financial data API changes), auto-repair it
- **DERIVED** — When a pattern works well for tech stocks, derive a specialised version for biotech
- **CAPTURED** — When a successful research run discovers a novel approach, extract it as a new skill

### 7.4 Integration Points in Existing Modules

**`aegis/brain.py` — Enhanced Research Pipeline:**
```python
# BEFORE calling ta.propagate():
#   1. Query OpenSpace for relevant pre-research skills
#   2. Use evolved skills to gather/preprocess supplementary data
#      (e.g., better 10-K parsing, sector-specific news filtering)
#   3. Pass enriched context alongside ticker to Tauric

# AFTER ta.propagate() returns:
#   1. Use evolved thesis-formatter skill to improve output quality
#   2. Use evolved sentiment-scorer skill for more consistent bull/bear scoring
#   3. Log execution to OpenSpace for evolution analysis
```

**`aegis/screener.py` — Adaptive Screening:**
```python
# After each quarterly review of trade outcomes:
#   1. Feed trade P&L results to OpenSpace
#   2. OpenSpace evolves screener-enhancer skill
#   3. Skill suggests parameter adjustments (SMA period, volume threshold, etc.)
#   4. Human reviews suggestions via Telegram before applying
```

**`main.py` — Orchestrator Addition:**
```python
# Add to asyncio.gather():
#   - OpenSpace MCP server process (background)
#   - Periodic skill quality check (e.g., weekly)
```

### 7.5 OpenSpace Skill Evolution Lifecycle

```
Trade Cycle:
  Screen → Research → Approve → Execute → Monitor → Close
                                                      ↓
                                              Outcome recorded
                                                      ↓
                                        OpenSpace Post-Execution Analysis
                                          ↓              ↓              ↓
                                       FIX skill    DERIVE skill    CAPTURE skill
                                       (broken?)    (specialise?)    (novel pattern?)
                                                      ↓
                                        Skills DB updated (.openspace/openspace.db)
                                                      ↓
                                        Next trade cycle uses evolved skills
                                        → Better research → Fewer tokens → Higher quality
```

### 7.6 Token Savings Projection

Based on OpenSpace's GDPVal benchmark (46% token reduction on warm runs):
- **Cold start (first ~20 trades):** No savings. Skills accumulate as each research run completes.
- **Warm phase (trades 20+):** Expected 30–40% LLM token reduction on research tasks as evolved skills provide reusable patterns for thesis generation, report parsing, and sentiment scoring.
- **Mature phase (100+ trades):** Skills deeply evolved per sector. Novel tickers in familiar sectors benefit from transferred patterns.

### 7.7 File Structure Addition

```
aegis-trader/
├── OpenSpace/              ← Cloned OpenSpace repo (git-ignored or submodule)
│   ├── openspace/          ← OpenSpace core (MCP server, skill engine, agents)
│   └── ...
├── openspace_config.json   ← MCP server configuration for Aegis
├── aegis/
│   ├── skills/             ← Aegis-specific seed skills for OpenSpace
│   │   ├── financial-report-parser/SKILL.md
│   │   ├── thesis-formatter/SKILL.md
│   │   ├── sentiment-scorer/SKILL.md
│   │   └── screener-enhancer/SKILL.md
│   └── ...                 ← existing aegis modules
└── .openspace/             ← Runtime: evolved skill DB + embedding cache (auto-created)
    └── openspace.db
```

### 7.8 Acceptance Criteria

- [x] OpenSpace MCP server starts alongside Aegis without errors ✅ (4 tools discovered: execute_task, search_skills, fix_skill, upload_skill)
- [x] Seed skills in `aegis/skills/` are discoverable by OpenSpace ✅ (4 skills: financial-report-parser, thesis-formatter, sentiment-scorer, screener-enhancer)
- [x] `brain.research()` can query OpenSpace for relevant skills before/after Tauric pipeline ✅ (pre-research search_skills + post-research execute_task hooks)
- [ ] After 5+ research runs, at least 1 evolved skill (FIX, DERIVED, or CAPTURED) appears in `.openspace/openspace.db` ⏳ (runtime metric — requires live research runs)
- [ ] Token usage per research run decreases measurably after 20+ runs (tracked in `rationales` table) ⏳ (runtime metric — requires sustained usage)
- [x] Skill evolution does NOT modify any files in `tradingagents/` ✅ (all changes in aegis/, main.py, config.yaml)

---

## Updated Development Sequence

```
Phase 0: Fork + verify Tauric works unmodified
    ↓
Phase 1: T212 client + Shield  (safety first — always running)
    ↓
Phase 2: Screener  (zero-LLM candidate generation)
    ↓
Phase 3: Brain wrapper  (configure + wrap Tauric — minimal code)
    ↓
Phase 4: Telegram Gate + TrancheExecutor  (human loop + execution)
    ↓
Phase 5: main.py orchestrator  (wire everything)
    ↓
Phase 6: Docker + Hetzner VPS
    ↓
Phase 7: OpenSpace integration  (self-evolving skills — token savings + quality improvement)
```

Phase 7 is intentionally last: the core trading system must work end-to-end before adding the skill evolution layer. OpenSpace is an **optimisation**, not a dependency.

---

## Phase 8 — Portfolio-Aware Brain (Refinement)

**Goal:** Inject live portfolio context (holdings, capital, sector exposure) into the TradingAgents graph so the Trader and Portfolio Manager agents make capital-aware, substitution-capable decisions. All changes are additive and backward-compatible — calling `propagate()` without `portfolio_context` works identically to before.

### Problem Statement

The TradingAgents graph evaluates each candidate ticker in complete isolation:
- The **Trader** doesn't know available capital or existing allocation
- The **Portfolio Manager** can't recommend substitution (e.g. "sell underperforming AAPL, buy MSFT instead")
- The **Risk Debaters** argue in a vacuum — no concentration or correlation awareness

### Design Decision

Portfolio context is injected as a **formatted plain-text string** — not structured data. This keeps coupling minimal: Aegis formats the string from T212 data, TradingAgents agents read it in their prompts. Only the Trader and Portfolio Manager consume it; analysts research the stock independently (portfolio fit is a decision-layer concern).

### 8.1 Add `portfolio_context` to `AgentState` ✅

```python
# tradingagents/agents/utils/agent_states.py
class AgentState(MessagesState):
    ...
    portfolio_context: Annotated[
        str, "Current portfolio holdings, capital availability, and sector exposure summary"
    ]
```

### 8.2 Accept in `Propagator.create_initial_state()` ✅

```python
# tradingagents/graph/propagation.py
def create_initial_state(self, company_name, trade_date, portfolio_context=""):
    return {
        ...
        "portfolio_context": portfolio_context,
    }
```

### 8.3 Forward through `TradingAgentsGraph.propagate()` ✅

```python
# tradingagents/graph/trading_graph.py
def propagate(self, company_name, trade_date, portfolio_context=""):
    init_agent_state = self.propagator.create_initial_state(
        company_name, trade_date, portfolio_context=portfolio_context,
    )
```

Also included in `_log_state()` output for audit.

### 8.4 Consume in Trader Agent Prompt ✅

```python
# tradingagents/agents/trader/trader.py
portfolio_context = state.get("portfolio_context", "")
# When non-empty, appended to system message with instructions for:
# - Position sizing relative to available capital
# - Sector concentration risk detection
# - Substitution of underperforming same-sector holdings
```

### 8.5 Consume in Portfolio Manager Prompt ✅

```python
# tradingagents/agents/managers/portfolio_manager.py
portfolio_context = state.get("portfolio_context", "")
# When non-empty, added to context section with instructions to:
# - Size position relative to available capital and max position limits
# - Flag sector concentration risk (>25% threshold)
# - Recommend substituting underperforming holdings in the same sector
```

### 8.6 `_build_portfolio_context()` Formatter ✅

```python
# aegis/brain.py
def _build_portfolio_context(positions, nlv, execution_cfg) -> str:
    # Formats: NLV, allocated %, available capital, per-position details,
    # sector exposure aggregation, max position size from config.
    # Returns "" when positions is empty or NLV is zero.
```

### 8.7 Wire into `AegisBrain.research()` ✅

```python
# aegis/brain.py
async def research(self, ticker, conn, trade_date=None,
                   positions=None, nlv=None):
    portfolio_ctx = _build_portfolio_context(positions, nlv, self._execution_cfg)
    state, signal = await loop.run_in_executor(
        None, self._graph.propagate, ticker, trade_date, portfolio_ctx,
    )
```

### 8.8 Pass T212 Data from Callers ✅

Both `main.py` (`_run_screener_job`) and `services/telegram_service.py` (`/research` handler) now fetch `get_positions()` + `get_account_summary()` before calling `brain.research()`, passing them as `positions=` and `nlv=` kwargs. Graceful fallback: if T212 calls fail, `positions=None` → brain runs without portfolio context (same as pre-Phase 8).

### 8.9 Backtest: MSFT With vs. Without Portfolio Context 🔧

Comparison test: `tests/test_portfolio_context.py`
- **Test A (baseline):** MSFT analysis with `portfolio_context=""` — matches existing eval behaviour
- **Test B (portfolio-aware):** MSFT analysis with a fake portfolio:
  - NLV €10,240, 4 positions (40% allocated), €6,140 available
  - AAPL at -12.3% (Technology), NESN.SW +8.1% (Consumer Staples), ASML +15.4% (Technology), ROP -5.7% (Industrials)
  - Technology sector already at 20.5%
- Both outputs saved to `eval_results/MSFT/` for manual comparison

**Expected improvements with portfolio context:**
- Trader acknowledges €6,140 available capital and €1,024 max position size
- PM notices AAPL underperforming (-12.3%, same sector) and considers substitution
- Position sizing grounded in actual NLV, not abstract "50% of intended size"
- Sector concentration warning: Technology already at 20.5%, adding MSFT increases it

### 8.10 Acceptance Criteria

- [ ] `propagate("AAPL", "2026-04-10")` without the new kwarg works identically (backward compat)
- [ ] `pytest tests/ -x` passes with no regressions
- [ ] MSFT analysis with fake portfolio references available capital, holdings, and sector exposure
- [ ] Portfolio Manager mentions substitution opportunity (AAPL → MSFT)
- [ ] MSFT analysis without portfolio produces thesis equivalent to existing baseline
- [ ] `_log_state()` includes `portfolio_context` in eval JSON for audit

### Files Changed

| File | Change | Breaking? |
|---|---|---|
| `tradingagents/agents/utils/agent_states.py` | Add `portfolio_context` field to `AgentState` | No |
| `tradingagents/graph/propagation.py` | Accept `portfolio_context=""` kwarg | No |
| `tradingagents/graph/trading_graph.py` | Forward kwarg through `propagate()` + `_log_state()` | No |
| `tradingagents/agents/trader/trader.py` | Read context into system prompt | No |
| `tradingagents/agents/managers/portfolio_manager.py` | Read context into PM prompt | No |
| `aegis/brain.py` | `_build_portfolio_context()` + `research()` wiring | No |
| `main.py` | Fetch positions+NLV, pass to `brain.research()` | No |
| `services/telegram_service.py` | `/research` fetches portfolio before brain call | No |

---

## Phase 9 — Swap Proposals & Exit Quantity Fix

**Goal:** (A) Fix the exit-order quantity bug that over-sizes sell orders, and (B) introduce a deterministic swap-proposal system that lets users rotate out of existing positions into new candidates — entirely from Telegram, with a minimum profit guard to prevent selling at a loss.

### Background & Motivation

Two issues surfaced during code review:

1. **Exit quantity bug.** In `_handle_approve()`, exit sell orders are sized using `total_qty = plan.t1_qty + plan.t2_qty + plan.t3_qty`. However, at that point only T1 (market order) has actually filled — T2 and T3 are resting limit orders that may never fill. Placing sells for all three tranches risks T212 rejecting the order (insufficient shares) or creating an unintended short if partial fills happen.

2. **Swap strategy is prose-only.** The Portfolio Manager and Trader LLM agents can _recommend_ substituting underperforming holdings, but the output is unstructured text. The user must then manually log into T212, sell the old position, compute the buy size, and place the new entry — defeating the purpose of a Telegram-driven workflow.

Additionally, the user requirement: **never sell an existing position at a loss for a swap.** Operational costs (T212 spread, potential FX conversion) make loss-bearing swaps doubly destructive. A configurable minimum profit threshold must gate all swap candidates.

---

### 9.1 Fix Exit Quantity Bug ⬜

**File:** `services/telegram_service.py` — `_handle_approve()`

**Current (buggy):**
```python
total_qty = plan.t1_qty + plan.t2_qty + plan.t3_qty
exit_ids = await self._executor.place_exit_orders(plan, total_qty, self._conn)
```

**Fixed:**
```python
# Only T1 (market order) is guaranteed filled at this point.
# T2 and T3 are resting limit orders — exit sells should cover T1 only.
exit_ids = await self._executor.place_exit_orders(plan, plan.t1_qty, self._conn)
```

**Rationale:** Exit sells are placed immediately after entry. Only the T1 market order has filled. T2/T3 limit orders may fill later (or never). When T2/T3 fill in the future, additional exit orders can be placed manually via `/cancel` + re-entry, or via a future fill-monitoring feature. This matches the 33/33/34 tranche design where each tranche's exit is managed independently.

**Acceptance:**
- [ ] Exit sell quantity = `plan.t1_qty` (not total)
- [ ] Each exit sell = `t1_qty / 2` (50/50 split at +25% and +55%)
- [ ] Unit test covers the fix

---

### 9.2 Swap Proposal: Config ⬜

**File:** `config.yaml` — new `swap` section under `execution`

```yaml
execution:
  # … existing fields …

  # ── Swap rotation settings ───────────────────────────────────────
  swap_enabled: true                    # Enable swap proposals when cash is insufficient
  swap_min_profit_pct: 0.05            # 5% minimum unrealised profit to be swap-eligible
                                        # Covers T212 spread + FX conversion costs
                                        # Set higher (e.g. 0.08) for non-EUR stocks with FX overhead
  swap_prefer_same_sector: true         # Prefer swapping within the same sector (reduces sector drift)
```

**Design notes on `swap_min_profit_pct`:**
- This is the **floor** unrealised P&L% a position must have to be considered for swap exit.
- A position at +3% is NOT eligible (below 5% threshold) — the operational cost would eat the gain.
- A position at +7% IS eligible — the user locks in real profit after costs.
- The value of `0.05` (5%) is conservative and covers:
  - T212 bid-ask spread (~0.1–0.5% for liquid large-caps)
  - FX conversion cost (~0.15% for EUR↔USD, ~0.5% for exotic pairs)
  - Psychological "minimum acceptable gain" to justify selling a winner early

---

### 9.3 `SwapSuggestion` Dataclass ⬜

**File:** `aegis/brain.py`

```python
@dataclass
class SwapSuggestion:
    """Deterministic swap proposal: sell an existing position to fund a new one."""

    # ── What to sell ──────────────────────────────────────────────
    sell_ticker: str
    sell_qty: float                   # shares to sell (full position or partial)
    sell_current_price: float         # live market price at computation time
    sell_avg_price: float             # average cost basis from T212
    sell_pnl_pct: float              # unrealised P&L % (must be >= swap_min_profit_pct)
    sell_proceeds: float             # estimated cash freed: sell_qty × sell_current_price

    # ── What to buy ───────────────────────────────────────────────
    buy_ticker: str
    buy_capital: float               # capital allocated to new position (≤ sell_proceeds)

    # ── Why ───────────────────────────────────────────────────────
    reason: str                       # human-readable one-liner
```

---

### 9.4 `_compute_swap_suggestion()` — Deterministic Candidate Selection ⬜

**File:** `aegis/brain.py`

**Algorithm (zero-LLM, pure math):**

```
Input:
  - new_ticker: str (the ticker brain wants to BUY)
  - required_capital: float (from position_size_pct × NLV)
  - available_cash: float (from T212 account summary)
  - positions: list[dict] (from T212 get_positions())
  - config: swap_min_profit_pct, swap_prefer_same_sector

Steps:
  1. If available_cash >= required_capital → return None (no swap needed)

  2. shortfall = required_capital - available_cash

  3. For each position in portfolio:
     a. pnl_pct = (current_price - avg_price) / avg_price
     b. SKIP if pnl_pct < swap_min_profit_pct  ← THE KEY GUARD
     c. SKIP if ticker == new_ticker (can't swap into itself)
     d. position_value = quantity × current_price
     e. Record as candidate with (ticker, pnl_pct, value, sector)

  4. If no candidates → return None (all positions are below min profit or at a loss)
     → Telegram shows: "Insufficient cash and no swap-eligible positions (all below +5% profit)"

  5. Sort candidates:
     - If swap_prefer_same_sector: prioritise same-sector positions
     - Within group: sort by pnl_pct ASCENDING (sell the lowest-profit eligible first,
       preserving high-performers as runners)

  6. Select best candidate. Compute sell quantity:
     - If candidate value >= shortfall:
       sell_qty = ceil(shortfall / current_price)  # partial sell
     - Else:
       sell_qty = full position quantity  # sell entire position

  7. Return SwapSuggestion with all fields populated
```

**Why sell lowest-profit-eligible first?** Higher-profit positions are more likely to be "runners" with continued momentum. We sell the one that just barely clears the profit threshold — it has less upside remaining relative to the new opportunity.

---

### 9.5 Wire Swap into Research Flow ⬜

**File:** `aegis/brain.py` — `AegisBrain.research()`

After computing `ResearchResult`, if signal is BUY/OVERWEIGHT, call `_compute_swap_suggestion()`:

```python
# Inside research(), after building ResearchResult:
swap: SwapSuggestion | None = None
if result.signal in ("BUY", "OVERWEIGHT") and positions and nlv:
    available_cash = _get_available_cash(nlv, positions)
    capital = min(nlv * self._position_size_pct, self._position_size_max)
    swap = _compute_swap_suggestion(
        new_ticker=ticker,
        required_capital=capital,
        available_cash=available_cash,
        positions=positions,
        swap_min_profit_pct=self._execution_cfg.get("swap_min_profit_pct", 0.05),
        swap_prefer_same_sector=self._execution_cfg.get("swap_prefer_same_sector", True),
    )
result.swap_suggestion = swap
```

Add `swap_suggestion: SwapSuggestion | None = None` to `ResearchResult` dataclass.

---

### 9.6 Telegram Swap Card & Buttons ⬜

**File:** `services/telegram_service.py`

Extend `_build_proposal_text()` with a swap section when `result.swap_suggestion` is not None:

```
🔄 *SWAP SUGGESTION*
  Sell: AAPL  15.00 shares @ $198.50  (avg $172.30, P&L: +15.2%)
  Proceeds: ~$2,977.50
  Buy: MSFT  $2,977.50 allocated (3 tranches as above)
  
  💡 Selling lowest-profit eligible position to fund new entry.
     Min profit threshold: 5.0%
```

**New inline buttons when swap is suggested:**

```
[✅ Approve Swap]  [✅ Buy Only]  [📄 Full Thesis]  [❌ Cancel]
```

- **Approve Swap** → executes sell of existing position + buy of new position
- **Buy Only** → ignores swap, attempts buy with available cash only (may be partial or rejected if insufficient)
- **Cancel** → dismiss

When no swap candidate is eligible (all below min profit), show:

```
⚠️ *INSUFFICIENT CASH*
  Required: $2,500.00 | Available: $800.00
  No positions eligible for swap (all below +5.0% profit threshold).
  Consider /cancel on resting limit orders or deposit funds.
```

---

### 9.7 `execute_swap()` — Execution Logic ⬜

**File:** `aegis/execution.py`

New method on `TrancheExecutor`:

```python
async def execute_swap(
    self, swap: SwapSuggestion, buy_plan: OrderPlan, conn: aiosqlite.Connection,
) -> dict:
    """
    Execute a swap: sell existing position, then buy new position.
    
    Returns dict with sell_order_id, entry_ids, exit_ids.
    """
    # 1. Place market sell for existing position
    sell_resp = await self._t212.place_market_order(
        swap.sell_ticker, -swap.sell_qty,  # negative = sell
    )
    sell_order_id = str(sell_resp.get("id", ""))
    await db.insert_trade(
        conn, ticker=swap.sell_ticker, direction="sell",
        tranche=0, quantity=swap.sell_qty,
        price=swap.sell_current_price, order_id=sell_order_id,
    )

    # 2. Execute entry tranches for new position
    entry_ids = await self.execute_entry(buy_plan, conn)

    # 3. Place exit orders (T1 quantity only — see 9.1 fix)
    exit_ids = await self.place_exit_orders(buy_plan, buy_plan.t1_qty, conn)

    return {
        "sell_order_id": sell_order_id,
        "entry_ids": entry_ids,
        "exit_ids": exit_ids,
    }
```

---

### 9.8 Telegram `_handle_approve_swap()` ⬜

**File:** `services/telegram_service.py`

New callback handler for `approve_swap:{ticker}`:

```python
async def _handle_approve_swap(self, query, ticker: str) -> None:
    pending = self._pending.get(ticker)
    if not pending:
        await query.edit_message_text(f"❌ No pending proposal for {ticker}.")
        return

    result, plan, cached_var = pending
    swap = result.swap_suggestion

    if not swap or not plan:
        await query.edit_message_text("❌ No swap suggestion available.")
        return

    if not self._shield.is_market_open():
        await query.edit_message_text("⏰ Market closed — try again later.")
        return

    # VaR re-check (same as _handle_approve)
    # … [omitted for brevity — same pattern as existing VaR re-check]

    await query.edit_message_text(
        f"⏳ Executing swap: sell *{swap.sell_ticker}* → buy *{ticker}*…",
        parse_mode=ParseMode.MARKDOWN,
    )

    try:
        result_dict = await self._executor.execute_swap(swap, plan, self._conn)
        del self._pending[ticker]

        await query.message.reply_text(
            f"✅ *SWAP COMPLETE*\n\n"
            f"Sold: {swap.sell_ticker} × {swap.sell_qty:.2f} "
            f"(+{swap.sell_pnl_pct:.1%} profit locked)\n"
            f"Bought: {ticker} — 3 tranches placed\n"
            f"Exit: 2 limit sells placed\n\n"
            f"Check T212 app to confirm fills.",
            parse_mode=ParseMode.MARKDOWN,
        )
    except Exception as exc:
        log.exception("Swap execution failed: %s → %s", swap.sell_ticker, ticker)
        await query.message.reply_text(
            f"🚨 Swap failed:\n`{exc}`",
            parse_mode=ParseMode.MARKDOWN,
        )
```

---

### 9.9 Acceptance Criteria

**Exit fix (9.1):**
- [ ] Exit sell quantity equals `plan.t1_qty` (33% of capital), not total
- [ ] Each exit sell = `t1_qty / 2` at +25% and +55%
- [ ] Existing test suite passes with no regressions

**Swap proposal (9.2–9.8):**
- [ ] `config.yaml` has `swap_min_profit_pct: 0.05` and `swap_enabled: true`
- [ ] Swap suggestion is only generated when `available_cash < required_capital`
- [ ] Positions below `swap_min_profit_pct` are NEVER selected for swap
- [ ] Positions at a loss are NEVER selected for swap
- [ ] When no position meets the profit threshold, Telegram shows "no eligible positions" message
- [ ] Swap card shows sell ticker, qty, price, P&L%, proceeds, and buy allocation
- [ ] [Approve Swap] executes sell → buy → exit in sequence
- [ ] [Buy Only] skips the sell and places buy with available cash
- [ ] Sell orders use market order (immediate fill to free cash for buy)
- [ ] All swap trades are recorded in `trades` table with `direction="sell"`, `tranche=0`
- [ ] Unit tests cover: eligible swap found, no eligible swap (all at loss), no eligible swap (all below threshold), partial sell for shortfall
- [ ] VaR re-check runs before swap execution (same as regular approve)

### Files Changed

| File | Change | Breaking? |
|---|---|---|
| `services/telegram_service.py` | Fix exit qty (T1 only); add swap card, `approve_swap`/`buy_only` callbacks | No |
| `aegis/brain.py` | Add `SwapSuggestion` dataclass, `swap_suggestion` on `ResearchResult`, `_compute_swap_suggestion()` | No |
| `aegis/execution.py` | Add `execute_swap()` method | No |
| `config.yaml` | Add `swap_enabled`, `swap_min_profit_pct`, `swap_prefer_same_sector` | No |
| `tests/test_swap.py` | New unit tests for swap selection logic | No |

---

## Phase 11 — Shared yfinance Price Cache ✅

**Goal:** Eliminate redundant yfinance API calls by extracting the screener's existing delta-update cache logic into a shared module. Brain (`_compute_price_context`) and VaR Gate (`_download_returns`) now read from the same `daily_ohlcv_cache.parquet` the screener already writes, instead of calling yfinance directly on every invocation.

### Problem

| Consumer | Before Phase 11 | API calls per invocation |
|---|---|---|
| Screener | Delta-cached `daily_ohlcv_cache.parquet` | ~0 (cache hit after first run) |
| Brain `_compute_price_context()` | Fresh `yf.download(period="5y")` every time | 1 full 5y download per research |
| VaR Gate `_download_returns()` | Fresh `yf.download(period="~430d")` every time | 1 download per pre-trade check |

This meant every `/research` command triggered 2 redundant yfinance downloads for data the screener had already cached.

### Solution

New module `aegis/price_cache.py` provides two public functions:

```python
def read_daily_cache(tickers: list[str], min_days: int = 252) -> pd.DataFrame
def read_5y_cache(ticker: str) -> pd.Series | None
```

**Delta-update rules** (identical to screener's `_load_daily_cache()`):
- Ticker cached + up-to-date today → **pure read, zero API calls**
- Ticker cached but stale ≤ 5 days → **delta download (period="5d") + merge**
- Ticker cached but stale > 5 days → **full re-download**
- Ticker not in cache → **full download + append to cache**

**Cache files:**
| File | Contents | Written by | Read by |
|---|---|---|---|
| `data/daily_ohlcv_cache.parquet` | ~1y daily OHLCV, MultiIndex (ticker → OHLCV) | Screener + price_cache | price_cache → brain, var_gate |
| `data/brain_5y_cache.parquet` | ~5y daily OHLCV (Close used for narrative) | price_cache | price_cache → brain |

**Thread safety:** `threading.Lock` singleton in `price_cache.py`. Screener and brain both run as thread-pool executors inside the same asyncio process.

**Fallback:** If both caches miss (exotic ticker not in screener universe), brain and var_gate fall back to direct `yf.download()` — no hard failure.

### After Phase 11

| Consumer | API calls per invocation |
|---|---|
| Screener | ~0 (unchanged — writes its own cache) |
| Brain `_compute_price_context()` | **0** for screened tickers (cache hit); 1 for first-time 5y data |
| VaR Gate `_download_returns()` | **0** for portfolio tickers in cache; fallback for exotic tickers only |

### 11.1 `aegis/price_cache.py` — Shared Cache Module ✅

New module with:
- `DAILY_CACHE_PATH = Path("data/daily_ohlcv_cache.parquet")` — same file screener writes
- `FIVEYEAR_CACHE_PATH = Path("data/brain_5y_cache.parquet")` — new, brain-only
- `read_daily_cache(tickers, min_days)` — reads/delta-updates shared parquet
- `read_5y_cache(ticker)` — reads/delta-updates 5y Close for single ticker
- `_yf_download()` — normalises single-ticker output to MultiIndex
- `_download_chunked()` — batch download with retry/backoff

### 11.2 Refactor VaR Gate ✅

**File:** `aegis/var_gate.py`

- `_download_returns()` now calls `price_cache.read_daily_cache(tickers, min_days=lookback_days)` instead of `yf.download()`
- Added `_single_ticker_fallback()` for tickers not in cache
- Added `_download_returns_fallback()` for complete cache miss (empty cache)
- All existing `_compute_var()` logic unchanged — only the data source changed

### 11.3 Refactor Brain ✅

**File:** `aegis/brain.py`

- `_compute_price_context()` now reads 1y data from `price_cache.read_daily_cache([ticker])`
- 5y data (for narrative `price_5y_low`, `price_5y_high`) from `price_cache.read_5y_cache(ticker)`
- Falls back to direct `yf.download(period="5y")` only when both caches miss
- All downstream logic (SMA20, entry/exit tranches, price narrative) unchanged

### 11.4 Tests ✅

**File:** `tests/test_price_cache.py` — 9 new tests

| Test | Validates |
|---|---|
| `test_cache_hit_skips_download` | Fresh cache → `_download_chunked` NOT called |
| `test_cache_miss_downloads_and_saves` | New ticker → download called, parquet written, old tickers preserved |
| `test_stale_cache_delta_updates` | 2-day stale cache → delta download with `period="5d"` |
| `test_empty_tickers_returns_empty` | Empty input → empty output |
| `test_5y_cache_hit_skips_download` | Fresh 5y cache → `_yf_download` NOT called |
| `test_5y_cache_miss_downloads` | New ticker → 5y download, parquet created |
| `test_var_gate_reads_cache` | VaR gate calls `read_daily_cache`, not `yf.download` |
| `test_brain_reads_cache` | Brain calls both cache functions, produces correct `PriceContext` |
| `test_brain_falls_back_on_cache_miss` | Both caches empty → direct yfinance fallback works |

### Acceptance Criteria ✅

- [x] `aegis/price_cache.py` created with `read_daily_cache()` and `read_5y_cache()`
- [x] `var_gate._download_returns()` reads from shared cache (zero yfinance for cached tickers)
- [x] `brain._compute_price_context()` reads 1y from shared cache, 5y from dedicated cache
- [x] Both modules fall back to direct yfinance on cache miss (no hard failure)
- [x] Screener unchanged — continues writing `daily_ohlcv_cache.parquet` independently
- [x] Thread safety via `threading.Lock` (brain + screener run in same process)
- [x] 9 new unit tests pass; all 101 existing tests pass (3 skipped)
- [x] Agent flow (Tauric LLM pipeline) completely unaffected

### Files Changed

| File | Change | Breaking? |
|---|---|---|
| `aegis/price_cache.py` | **New** — shared cache module with delta-update logic | No |
| `aegis/var_gate.py` | `_download_returns()` reads from `price_cache.read_daily_cache()` | No |
| `aegis/brain.py` | `_compute_price_context()` reads from `price_cache.read_daily_cache()` + `read_5y_cache()` | No |
| `tests/test_price_cache.py` | **New** — 9 unit tests for cache + integration with brain/var_gate | No |
| `aegis/screener.py` | **Unchanged** — continues using its own `_load_daily_cache()` | No |

---

## Phase 10 — Backtest & Screener Improvements

**Goal:** Improve backtest accuracy by including dividend income in P&L, and add a configurable maximum dividend yield cap to both the production screener and the backtest replay to reject data-quality outliers (e.g., yfinance returning >20% yields for special/liquidating distributions).

### 10.1 `config.yaml` — `max_div_yield_pct`

Added `max_div_yield_pct: 0.20` under **screener** section.  Tickers with `dividendYield` above this ceiling are rejected in both production and backtest paths.

### 10.2 `aegis/screener.py` — Max Dividend Yield Cap

- `PositionScreener.__init__()` reads `max_div_yield_pct` from config (default 0.20).
- `_evaluate_pop_candidate()` rejects candidates whose `dividend_yield > self.max_div_yield` after the market-cap gate, incrementing `dropped_stage3_fundamentals`.

### 10.3 `scripts/backtest_screener.py` — Max Dividend Yield Cap

- `run_screener_historical()` reads `max_div_yield_pct` from screener config.
- After the existing dividend-yield normalisation block (which converts `>1.0` values from percentage form), tickers exceeding the cap are skipped with a debug log.

### 10.4 `config.yaml` — `risk_free_rate_annual`

Moved the previously hardcoded 4.5% risk-free rate to `backtest.risk_free_rate_annual` in `config.yaml`.  The backtest script reads from config with an optional `--risk-free-rate` CLI override.

### 10.5 Dividend Income in Backtest P&L

Previously, `compute_portfolio_returns()` computed price-only returns via `pct_change()`.  This phase adds:

1. **`fetch_forward_dividends(tickers, eval_date, hold_days)`** — fetches per-share dividend payments (ex-date + amount) from `yf.Ticker().dividends` for the holding window.
2. **`compute_portfolio_returns()`** — new optional `dividends` parameter.  On each ex-date, `div_amount / close_price` is added to the daily return for that ticker.  Per-ticker total returns also include cumulative dividend income (`sum(divs) / entry_price`).

This gives a **total return** (price + income) view, which is more realistic for the 6–12 month holding periods the screener targets.

### 10.6 Acceptance Criteria

- [x] `config.yaml` contains `screener.max_div_yield_pct: 0.20`
- [x] `config.yaml` contains `backtest.risk_free_rate_annual: 0.02`
- [x] Production screener rejects tickers with div yield > cap
- [x] Backtest replay rejects tickers with div yield > cap
- [x] Backtest P&L includes dividend income on ex-dates
- [x] Per-ticker returns include cumulative dividend income
- [x] No breaking changes to existing interfaces

### Files Changed

| File | Change | Breaking? |
|---|---|---|
| `config.yaml` | Added `screener.max_div_yield_pct`, `backtest.risk_free_rate_annual` | No |
| `aegis/screener.py` | `__init__` reads `max_div_yield_pct`; `_evaluate_pop_candidate` enforces cap | No |
| `scripts/backtest_screener.py` | `max_div_yield` filter; `fetch_forward_dividends()`; `compute_portfolio_returns()` accepts dividends | No |
| `documents/IMPLEMENTATION_PLAN.md` | Phase 10 added | No |
