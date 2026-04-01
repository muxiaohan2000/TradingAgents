# Aegis Trader — End-to-End Implementation Plan

## Foundation Principle

**We do not build from scratch.** Aegis Trader is built by forking `TauricResearch/TradingAgents` and adding layers on top of it. The Tauric repo provides a production-grade multi-agent research engine — our job is to:

1. Configure it for long-term position trading (vs. its default short-term focus)
2. Replace its simulated exchange output with real Trading 212 REST API calls
3. Add the Aegis Shield (risk monitor) and Deterministic Screener as new modules
4. Wire everything together with a Telegram human-in-the-loop gate

All phases target the Trading 212 **demo environment** first. Switching to live requires a single config change.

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

### 0.2 Install Base Dependencies & Verify Tauric Works

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e .                    # install tradingagents package from repo

# Copy and fill Tauric's .env.example
cp .env.example .env
# Set: OPENAI_API_KEY (or ANTHROPIC_API_KEY etc.)

# Smoke test — should run the Tauric pipeline on a ticker and print a decision
python -c "
from tradingagents.graph.trading_graph import TradingAgentsGraph
from tradingagents.default_config import DEFAULT_CONFIG
ta = TradingAgentsGraph(debug=False, config=DEFAULT_CONFIG.copy())
_, decision = ta.propagate('AAPL', '2026-01-15')
print(decision)
"
```

This must succeed before any Aegis code is written.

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
  llm_provider: "openai"
  deep_think_llm: "gpt-4o"
  quick_think_llm: "gpt-4o-mini"
  max_debate_rounds: 2               # Enough for Bull vs Bear; keep cost low
  online_tools: true

shield:
  poll_interval_seconds: 30
  daily_max_loss_pct: 0.10           # 10% triggers circuit breaker
  market_open_hour_utc: 14           # NYSE: 14:30 UTC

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

Single class that is the only file in the project that talks to Trading 212:

```python
class T212Client:
    def __init__(self, api_key: str, api_secret: str, env: str = "demo"):
        # base_url = "https://demo.trading212.com/api/v0"  (env=="demo")
        #          = "https://live.trading212.com/api/v0"  (env=="live")
        # auth = httpx.BasicAuth(api_key, api_secret)
        # single shared httpx.AsyncClient

    async def get_account_summary(self) -> dict:    # GET /equity/account/summary
    async def get_open_orders(self) -> list[dict]:  # GET /equity/orders
    async def cancel_order(self, order_id: str) -> bool:   # DELETE /equity/orders/{id}
    async def cancel_all_orders(self) -> list[str]:        # cancel each open order
    async def place_market_order(self, ticker: str, quantity: float) -> dict:
    async def place_limit_order(self, ticker: str, quantity: float,
                                limit_price: float) -> dict:
    async def get_positions(self) -> list[dict]:    # GET /equity/positions
```

**Rate-limit + retry logic (built into every request):**
```
1. If _ratelimit_remaining < 20% of _ratelimit_limit → sleep until _ratelimit_reset
2. On 429 → read x-ratelimit-reset, sleep until reset, retry
3. On 5xx/timeout → exponential backoff: min(2 * 2^attempt + jitter, 300s)
4. After 3 consecutive failures → raise CircuitBreakerError
5. On any 2xx → update _ratelimit_remaining and _ratelimit_reset from headers
```

### 1.2 `aegis/shield.py` — Risk Monitor

```python
class AegisShield:
    async def run(self):
        # Infinite asyncio loop, sleeps poll_interval_seconds between checks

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

## Phase 2 — The Deterministic Screener

**Goal:** Zero-LLM, zero-cost daily filter that narrows thousands of stocks to 1–3 candidates to feed into the Tauric brain.

### 2.1 `aegis/screener.py`

```python
class PositionScreener:
    async def run(self) -> list[dict]:
        # Returns: [{ ticker, name, price, market_cap, rel_volume, pct_from_52w_high }]

    def _fetch_universe(self) -> list[str]:
        # Static list of S&P 500 + Russell 1000 tickers
        # yf.download(tickers, period="1y", auto_adjust=True, group_by="ticker")

    def _apply_filters(self, data) -> list[dict]:
        # Filter 1: market_cap >= min_market_cap_usd
        # Filter 2: close[-1] > talib.SMA(close, timeperiod=200)[-1]
        # Filter 3: volume[-1] / mean(volume[-20:]) >= min_relative_volume
        # Filter 4: close[-1] >= 52w_high * (1 - near_52w_high_pct)
        # NaN on any field → skip ticker silently

    def _rank_candidates(self, candidates: list[dict]) -> list[dict]:
        # Sort: relative_volume DESC → return top 3
```

