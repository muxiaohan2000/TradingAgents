# Aegis Trader

A semi-autonomous position trading engine built on top of [TauricResearch/TradingAgents](https://github.com/TauricResearch/TradingAgents), targeting 50% annual returns via long-term (6–12 month) position trading with a human-in-the-loop approval gate.

> **Status:** Live on Fly.io — paper trading (demo mode). Machine: `1851e36a140dd8`, region: `ams`.  
> **Safety policy:** Every trade requires manual Telegram approval. The Aegis Shield enforces a configurable daily drawdown circuit-breaker.

---

## Architecture

```
Screener (yfinance + TA-Lib)
    │
    ▼
Brain (TauricResearch multi-agent graph — DeepSeek R1 + V3)
    │  Bull/Bear debate → Position Thesis
    ▼
Telegram Gate  ──[Approve]──▶  Execution (Trading 212 REST API)
                                  3 entry tranches + 2 exit limits
    ▲
Aegis Shield (background risk monitor — polls T212 every 30s)
    └── Circuit breaker: halt + cancel all orders if drawdown ≥ 10%
```

**Key components:**

| Module | File | Purpose |
|--------|------|---------|
| Shield | `aegis/shield.py` | Drawdown monitor, market-hours gate, daily reset |
| Screener | `aegis/screener.py` | Drop & Pop filter — no LLMs; deterministic |
| Brain | `aegis/brain.py` | Wrapper around TauricResearch graph |
| Execution | `aegis/execution.py` | Tranche-based T212 order placement |
| VaR Gate | `aegis/var_gate.py` | Pre-trade historical VaR check |
| Telegram | `services/telegram_service.py` | Bot + inline approve/dismiss buttons |
| Database | `aegis/database.py` | SQLite — trades, rationales, snapshots, alerts |
| T212 Client | `aegis/t212_client.py` | Async httpx client with rate-limit + retry |

---

## Local Development

```bash
# One-time setup
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Copy secrets (never commit .env)
cp .env.example .env
# Fill in: T212_API_KEY, T212_ENV=demo, TELEGRAM_BOT_TOKEN,
#          TELEGRAM_ALLOWED_CHAT_ID, DEEPSEEK_API_KEY

# Run
python main.py
```

**Required `.env` keys:**

| Key | Value |
|-----|-------|
| `T212_API_KEY` | Trading 212 API key (demo or live) |
| `T212_ENV` | `demo` or `live` |
| `TELEGRAM_BOT_TOKEN` | BotFather token |
| `TELEGRAM_ALLOWED_CHAT_ID` | Your Telegram chat ID |
| `DEEPSEEK_API_KEY` | DeepSeek API key |

**Run tests:**
```bash
pytest tests/
```

> ⚠️ TA-Lib C library required for local dev. Ubuntu: `sudo apt install ta-lib`. macOS: `brew install ta-lib`.

---

## Deployment Management

Production runs on **Fly.io** (Amsterdam). The Docker image is built remotely by Fly.io's Depot builder — no local Docker required for deploys.

### Live deployment details

| Property | Value |
|----------|-------|
| App | `aegis-trader` |
| Machine ID | `1851e36a140dd8` (`twilight-dust-4523`) |
| Region | `ams` (Amsterdam) |
| Volume | `vol_v3g0kne22jn5gom4` — `aegis_data` — 3 GB |
| VM | `shared-cpu-1x`, 1 GB RAM |
| Restart policy | `always` (auto-recovers from crashes) |
| Image | `312 MB` (Python 3.12-slim + TA-Lib) |

### One-time setup (already done)

```bash
# Install flyctl
curl -L https://fly.io/install.sh | sh
export PATH="$HOME/.fly/bin:$PATH"

fly auth login
fly apps create aegis-trader --org personal
fly volumes create aegis_data --app aegis-trader --region ams --size 3

# Set secrets from .env
grep -v '^#' .env | grep '=' | xargs fly secrets set --app aegis-trader
```

### Deploy a code change

```bash
export PATH="$HOME/.fly/bin:$PATH"
fly deploy --app aegis-trader
```

- Builds a new Docker image on Fly.io's remote builder (~2–3 min)
- Replaces the running machine with zero downtime
- Volume data (`aegis_trades.db`, price cache) is preserved across all deploys

> `fly machines restart` does **not** pick up new code — always use `fly deploy`.

### Update a secret (no redeploy needed)

```bash
fly secrets set --app aegis-trader KEY="new_value"
# Machine automatically restarts with the new secret
```

### Switch to live trading

```bash
fly secrets set --app aegis-trader T212_API_KEY="<live_key>" T212_ENV="live"
# Telegram confirms: 🚀 Aegis Trader started (LIVE mode)
```

### Monitoring & operations

```bash
# Live log stream
fly logs --app aegis-trader

# Machine status
fly machines list --app aegis-trader

# Open a shell on the running machine
fly ssh console --app aegis-trader

# Download the SQLite DB locally
fly sftp get --app aegis-trader /app/data/aegis_trades.db ./aegis_$(date +%Y%m%d).db

# Check volume snapshots (automated daily backups)
fly volumes snapshots vol_v3g0kne22jn5gom4 --app aegis-trader
```

### Telegram commands (while running)

| Command | Action |
|---------|--------|
| `/status` | Shield status, NLV, drawdown %, last poll time |
| `/portfolio` | Open positions with live P&L |
| `/orders` | Resting T2/T3 limit orders |
| `/pnl` | Realised + unrealised P&L |
| `/research TICKER` | Trigger manual research |
| `/cancel TICKER` | Cancel all resting orders for a ticker |

### Key configuration (`config.yaml`)

```yaml
shield:
  daily_max_loss_pct: 0.10    # 10% drawdown → halt + cancel all orders
  poll_interval_seconds: 30

screener:
  run_time_utc: "6:00"        # Mon–Fri, before EU open
  max_results: 3

execution:
  position_size_pct: 0.10     # 10% of NLV per position
  position_size_max: 5000.0   # Hard cap (EUR)
  exit_target_1_pct: 0.25     # Partial exit at +25%
  exit_target_2_pct: 0.55     # Partial exit at +55%
```

`config.yaml` is baked into the image at deploy time. To change it: edit locally, then `fly deploy`.

---

## Documents

| File | Contents |
|------|----------|
| `documents/VPS_DEPLOYMENT.md` | Full Fly.io deployment guide + Week 1 paper trading checklist |
| `documents/IMPLEMENTATION_PLAN.md` | Phase-by-phase build history and acceptance criteria |
| `documents/PRD.md` | Product requirements |
| `documents/architecture-design.md` | System architecture |
| `documents/TEST_PLAN.md` | Test strategy |

---

## TauricResearch/TradingAgents

Aegis Trader is built as a fork overlay on top of [TauricResearch/TradingAgents](https://github.com/TauricResearch/TradingAgents) — a multi-agent LLM trading research framework.

The `tradingagents/` directory is the upstream framework (do not modify internals). All Aegis-specific code lives in `aegis/`, `services/`, and `main.py`.

> TradingAgents is designed for research purposes. Trading performance may vary. [It is not intended as financial, investment, or trading advice.](https://tauric.ai/disclaimer/)

[![arXiv](https://img.shields.io/badge/arXiv-2412.20138-B31B1B?logo=arxiv)](https://arxiv.org/abs/2412.20138)
