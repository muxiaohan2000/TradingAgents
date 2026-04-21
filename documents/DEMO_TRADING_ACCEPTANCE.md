# Aegis Trader — Demo Trading Acceptance Criteria

> **Purpose:** Define every criterion that must be satisfied on the Trading 212 **demo** environment before `T212_ENV` is switched to `live`. Combines system reliability tests, trade lifecycle validation, performance measurement (mirroring the backtest report format), and an OpenSpace A/B evaluation framework.
>
> **Period:** Minimum 2 weeks on demo — Week 1 (OpenSpace off), Week 2 (OpenSpace on).
>
> **Verdict gate:** Every **[BLOCKER]** criterion must be ✅ before go-live. **[QUALITY]** items are tracked but not blockers.

---

## How to Use This Document

1. Work through each section in order — earlier sections gate later ones.
2. Update the **Status** and **Notes** columns as tests are performed.
3. Performance metrics in Section 5 & 6 are computed from the DB at end of each week using the query templates provided.
4. Final go/no-go decision is in Section 7.

**Legend:** ✅ Pass · ❌ Fail · ⬜ Not yet run · ⚠️ Partial

---

## Section 1 — System Reliability (Week 1, Days 1–2)

### 1.1 Machine Uptime

| Criterion | Gate | How to verify | Status | Notes |
|-----------|------|---------------|--------|-------|
| Machine stays `started` for 24 h | **[BLOCKER]** | `fly machines list --app aegis-trader` → STATE=started, uptime ≥ 24 h | ⬜ | |
| Machine stays `started` for 7 days | **[BLOCKER]** | Same check on Day 7 | ⬜ | |
| Auto-restart after forced stop | **[BLOCKER]** | `fly machines stop <ID>` → wait 60 s → verify machine restarted automatically; Telegram receives `🚀 Aegis Trader started` | ⬜ | |
| DB and price cache survive restart | **[BLOCKER]** | After restart: `fly ssh console` → `ls /app/data/` → `aegis_trades.db` and `*.parquet` files present | ⬜ | |

### 1.2 Shield Polling

| Criterion | Gate | How to verify | Status | Notes |
|-----------|------|---------------|--------|-------|
| `/status` returns fresh NLV and drawdown % | **[BLOCKER]** | Send `/status` in Telegram; reply contains numeric % and timestamp < 60 s ago | ⬜ | |
| Start-of-day NLV recorded at market open | **[BLOCKER]** | `fly logs --app aegis-trader \| grep "Start-of-day value"` at ~08:01 UTC | ⬜ | |
| Drawdown calc correct (manual check) | **[BLOCKER]** | Compare `/status` drawdown % against `(SOD - current) / SOD` using T212 demo app values | ⬜ | |
| Midnight heartbeat sent to Telegram | **[QUALITY]** | `🟢 Aegis Trader alive` message arrives between 00:00–00:05 UTC | ⬜ | |

### 1.3 Shield Circuit Breaker (Simulated)

| Criterion | Gate | How to verify | Status | Notes |
|-----------|------|---------------|--------|-------|
| Drawdown alert fires at threshold | **[BLOCKER]** | Set `daily_max_loss_pct: 0.0001` in `config.yaml`, `fly deploy`; within 30 s: Telegram `🛑 SHIELD TRIGGERED` | ⬜ | |
| All open orders cancelled on haltt | **[BLOCKER]** | After trigger: T212 demo app shows no resting orders | ⬜ | |
| No new orders accepted while halted | **[BLOCKER]** | Send `/research AAPL` → `[✅ Approve]` → confirm order rejected with halt message | ⬜ | |
| Halt resets next trading day | **[BLOCKER]** | Restore config, redeploy; next morning `/status` shows `triggered=False` | ⬜ | |

### 1.4 T212 API Resilience

| Criterion | Gate | How to verify | Status | Notes |
|-----------|------|---------------|--------|-------|
| T212 API failure does not crash the app | **[BLOCKER]** | SSH in; add `127.0.0.1 demo.trading212.com` to `/etc/hosts`; wait 60 s; confirm machine still running and logs show retry messages, not panic | ⬜ | |
| Telegram alert after N consecutive failures | **[QUALITY]** | Same test; wait for alert in Telegram | ⬜ | |

---

## Section 2 — Screener (Week 1, Day 1)

