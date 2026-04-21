# Aegis Trader — Manual Test Runbook

**Purpose:** Step-by-step execution guide for all manual and E2E tests in the TEST_PLAN.  
**Audience:** You (the operator) running Aegis Trader against the T212 demo account with Telegram.  
**Prerequisites:** All automated tests passing (`pytest tests/ -v`). `.env` fully configured.

---

## Before You Start

```bash
# 1. Confirm you are in demo mode
grep T212_ENV .env   # must show T212_ENV=demo

# 2. Start the system
python main.py

# 3. Watch the boot log — you should see these lines within 10 s:
#    Database ready
#    T212 client ready (env=demo)
#    Shield ready (max drawdown 10%)
#    Brain ready (provider=deepseek)
#    Executor ready
#    Telegram bot ready
#    Scheduler ready (screener at 13:00 UTC, Mon–Fri)
#    Aegis Trader ready — waiting for events

# 4. Open your Telegram chat with the bot
```

---

## Section A — Boot & Config

### TC-001 | Clean boot with valid `.env` + `config.yaml` | Priority: M

**Steps:**
1. Run `python main.py` in the terminal
2. Observe logs for 10 seconds

**Expected:**
- All 8 init steps logged at `INFO` level
- Zero `ERROR` lines in the first 10 seconds
- Bot becomes responsive (try `/start`)

**Record result:** Update STATUS in TEST_PLAN.md — `✅` if all init steps appear, `❌` if any ERROR present.

---

## Section D — Screener

### TC-047 | Full screener run completes in < 15 min | Priority: S

**Steps:**
```bash
# From the project root (venv must be active)
source .venv/bin/activate
time python -c "
from aegis.screener import PositionScreener
screener = PositionScreener()
results = screener.run()
print(f'Candidates: {len(results)}')
for c in results:
    print(f'  {c.ticker}  relVol={c.relative_volume:.2f}  dropFromHigh={c.drop_from_high_pct:.1%}')
"
```

**Expected:**
- Completes within 15 minutes (typically 3–8 min on first run, faster cached)
- Prints 0–5 candidate tickers
- No unhandled exception

**Record result:** Note elapsed time and candidate count in TEST_PLAN.md TC-047 Notes column.

---

## Section F — Telegram Gate

> For all Telegram tests: open the bot in your personal Telegram, run as the authorised user.

### TC-081 | `/start` returns welcome message | Priority: M

**Steps:**
1. Send `/start` in the bot chat

**Expected:**
- Bot responds within 3 seconds
- Message contains welcome text and a list of commands (`/research`, `/status`, `/portfolio`, `/pnl`, `/cancel`)

---

### TC-082 | `/status` shows drawdown %, market open/closed | Priority: M

**Steps:**
1. Send `/status` in the bot chat

**Expected:**
- Response shows current drawdown as a percentage (e.g. `Drawdown: 0.00%`)
- Shows `Market: OPEN` or `Market: CLOSED` matching actual UTC time
- Shield poll time shown (last T212 check timestamp)
- Responds within 5 seconds

---

### TC-083 | `/portfolio` shows T212 positions with P&L | Priority: M

**Steps:**
1. Ensure at least one open position exists on the T212 demo account (or check with empty portfolio)
2. Send `/portfolio` in the bot chat

**Expected:**
- Bot responds with a list of positions, each showing: ticker, quantity, market value, unrealised P&L in EUR
- If portfolio is empty: message says "No open positions"
- Responds within 10 seconds (T212 API call may be slow)

---

### TC-084 | `/pnl` shows cumulative P&L toward 50% target | Priority: S

**Steps:**
1. Send `/pnl` in the bot chat

**Expected:**
- Response shows: total number of closed trades, total realised P&L (EUR), percentage progress toward 50% annual target
- If no closed trades: shows `€0.00` and `0%`

---

### TC-085 | `/research AAPL` sends proposal card with 3 inline buttons | Priority: M

**Steps:**
1. Send `/research AAPL` in the bot chat
2. Wait for the LLM pipeline to complete (3–10 minutes)

**Expected:**
- Proposal card message appears with:
  - Signal (BUY / HOLD / SELL etc.)
  - Bull score / Bear score
  - Entry plan (T1/T2/T3 prices and quantities)
  - Exit targets (+25% and +55%)
- Three inline buttons present: `[✅ Approve]`, `[📄 Full Thesis]`, `[❌ Cancel]`
- Message is under 4 096 characters OR is split into multiple messages

**⚠️ Note:** If VaR would be breached by this position, `[✅ Approve]` is hidden — this is correct behaviour (TC-103).

---

### TC-086 | `[📄 Full Thesis]` button returns full markdown | Priority: M

**Steps:**
1. After TC-085 completes, tap `[📄 Full Thesis]`

**Expected:**
- Full thesis markdown is sent (may arrive as multiple messages if > 4 096 chars)
- Contains Bull Case, Bear Case, Investment Plan, Risk Discussion, Final Decision sections
- Responds within 3 seconds (already cached)

---

