# Aegis Trader — Fly.io Deployment Guide

> **Platform:** [fly.io](https://fly.io) — container PaaS, billed per machine-second.  
> **Region:** `ams` (Amsterdam) — lowest latency to Trading 212 EU servers.  
> **Week 1 policy:** Paper trading only (`T212_ENV=demo`). Switch to live only after completing the Week 1 validation checklist.

**Key difference from a bare VPS:** Fly.io is not a server you SSH into and manage. You push your code from your local machine using the `fly` CLI, and Fly.io builds + runs the Docker image on their infrastructure. All secrets, volumes, and deployments are managed through the CLI.

---

## Deployment Status Tracker

> Last updated: **2026-04-21**. Update this section as each step is completed.

### Part 1 — One-Time Setup

| Step | Task | Status | Notes |
|------|------|--------|-------|
| 1.1 | Install `flyctl` | ✅ Done | v0.4.37 at `~/.fly/bin/flyctl` |
| 1.2 | `fly auth login` | ✅ Done | `xili91@hotmail.com` |
| 1.3 | Create app | ✅ Done | `aegis-trader`, org: `personal` |
| 1.4 | Create volume | ✅ Done | `vol_v3g0kne22jn5gom4`, 3 GB, AMS |
| 1.5 | Set secrets | ✅ Done | 6 keys: `T212_API_KEY`, `T212_ENV=demo`, `T212_API_SECRET`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ALLOWED_CHAT_ID`, `DEEPSEEK_API_KEY` |
| 1.6 | First `fly deploy` | ✅ Done | Machine `1851e36a140dd8` (`twilight-dust-4523`), image `deployment-01KPR8DQRX888X14HGBGRKFPK6`, 312 MB. `.dockerignore` fixed for next deploy. |
| 1.7 | Confirm always-on restart policy | ✅ Done | `fly machine update 1851e36a140dd8 --restart always` — confirmed |
| 1.8 | Verify startup logs + Telegram ping | ✅ Done | All systems GO. Screener at 6:00 UTC confirmed in logs. Shield polling started (30s). Start-of-day NLV: $5000.00 |

### Part 3 — Week 1 Paper Trading Validation

| Test | Description | Status |
|------|-------------|--------|
| 1.1 | Machine stays up 24 h | ⬜ Pending |
| 1.2 | Shield polling (`/status`) | ⬜ Pending |
| 1.3 | Screener fires at 13:00 UTC | ⬜ Pending |
| 2.1 | `/research AAPL` — thesis arrives | ⬜ Pending |
| 2.2 | `[📄 Full Thesis]` button | ⬜ Pending |
| 2.3 | Approve a paper trade (3 tranches) | ⬜ Pending |
| 2.4 | Cancel a proposal | ⬜ Pending |
| 3.1 | `/portfolio` view | ⬜ Pending |
| 3.2 | `/orders` view | ⬜ Pending |
| 3.3 | `/cancel TICKER` | ⬜ Pending |
| 3.4 | `/pnl` view | ⬜ Pending |
| 4.1 | Shield drawdown trigger (simulated) | ⬜ Pending |
| 4.2 | T212 API unreachable (simulated) | ⬜ Pending |
| 4.3 | Machine crash + auto-restart | ⬜ Pending |
| 5.1 | No candidates day | ⬜ Pending |
| 5.2 | Ticker already has resting orders | ⬜ Pending |
| 5.3 | `/research INVALIDTICKER999` | ⬜ Pending |
| 6.1 | VaR gate blocks over-concentration | ⬜ Pending |
| 7.1 | DB backup via `fly sftp get` | ⬜ Pending |
| 7.2 | Volume snapshot visible | ⬜ Pending |
| 7.3 | Log access confirmed | ⬜ Pending |
| 7.4 | Hot config change via redeploy | ⬜ Pending |

### Part 4 — Go-Live Checklist

All items ⬜ Pending — complete Week 1 first.

---

## Part 1 — One-Time Setup (run from your local machine)

### 1.1 Install the Fly CLI (`flyctl`)

```bash
# Linux / macOS
curl -L https://fly.io/install.sh | sh

# Add to PATH (copy the line shown by the installer, e.g.):
export FLYCTL_INSTALL="$HOME/.fly"
export PATH="$FLYCTL_INSTALL/bin:$PATH"
# Add both lines to ~/.bashrc or ~/.zshrc to make permanent
```

### 1.2 Authenticate

```bash
fly auth login
# Opens browser → sign in with your Fly.io account
```

### 1.3 Create the app (one-time, do NOT run again after first deploy)

```bash
cd /path/to/aegis-trader   # your local repo

# Register the app name on Fly.io without deploying yet
fly apps create aegis-trader --org personal
```

> If `aegis-trader` is taken, choose another name and update the `app` field in `fly.toml`.

### 1.4 Create the persistent volume

The volume stores the SQLite database and all price cache files across deploys and restarts.

```bash
# 3 GB is sufficient for 1 year of price cache + DB.
# Fly.io auto-extends it when it reaches 80% full (configured in fly.toml).
fly volumes create aegis_data --app aegis-trader --region ams --size 3
```

### 1.5 Set all secrets

Fly.io secrets replace the `.env` file. They are injected as environment variables at runtime and are never stored in your image or repo.

```bash
fly secrets set --app aegis-trader \
  T212_API_KEY="<your_demo_api_key>" \
  T212_ENV="demo" \
  TELEGRAM_BOT_TOKEN="<your_bot_token>" \
  TELEGRAM_ALLOWED_CHAT_ID="<your_chat_id>" \
  DEEPSEEK_API_KEY="<your_key>"
  # Add whichever LLM key you use: OPENAI_API_KEY, GOOGLE_API_KEY, etc.
```

Verify they are set (values are hidden):
```bash
fly secrets list --app aegis-trader
```

### 1.6 First deploy

```bash
fly deploy --app aegis-trader
```

Fly.io will:
1. Build the Docker image remotely from your repo (using the `Dockerfile`)
2. Push it to their registry
3. Start 1 machine in Amsterdam
4. Mount the `aegis_data` volume at `/app/data`
5. Inject all secrets as env vars

Expected deploy output ends with:
```
✓ Machine 1234abcd updated successfully!
==> Monitoring health checks
```

### 1.7 Confirm the machine is always-on

Because Aegis Trader has no HTTP service, Fly.io will not auto-stop it — but confirm the restart policy so it recovers from any crash:

```bash
# Get the machine ID
fly machines list --app aegis-trader

# Set restart-always (replace <MACHINE_ID> with the ID from above)
fly machine update <MACHINE_ID> --app aegis-trader --restart always
```

### 1.8 Verify startup

```bash
# Stream live logs
fly logs --app aegis-trader
```

Expected startup sequence:
```
[1/11] DB init…
[2/11] T212 client ready (demo)
[3/11] Shield armed. Start-of-day NLV: €XX,XXX.XX
[4/11] OpenSpace disabled — skipping
[5/11] Brain ready
[6/11] Executor ready
[7/11] Telegram bot online
[8/11] Screener scheduler registered (next run: 13:00 UTC)
[9/11] Signal handlers registered
[10/11] All systems go
[11/11] Aegis Trader running 24/7
```

Telegram will receive: `🚀 Aegis Trader started (paper mode)`

---

## Part 2 — Configuration (`config.yaml`)

`config.yaml` is committed to the repo and baked into the Docker image at deploy time. Key values to confirm before first deploy:

```yaml
shield:
  poll_interval_seconds: 30
  daily_max_loss_pct: 0.10        # 10% drawdown → emergency halt

execution:
  position_size_pct: 0.10         # 10% of NLV per position
  position_size_max: 5000.0       # hard cap

screener:
  run_time_utc: "13:00"           # daily run after EU open, before US close
  max_results: 3
  universe: ["us", "eu"]
```

**To change config:** edit `config.yaml` locally, then redeploy:
```bash
fly deploy --app aegis-trader
```
Redeploy takes ~2 minutes and preserves all data in the volume.

---

## Part 3 — Week 1 Paper Trading Validation Checklist

Work through these in order. Each section has an **expected result** and a **what-to-check-if-it-fails** note.

> Keep a log stream open in one terminal: `fly logs --app aegis-trader`

---

### Day 1 — System Health

**Test 1.1 — Machine stays up 24 h**
```bash
fly machines list --app aegis-trader
```
- ✅ Expected: `STATE: started`, uptime > 24 h after first day
- ❌ If stopped: `fly logs --app aegis-trader` to find the crash reason

**Test 1.2 — Shield polling**
- Send `/status` in Telegram
- ✅ Expected: reply with NLV, drawdown %, market open/closed, last poll timestamp
- ❌ If no reply: check secrets with `fly secrets list`, verify `TELEGRAM_BOT_TOKEN` and `TELEGRAM_ALLOWED_CHAT_ID` are set

**Test 1.3 — Scheduled screener at 13:00 UTC**
- Wait until 13:00 UTC on a weekday
- ✅ Expected: Telegram message `⏰ Screener triggered`, followed within ~30 min by candidate proposals OR `📭 Daily screen: no candidates today`
- ❌ If never fires: `fly logs --app aegis-trader | grep scheduler`

---

### Day 1–2 — Manual Research Flow (Happy Path)

**Test 2.1 — Manual research trigger**
```
/research AAPL
```
- ✅ Expected: Thesis card arrives in Telegram with `[✅ Approve]`, `[📄 Full Thesis]`, `[❌ Cancel]` buttons

**Test 2.2 — View full thesis**
- Tap `[📄 Full Thesis]`
- ✅ Expected: Long markdown thesis sent as a follow-up message

**Test 2.3 — Approve a trade (paper)**
- Tap `[✅ Approve]` on any proposal
- ✅ Expected:
  - Telegram confirms 3 tranches executed
  - T1 market order filled immediately (check T212 demo app)
  - T2/T3 limit orders visible in T212 demo portfolio
  - `/orders` shows the resting limit orders in the local DB
  - `/portfolio` shows the new position with live P&L

**Test 2.4 — Cancel a proposal**
- Send `/research MSFT`, then tap `[❌ Cancel]`
- ✅ Expected: `Proposal dismissed — no orders placed.`

---

### Day 2–3 — Order & Portfolio Commands (Happy Path)

**Test 3.1 — Portfolio view**
```
/portfolio
```
- ✅ Expected: table of open positions, entry prices, current prices, P&L

**Test 3.2 — Resting orders view**
```
/orders
```
- ✅ Expected: list of T2/T3 limit orders with ticker, price, status

**Test 3.3 — Manual cancel**
```
/cancel AAPL
```
- ✅ Expected: all resting orders for AAPL cancelled in T212 demo + confirmation message

**Test 3.4 — P&L tracking**
```
/pnl
```
- ✅ Expected: realised + unrealised P&L, progress toward 50% annual target

---

### Day 3 — Shield Unhappy Paths

**Test 4.1 — Drawdown alert (simulated)**

Force a trigger by pushing a temporary config change:

```bash
# Edit config.yaml locally
# Set: daily_max_loss_pct: 0.0001  (0.01% — will trigger on next poll)

# Redeploy
fly deploy --app aegis-trader
```

Within 30 s (next Shield poll):
- ✅ Expected: Telegram `🛑 SHIELD TRIGGERED — drawdown X.XX% exceeded limit`
- ✅ Expected: all open T212 demo orders cancelled
- ✅ Expected: no new orders accepted until next trading day

Restore:
```bash
# Revert config.yaml: daily_max_loss_pct: 0.10
fly deploy --app aegis-trader
```

**Test 4.2 — T212 API unreachable (simulated)**

Open a shell into the running machine and block DNS:
```bash
fly ssh console --app aegis-trader
# Inside the machine:
echo "127.0.0.1 demo.trading212.com" >> /etc/hosts
exit
```

Within 60 s:
- ✅ Expected: Shield logs `T212 poll failed — retrying` (does NOT crash)
- ✅ Expected: Telegram alert after N consecutive failures
- ✅ Expected: machine continues running

Restore (restart clears the /etc/hosts override):
```bash
fly machines restart <MACHINE_ID> --app aegis-trader
```

**Test 4.3 — Machine crash + auto-restart**

```bash
fly machine stop <MACHINE_ID> --app aegis-trader
sleep 10
fly machines list --app aegis-trader
```

- ✅ Expected: machine restarts automatically (restart policy: `always`)
- ✅ Expected: Telegram receives `🚀 Aegis Trader started` again
- ✅ Expected: resting orders and DB state intact (volume survives restart)

---

### Day 4 — Screener Unhappy Paths

**Test 5.1 — No candidates day**
- On any run where screener returns nothing:
- ✅ Expected: `📭 Daily screen: no candidates today.` in Telegram

**Test 5.2 — Ticker already has resting orders**
- Approve a ticker (e.g. AAPL with T2/T3 resting)
- Wait for next screener run where AAPL appears again
- ✅ Expected: `⏭ Screener skipped ['AAPL'] — resting limit orders already exist.`

**Test 5.3 — Research failure (invalid ticker)**
- Send `/research INVALIDTICKER999`
- ✅ Expected: `⚠️ Research failed` message, NOT a crash

---

### Day 4–5 — VaR Gate

**Test 6.1 — VaR gate blocks over-concentration**
- Approve enough positions that portfolio is near the VaR limit
- Try to approve one more high-risk ticker
- ✅ Expected: `🚫 VaR gate blocked` message explaining portfolio-level risk
- ✅ Expected: no orders placed

---

### Day 5–7 — Operational Hygiene

**Test 7.1 — DB backup (manual)**

```bash
# From your local machine — downloads the live DB via SFTP
fly sftp get --app aegis-trader /app/data/aegis_trades.db ./aegis_$(date +%Y%m%d).db
```

**Test 7.2 — Fly Volume snapshot (automated backup)**

Fly.io takes daily snapshots of volumes automatically. Verify:
```bash
fly volumes list --app aegis-trader
fly volumes snapshots <VOLUME_ID> --app aegis-trader
```
- ✅ Expected: at least 1 snapshot listed

**Test 7.3 — Log access**

```bash
# Live tail
fly logs --app aegis-trader

# Shield-only
fly logs --app aegis-trader | grep shield
```

**Test 7.4 — Hot config change**

```bash
# Edit config.yaml locally (e.g. change max_results: 5)
fly deploy --app aegis-trader
```

- ✅ Expected: redeploy in ~2 min, Telegram confirms new startup
- ✅ Expected: volume data preserved, DB intact

---

## Part 4 — Go-Live Checklist (end of Week 1)

Complete **all** items before switching to `T212_ENV=live`:

- [ ] Machine ran 7 days without unexpected stop
- [ ] Shield polling confirmed every day (`/status` returns fresh timestamp)
- [ ] At least 1 full trade cycle: screener → research → approve → T2/T3 resting → cancel
- [ ] Shield drawdown trigger tested and verified (Test 4.1)
- [ ] Machine auto-restart tested (Test 4.3)
- [ ] T212 API failure handled gracefully (Test 4.2)
- [ ] VaR gate tested (Test 6.1)
- [ ] DB backup via `fly sftp get` confirmed  
- [ ] Volume snapshot visible in `fly volumes snapshots`
- [ ] `daily_max_loss_pct` confirmed at desired live value in `config.yaml`
- [ ] Position sizing (`position_size_pct`, `position_size_max`) confirmed

**Switch to live:**

```bash
fly secrets set --app aegis-trader \
  T212_API_KEY="<LIVE_API_KEY>" \
  T212_ENV="live"
```

> Updating a secret triggers an automatic machine restart — no redeploy needed.

Telegram will confirm: `🚀 Aegis Trader started (LIVE mode)`

---

## Part 5 — Day-to-Day Operations Reference

| Task | Command |
|---|---|
| Live logs | `fly logs --app aegis-trader` |
| Machine status | `fly machines list --app aegis-trader` |
| Restart machine | `fly machines restart <ID> --app aegis-trader` |
| Open shell | `fly ssh console --app aegis-trader` |
| Deploy update | `fly deploy --app aegis-trader` |
| Update a secret | `fly secrets set --app aegis-trader KEY="value"` |
| Download DB | `fly sftp get --app aegis-trader /app/data/aegis_trades.db ./aegis_$(date +%Y%m%d).db` |
| Volume snapshots | `fly volumes snapshots <VOL_ID> --app aegis-trader` |
| Scale up VM | `fly machine update <ID> --vm-memory 2048 --app aegis-trader` |
| Shield + drawdown | `/status` in Telegram |
| Open positions | `/portfolio` in Telegram |
| Resting orders | `/orders` in Telegram |
| P&L tracking | `/pnl` in Telegram |
| Cancel orders | `/cancel TICKER` in Telegram |
| Trigger research | `/research TICKER` in Telegram |