**Rules:**
- Use `import talib` directly — the C library is pre-installed in the Docker environment. Do **not** add `try/except ImportError` guards or `pandas.rolling` fallbacks. If the C library is missing in a local dev environment, install it; never work around it.
- Use `talib` for all indicator math, never `pandas.rolling`
- No results → return `[]` (valid; means no setups today)
- Must complete < 2 minutes for a 1500-ticker universe

### 2.2 Acceptance Criteria

- [ ] All four filters pass/fail as expected on known tickers
- [ ] No exceptions on tickers with missing data
- [ ] Runtime < 2 minutes on full universe
- [ ] Output is a stable `list[dict]` with consistent keys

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
AEGIS_CONFIG["llm_provider"]      = "openai"        # from config.yaml
AEGIS_CONFIG["deep_think_llm"]    = "gpt-4o"
AEGIS_CONFIG["quick_think_llm"]   = "gpt-4o-mini"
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
        # quantity_per_tranche = (capital_usd / 3) / plan.tranche_1_price
        # T1: POST /equity/orders/market  → immediate fill
        # T2: POST /equity/orders/limit   → at plan.tranche_2_price
        # T3: POST /equity/orders/limit   → at plan.tranche_3_price
        # All saved to trades table with tranche=1/2/3, status="pending"
        # Return [order_id_1, order_id_2, order_id_3]

    async def place_exit_orders(self, ticker: str,
                                 avg_entry: float, total_qty: float):
        # Exit 1: limit sell total_qty/3 at avg_entry * 1.25  (negative quantity)
        # Exit 2: limit sell total_qty/3 at avg_entry * 1.50  (negative quantity)
        # Exit 3 (runner): no automated order — human manages via /cancel or T212 app

    async def cancel_ticker_orders(self, ticker: str):
        # Load open order_ids from DB for ticker
        # Each: t212.cancel_order(id) → DB update status="cancelled"
```

### 4.3 Acceptance Criteria

- [ ] Messages from unauthorized chat_id are silently dropped (verified in logs)
- [ ] `/research MSFT` triggers brain + sends proposal card with inline buttons
- [ ] `[✅ Approve]` places all 3 entry orders; visible in Trading 212 demo UI
- [ ] Exit limit orders appear in demo order book at correct +25% and +50% prices
- [ ] All orders in `trades` table with correct `order_id`, `tranche`, `status`
- [ ] `[❌ Cancel]` cancels all pending orders and updates DB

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

- [ ] `python main.py` starts Shield + bot + scheduler without errors
- [ ] Shield snapshot appears in DB within 30 seconds of start
- [ ] `/status` returns live data via Telegram
- [ ] `Ctrl+C` shuts down cleanly with no traceback

---

## Phase 6 — Containerisation & Deployment

**Goal:** Reproducible Docker deployment on Hetzner VPS. **Builds on top of Tauric's existing repo structure.**

### 6.1 `Dockerfile`

TA-Lib requires the C library — this is the critical build step:

```dockerfile
FROM python:3.13-slim

RUN apt-get update && apt-get install -y gcc make wget \
    && wget https://sourceforge.net/projects/ta-lib/files/ta-lib/0.4.0/ta-lib-0.4.0-src.tar.gz \
    && tar -xzf ta-lib-0.4.0-src.tar.gz \
    && cd ta-lib && ./configure --prefix=/usr && make && make install \
    && cd .. && rm -rf ta-lib* && apt-get clean

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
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
2. `apt install docker.io docker-compose-plugin`
3. Non-root user + docker group
4. `rsync -av --exclude='.env' . user@vps:/opt/aegis-trader/`
5. Copy `.env` separately via `scp` (never in version control)
6. IP-restrict T212 API key to VPS public IP in Trading 212 account settings
7. `docker compose up -d && docker compose logs -f`

### 6.4 Acceptance Criteria

- [ ] Container builds with TA-Lib C library successfully
- [ ] `docker compose up -d` runs detached
- [ ] Container auto-restarts after `docker kill <id>`
- [ ] `aegis_trades.db` in `./data/` survives `docker compose down && up`
- [ ] T212 API calls succeed from VPS IP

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