### TC-087 | `[❌ Cancel]` button dismisses without placing orders | Priority: M

**Steps:**
1. After TC-085 completes, tap `[❌ Cancel]`
2. Open T212 demo web/app, check Orders tab

**Expected:**
- Bot message is updated to show "❌ Dismissed"
- Zero new orders appear in T212 demo Orders tab
- `/portfolio` still shows no new position

---

### TC-088 | `/research INVALID_TICKER_XYZ` → Insufficient Data | Priority: M

**Steps:**
1. Send `/research INVALID_TICKER_XYZ_99` in the bot chat
2. Wait for pipeline (may return faster on failure)

**Expected:**
- Bot sends a proposal/error message
- Signal is clearly indicating failure (HOLD with "Insufficient Data" note, or explicit error text)
- **No `[✅ Approve]` button is shown** (cannot approve a failed research)
- No exception trace visible to user

---

## Section J — End-to-End Flows

### TC-200 | Boot → `/status` → accurate market state | Priority: M ⭐

**Steps:**
1. Start `python main.py`
2. Immediately send `/status`
3. Compare "Market: OPEN / CLOSED" to the current UTC time

**Expected:**
- If current UTC time is 08:00–21:00 on a weekday (non-holiday): "Market: OPEN"  
- If outside that window or weekend/holiday: "Market: CLOSED"
- Drawdown shows 0.00% at boot (no data yet)

---

### TC-201 | Scheduled screener fires at config time → Telegram message | Priority: M