| Criterion | Gate | How to verify | Status | Notes |
|-----------|------|---------------|--------|-------|
| Screener fires at 06:00 UTC on weekday | **[BLOCKER]** | Wait for 06:00 UTC (Mon–Fri); logs show `⏰ Screener job triggered` | ⬜ | |
| Screener does NOT fire on weekend | **[BLOCKER]** | Check logs over a weekend; no screener trigger lines | ⬜ | |
| Screener produces candidates OR empty message | **[BLOCKER]** | Telegram receives either candidate proposals or `📭 Daily screen: no candidates today` | ⬜ | |
| Candidates have ticker, drop%, relVol, score | **[QUALITY]** | Inspect proposal card fields | ⬜ | |
| Screener skips ticker with resting orders | **[BLOCKER]** | Approve a ticker; wait for next screener run; Telegram shows `⏭ Screener skipped [TICKER]` | ⬜ | |
| Full run completes in < 15 min | **[QUALITY]** | `fly logs \| grep "Screener job triggered"` → find next `Screener found` line; measure gap | ⬜ | |

---

## Section 3 — Trade Lifecycle (Week 1, Days 1–3)

### 3.1 Research & Proposal

| Criterion | Gate | How to verify | Status | Notes |
|-----------|------|---------------|--------|-------|
| `/research AAPL` returns proposal card with 3 buttons | **[BLOCKER]** | `[✅ Approve]`, `[📄 Full Thesis]`, `[❌ Cancel]` all present | ⬜ | |
| Full thesis viewable via button | **[BLOCKER]** | Tap `[📄 Full Thesis]`; markdown thesis received; length ≤ 4096 chars or split into chunks | ⬜ | |
| `/research INVALID999` returns Insufficient Data | **[BLOCKER]** | Bot responds with error message; no `[✅ Approve]` button | ⬜ | |
| Cancel dismisses without placing orders | **[BLOCKER]** | Tap `[❌ Cancel]`; T212 demo shows no new orders | ⬜ | |
| Rationale saved to DB | **[BLOCKER]** | After research: `SELECT ticker, bull_score, bear_score FROM rationales ORDER BY id DESC LIMIT 1` returns a row | ⬜ | |

### 3.2 Entry Execution

| Criterion | Gate | How to verify | Status | Notes |
|-----------|------|---------------|--------|-------|
| T1 market order fills immediately in T212 demo | **[BLOCKER]** | T212 demo app shows filled market buy; DB `trades` row for tranche=1 at status=filled | ⬜ | |
| T2 limit order resting in T212 demo | **[BLOCKER]** | T212 demo app shows resting limit at expected price; DB row for tranche=2 at status=pending | ⬜ | |
| T3 limit order resting in T212 demo | **[BLOCKER]** | Same for tranche=3 | ⬜ | |
| `/orders` shows T2/T3 resting orders | **[BLOCKER]** | Telegram reply lists ticker, price, status for both resting orders | ⬜ | |
| `/portfolio` shows open position with P&L | **[BLOCKER]** | Position appears with market value and unrealised P&L | ⬜ | |
| Fill notification received in Telegram | **[BLOCKER]** | When a limit order fills: Telegram `🟢 Order filled` message arrives within order_monitor_interval | ⬜ | |

### 3.3 Exit Execution

| Criterion | Gate | How to verify | Status | Notes |
|-----------|------|---------------|--------|-------|
| Exit limit orders placed at +25% and +55% | **[BLOCKER]** | After T1 fill: two sell limit orders visible in T212 demo at correct prices | ⬜ | |
| `/cancel TICKER` cancels all resting orders | **[BLOCKER]** | T212 demo app shows all orders cancelled; DB rows updated to cancelled | ⬜ | |

### 3.4 VaR Gate

| Criterion | Gate | How to verify | Status | Notes |
|-----------|------|---------------|--------|-------|
| VaR shown in proposal card | **[QUALITY]** | Proposal card contains "1-day VaR" line with % value | ⬜ | |
| VaR breach blocks approval | **[BLOCKER]** | Approve trades until portfolio is near the VaR limit; next proposal shows `🚫 VaR gate` instead of `[✅ Approve]` | ⬜ | |

### 3.5 Swap Proposal (when applicable)

| Criterion | Gate | How to verify | Status | Notes |
|-----------|------|---------------|--------|-------|
| Swap card appears when portfolio has profit ≥ 6% | **[QUALITY]** | Research a new ticker when an open position has ≥ 6% unrealised gain; proposal includes swap suggestion | ⬜ | |
| `[Approve Swap]` executes sell + buy correctly | **[QUALITY]** | T212 demo shows sell of existing + new buy; DB records both legs | ⬜ | |

---

## Section 4 — Portfolio Commands

| Command | Criterion | Gate | Status |
|---------|-----------|------|--------|
| `/status` | Drawdown %, market open/closed, NLV, poll timestamp | **[BLOCKER]** | ⬜ |
| `/portfolio` | Table: ticker, qty, entry price, market value, unrealised P&L | **[BLOCKER]** | ⬜ |
| `/orders` | List: resting T2/T3 orders with ticker, side, price, status | **[BLOCKER]** | ⬜ |
| `/pnl` | Realised + unrealised P&L; progress toward 50% annual target | **[QUALITY]** | ⬜ |
| `/cancel TICKER` | Cancels all orders for ticker; DB updated | **[BLOCKER]** | ⬜ |
| `/research TICKER` | Full research cycle end-to-end | **[BLOCKER]** | ⬜ |

---

## Section 5 — Performance Metrics (compute at end of each week)

These mirror the backtest report format. Pull the DB and run the queries below.

```bash
# Download DB from Fly.io
fly sftp get --app aegis-trader /app/data/aegis_trades.db ./demo_$(date +%Y%m%d).db
```

### 5.1 Trade Summary

```sql
-- All trades this period
SELECT ticker, direction, tranche, status, quantity, price, approved_at, executed_at
FROM trades
ORDER BY approved_at;

-- Fill rate (what % of placed orders actually filled)
SELECT
    status,
    COUNT(*) AS count,
    ROUND(100.0 * COUNT(*) / SUM(COUNT(*)) OVER (), 1) AS pct
FROM trades
GROUP BY status;
```

**Target:** Fill rate for T1 market orders = 100%. T2/T3 limit fill rate tracked over time.

### 5.2 Research Quality

```sql
-- Bull/bear conviction per thesis
SELECT ticker, bull_score, bear_score,
       (bull_score - bear_score) AS conviction,
       openspace_enabled,
       created_at
FROM rationales
ORDER BY created_at;

-- Average conviction by OpenSpace on/off (Section 6)
SELECT openspace_enabled,
       COUNT(*) AS theses,
       ROUND(AVG(bull_score), 2) AS avg_bull,
       ROUND(AVG(bear_score), 2) AS avg_bear,
       ROUND(AVG(bull_score - bear_score), 2) AS avg_conviction
FROM rationales
GROUP BY openspace_enabled;
```

**Target:** Avg conviction (bull − bear) ≥ 2.0 on approved trades.

### 5.3 Portfolio Snapshots — Drawdown & NLV Curve

```sql
-- Daily NLV progression
SELECT DATE(recorded_at) AS date,
       ROUND(AVG(net_liquidation), 2) AS avg_nlv,
       ROUND(MAX(drawdown_pct) * 100, 2) AS max_drawdown_pct
FROM portfolio_snapshots
GROUP BY DATE(recorded_at)
ORDER BY date;
```

**Record in the weekly report table (below):**

| Week | Start NLV | End NLV | P&L% | Max Intraday Drawdown | Sharpe (est.) | Trades Placed | Trades Filled |
|------|-----------|---------|------|-----------------------|---------------|---------------|---------------|
| Week 1 (OpenSpace off) | | | | | | | |
| Week 2 (OpenSpace on) | | | | | | | |

**Sharpe estimate** (annualised, assuming 252 trading days):
$$\text{Sharpe} = \frac{\bar{r}_{\text{daily}} - r_f / 252}{\sigma_{\text{daily}}} \times \sqrt{252}$$

Use `daily_pnl` from `portfolio_snapshots` divided by prior NLV for daily returns.

### 5.4 Per-Trade P&L (when exits fill)

```sql
-- Match entry T1 fills with exit fills by ticker
SELECT e.ticker,
       e.price AS entry_price,
       x.price AS exit_price,
       ROUND((x.price - e.price) / e.price * 100, 2) AS return_pct,
       e.executed_at AS entry_date,
       x.executed_at AS exit_date
FROM trades e
JOIN trades x ON e.ticker = x.ticker
WHERE e.direction = 'buy' AND e.status = 'filled' AND e.tranche = 1
  AND x.direction = 'sell' AND x.status = 'filled'
ORDER BY e.executed_at;
```

**Targets to track (against backtest benchmarks):**
| Metric | Backtest (Aug 2025 cohort, 6m) | Demo target |
|--------|-------------------------------|-------------|
| Portfolio P&L | +40.2% (score-weighted) | Directionally positive |
| Sharpe ratio | 3.16 | ≥ 1.0 |
| Win rate | — | ≥ 50% |
| Avg return on winners | — | ≥ +20% |
| Avg loss on losers | — | ≤ −15% |

> Note: Demo period is 2 weeks, not 6 months. Return targets are qualitative direction checks only. Sharpe and win rate are the key signal-quality indicators.

---

## Section 6 — OpenSpace A/B Evaluation

**Protocol:**
- Week 1: `openspace.enabled: false` — baseline
- Week 2: set `openspace.enabled: true` in `config.yaml`, `fly deploy` — treatment