**Steps:**
1. Edit `config.yaml`: change `screener.run_time_utc` to 2 minutes from now (e.g. if it's 13:57 UTC, set `"13:59"`)
2. Restart `python main.py`
3. Wait for the trigger time

**Expected:**
- At the scheduled time, bot sends a screener result message (either "No candidates today" or a list of tickers with proposals)
- Log shows `⏰ Screener job triggered`

**Restore:** Change `run_time_utc` back to `"13:00"` after the test.

---

### TC-202 | `/research AAPL` → `[✅ Approve]` → 3 orders in T212 demo | Priority: M ⭐ KEY

**Steps:**
1. Verify market is open (08:00–21:00 UTC, non-holiday weekday)
2. Send `/research AAPL`
3. Wait for proposal card (3–10 min)
4. Review the entry plan prices and quantities
5. Tap `[✅ Approve]`

**Expected within 10 seconds of approval:**
- Bot sends confirmation: "✅ Entry executed for AAPL — 3 tranches placed"
- T212 demo Orders tab shows exactly 3 new orders: 1 market order (T1) + 2 limit orders (T2 at support, T3 at breakout)
- Database row count: `sqlite3 data/aegis_trades.db "SELECT COUNT(*) FROM trades WHERE ticker='AAPL'"`  → returns `3`

**Cleanup:** Cancel the test orders via `/cancel AAPL` or from the T212 app.

---

### TC-203 | T1 fills → exit orders appear automatically in T212 | Priority: M ⭐ KEY

**Context:** After TC-202, the T1 market order should have filled immediately (market order).

**Steps:**
1. After TC-202 approval, check T212 demo portfolio: AAPL position should show a filled T1 buy
2. The bot should have automatically placed 2 exit limit sell orders
3. Check T212 Orders tab for sell limit orders at the +25% and +55% targets

> **Note:** The automatic exit order placement happens in `place_exit_orders()` which is called from the Telegram approve handler. If T1 fills immediately (market order), exits are placed in the same execution flow.

**Expected:**
- T212 Orders tab shows 2 sell limit orders:
  - Exit 1: −50% of T1 quantity at T1_price × 1.25
  - Exit 2: −50% of T1 quantity at T1_price × 1.55
- Both orders visible in `sqlite3 data/aegis_trades.db "SELECT * FROM trades WHERE ticker='AAPL' AND direction='sell'"`

**Cleanup:** `/cancel AAPL` to remove all pending orders.

---

### TC-204 | Simulate 10% drawdown → Shield triggers → orders cancelled | Priority: M ⭐ KEY

**Purpose:** Verify the circuit breaker works end-to-end before going live.

**Steps:**
1. Note current account value from `/status` (e.g. €10,000.00)
2. Calculate trigger value: `account_value × 0.90` (e.g. €9,000.00)
3. In a second terminal, patch the Shield's internal SOD value by directly editing `aegis/shield.py` temporarily — or use the following debug approach:

```python
# debug_shield.py — run while main.py is running
# Inject an artificially high start-of-day value to force drawdown trigger
import asyncio
import httpx

async def main():
    # Fetch the real account value
    import os
    from dotenv import load_dotenv
    load_dotenv()
    from aegis.t212_client import T212Client
    client = T212Client(os.environ["T212_API_KEY"], "", env="demo")
    summary = await client.get_account_summary()
    total = summary["totalValue"]
    print(f"Current account value: €{total:.2f}")
    print(f"A 10% drawdown trigger would fire at: €{total * 0.90:.2f}")
    await client.close()

asyncio.run(main())
```

4. Alternatively, manually set `_start_of_day_value` in the running process via a debug hook, or reduce `daily_max_loss_pct` in `config.yaml` to `0.001` (0.1%) and restart — even a tiny market move triggers it.

**Simplified approach (recommended for testing):**
1. Edit `config.yaml`: set `shield.daily_max_loss_pct: 0.001`
2. Restart `python main.py`
3. Within the first 30-second poll cycle, the Shield should detect that the current account value is slightly below the start-of-day value (due to T212 spread/fees) and trigger the halt

**Expected:**
- Telegram receives a 🚨 **CIRCUIT BREAKER** alert message within 60 seconds
- T212 demo Orders tab shows 0 open orders (all cancelled)
- Log shows `HALT: daily loss limit reached — cancelling all open orders`

**Restore:** Set `shield.daily_max_loss_pct: 0.10` in `config.yaml` and restart.

---

### TC-205 | `SIGTERM` → clean shutdown, no zombie tasks | Priority: M

**Steps:**
1. Start `python main.py`
2. Wait for full boot (the "ready" log line)
3. Press `Ctrl+C` (or `kill -TERM <pid>`)
4. Observe shutdown logs

**Expected:**
- Log shows `Shutdown signal received`
- All tasks cancel gracefully
- **No** `Task was destroyed but it is pending` warnings in output
- Process exits with code 0 within 5 seconds

---

### TC-206 | Restart → DB state preserved | Priority: M

**Steps:**
1. Run TC-202: `/research AAPL` → Approve → 3 orders placed
2. Stop `main.py` (`Ctrl+C`)
3. Restart `python main.py`
4. Send `/pnl`

**Expected:**
- `/pnl` shows the 3 AAPL trades from the previous session
- `sqlite3 data/aegis_trades.db "SELECT COUNT(*) FROM trades"` returns same count as before restart

**Cleanup:** `/cancel AAPL`

---

### TC-207 | Holiday: screener skips + Shield blocks on a known holiday | Priority: S

**Schedule this test for Good Friday or the next public holiday.**

**Steps:**
1. On a known exchange holiday (Good Friday, Christmas, etc.) start `python main.py`
2. Check `/status`
3. Try `/research AAPL` → Approve

**Expected:**
- `/status` shows `Market: CLOSED (holiday)`
- On approval attempt: bot replies "Market is currently closed — order rejected by Shield"
- Screener job at 13:00 UTC logs `Screener: all markets closed today — skipping`

---

### TC-208 | Duplicate `[✅ Approve]` is idempotent | Priority: M

**Steps:**
1. Run `/research AAPL` → get proposal card
2. Tap `[✅ Approve]` (first press)
3. Immediately tap `[✅ Approve]` again (within 5 seconds, before the button updates)

**Expected:**
- T212 demo shows exactly **3 orders** (not 6)
- Second approve either: shows "Already approved" message, or ignores the duplicate
- The `_pending` cache in the bot is cleared after first approval

**Cleanup:** `/cancel AAPL`

---

### TC-209 | Two candidates approved → both tracked in DB | Priority: S

**Steps:**
1. `/research AAPL` → Wait → `[✅ Approve]`
2. `/research MSFT` → Wait → `[✅ Approve]`
3. `sqlite3 data/aegis_trades.db "SELECT ticker, COUNT(*) FROM trades GROUP BY ticker"`

**Expected:**
- Database shows:
  ```
  AAPL|3
  MSFT|3
  ```
- T212 demo Orders shows 6 total orders across both tickers

**Cleanup:** `/cancel AAPL` then `/cancel MSFT`

---

## Recording Results

After completing each manual test, open `documents/TEST_PLAN.md` and update the Status column:

| Symbol | Meaning |
|--------|---------|
| `✅` | Test passed — acceptance criteria met |
| `❌` | Failed — note the failure in Notes column |
| `⚠️` | Partial pass — note what worked and what didn't |

Update the `documents/TEST_PLAN.md` summary table counters once all manual tests are run.

---

## Final Pre-Live Checklist

Before switching `T212_ENV=live`:

- [ ] TC-001 ✅ — Clean boot
- [ ] TC-082 ✅ — `/status` accurate
- [ ] TC-083 ✅ — `/portfolio` working
- [ ] TC-085 ✅ — Proposal card with 3 buttons
- [ ] TC-087 ✅ — Cancel dismisses cleanly  
- [ ] TC-088 ✅ — Invalid ticker handled gracefully
- [ ] TC-200 ✅ — Boot + status accurate
- [ ] **TC-202 ✅ — Full trade flow end-to-end on demo** ⭐
- [ ] **TC-203 ✅ — Exit orders placed after T1 fill** ⭐
- [ ] **TC-204 ✅ — Circuit breaker halts + cancels on demo** ⭐
- [ ] TC-205 ✅ — Clean shutdown
- [ ] TC-206 ✅ — DB persists across restarts
- [ ] TC-208 ✅ — Duplicate approve idempotent

All checkboxes ticked = **READY FOR LIVE**.