### 6.1 Primary Metrics

| Metric | Week 1 (baseline) | Week 2 (OpenSpace) | Δ | Verdict |
|--------|-------------------|--------------------|---|---------|
| Avg thesis conviction (bull − bear) | | | | |
| Avg bull_score on approved trades | | | | |
| Avg bear_score on approved trades | | | | |
| Theses generated | | | | |
| Theses approved (%) | | | | |
| Research time (brain.py log: ms) | | | | |

### 6.2 Secondary Metrics (if trades fill within 2 weeks)

| Metric | Week 1 | Week 2 | Δ |
|--------|--------|--------|---|
| Win rate on approved trades | | | |
| Avg return on filled exits | | | |

### 6.3 OpenSpace Decision Criteria

| Condition | Decision |
|-----------|----------|
| Week 2 avg conviction ≥ Week 1 avg conviction + 1.0 AND no degradation in research time beyond 2× | ✅ Keep OpenSpace enabled in production |
| Week 2 avg conviction < Week 1 OR research time > 3× baseline | ❌ Set `openspace.enabled: false`, do not deploy to live |
| Insufficient data (< 5 theses per week) | ⏳ Extend demo period by 1 week before deciding |

### 6.4 Token efficiency (optional — requires DeepSeek billing check)

| Period | Theses generated | Approx. API cost ($) | Cost per thesis ($) |
|--------|-----------------|----------------------|---------------------|
| Week 1 | | | |
| Week 2 | | | |

---

## Section 7 — Go-Live Checklist & Verdict

All **[BLOCKER]** items in Sections 1–4 must be ✅ before proceeding.

### System Blockers

- [ ] Machine ran 7 days without unexpected stop (1.1)
- [ ] Shield circuit breaker triggered and recovered correctly (1.3)
- [ ] T212 API failure handled gracefully, no crash (1.4)
- [ ] Screener fires Mon–Fri at 06:00 UTC, silent on weekends (2)
- [ ] Full trade lifecycle completed: screener → thesis → approve → T1 fill → T2/T3 resting → exit orders placed (3.1–3.3)
- [ ] `/cancel TICKER` cancels all orders in T212 and DB (3.3)
- [ ] VaR gate blocked a trade when appropriate (3.4)
- [ ] DB backup via `fly sftp get` confirmed (volume snapshot also visible)

### Performance Blockers

- [ ] Portfolio P&L is not deeply negative (> −15% over 2 weeks would indicate a systematic execution bug)
- [ ] No order was placed without Telegram approval
- [ ] No order was placed outside market hours (08:00–21:00 UTC)

### OpenSpace Decision

- [ ] OpenSpace A/B evaluation completed (Section 6)
- [ ] Decision recorded: **Keep / Disable**

### Config Verification Before Live

- [ ] `daily_max_loss_pct` confirmed at intended live value (e.g. `0.10`)
- [ ] `position_size_pct` and `position_size_max` confirmed in EUR for live account
- [ ] `T212_ENV=demo` is the only remaining change to flip

### Switch to Live

```bash
fly secrets set --app aegis-trader \
  T212_API_KEY="<live_api_key>" \
  T212_ENV="live"
# Machine auto-restarts. Telegram confirms: 🚀 Aegis Trader started (LIVE mode)
```

---

## Section 8 — Weekly Report Template

Fill this in at the end of each week. Mirrors the backtest report format.

```
# Aegis Demo Report — Week N (OpenSpace: ON/OFF)
Date range: YYYY-MM-DD → YYYY-MM-DD

## Portfolio Summary
| Metric | Value |
|--------|-------|
| Start NLV | € |
| End NLV | € |
| P&L (€) | |
| P&L (%) | |
| Max Intraday Drawdown | % |
| Sharpe (2-week, annualised) | |

## Trade Activity
| Metric | Value |
|--------|-------|
| Screener runs | |
| Candidates proposed | |
| Approved | |
| Cancelled | |
| VaR blocks | |
| T1 fills | |
| T2/T3 fills | |

## Research Quality
| Metric | Value |
|--------|-------|
| Theses generated | |
| Avg bull_score | |
| Avg bear_score | |
| Avg conviction (bull − bear) | |
| OpenSpace enabled | Yes / No |

## Open Positions (end of week)
| Ticker | Entry | Current | Unrealised P&L | Tranche | Status |
|--------|-------|---------|----------------|---------|--------|

## Issues Found
(list any bugs, unexpected behaviours, or failed test criteria)

## Go-Live Recommendation
[ ] Proceed to live | [ ] Extend demo | [ ] Investigate issues first
```

---

*Document created: 2026-04-21. Update Status column in-place as tests are run.*
