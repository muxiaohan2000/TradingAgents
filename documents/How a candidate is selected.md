
# "Drop & Pop" Scouting — How Candidates Are Selected

## Universe (~8,000–9,500 tickers)

- **US:** All SEC EDGAR-registered tickers, pre-filtered to remove warrants (`W`), units (`U`), rights (`R`), and double-suffix variants (`WS`, `WT`, `WI`, `WW`)
- **EU:** ~320 tickers from CAC40, DAX, FTSE100, AEX, IBEX35, FTSEMIB, SMI via Wikipedia
- EU tickers are interleaved evenly into the US list so they spread across download chunks
- Universe cached for 7 days in `universe_tickers.json`

---

## Stage 1 — The Drop Filter (Daily 1y Data, Delta-Cached)

- Uses a **persistent local cache** (`data/daily_ohlcv_cache.parquet`) of daily OHLCV data.
- **Delta update rule:** On each run, only the missing days since the last cached date are downloaded. New tickers get a full 1y fetch. This slashes API calls to near-zero on subsequent runs.
- **Condition:**

  $$
  0.15 \leq \frac{P^{high}_{52w} - P_0}{P^{high}_{52w}} \leq 0.40
  $$

  where $P^{high}_{52w}$ is the 52-week high and $P_0$ is the current closing price, both computed from daily data for maximum precision.

- Survivors are tickers sitting **15–40% below their 52-week high** — in the "recovery zone."
- **Typical survivors:** 200–600 tickers from 8,000+.

---

## Stage 2 — The Pop Filter (Daily 3mo Data, Survivors Only)

- Downloads daily OHLCV for Stage-1 survivors only.
- **Four conditions — SMA trend is mandatory; volume checks are forgiving on bad data:**

| Gate    | Check              | Condition                                                      |
|---------|--------------------|---------------------------------------------------------------|
| 2c      | Recovery uptrend   | Current price > 20-day SMA                                    |
| 2c      | SMA slope          | 20-day SMA today > 20-day SMA 5 days ago (slope > 0)          |
| 2a      | Absolute volume floor | 20-day avg volume ≥ 100,000 shares                         |
| 2b      | Relative volume    | Today's volume ≥ 1.5× the 20-day average volume               |

- **Forgiving volume rule:** If volume data is missing, contains NaN, or the 20-day average resolves to 0, the volume gates (2a + 2b) are **bypassed** — the ticker passes on price action alone. It is not penalized for a bad data feed.
- The relative volume threshold remains the key institutional signal — high volume on a recovering dip means smart money is accumulating.

---

## Stage 3 — Fundamentals Gate

- Pre-fetches `market_cap` + `dividend_yield` for all Pop survivors in batch (250ms sleep between tickers to avoid rate-limits).
- **Condition:**

  $$
  M_{cap} \geq 5 \times 10^8
  $$

- This removes micro/nano caps — too illiquid and volatile for 6–12 month position trades.

---

## Ranking — Multi-Gate Scoring (validated in backtest v2–v5)

All survivors that pass all gates are scored using **five signals**, each
cross-sectionally **min-max normalised to [0, 1]** so they contribute on a
common scale before weighting.

| Signal | Gate | Formula | Intuition |
|--------|------|---------|-----------|
| `abs_volume` | 2a | $\log(1 + \bar{V}_{20}\,/\,V_{\min})$ | Absolute liquidity depth |
| `rel_volume` | 2b | $V_0\,/\,\bar{V}_{20}$ | Institutional dip-buying signal |
| `pct_above_sma` | 2c | $(P_0 - \text{SMA}_{20})\,/\,\text{SMA}_{20}$ | Recovery strength above trend |
| `sma_slope` | 2c | $(\text{SMA}_{20,\text{now}} - \text{SMA}_{20,\text{prev}})\,/\,\text{SMA}_{20,\text{now}}$ | Momentum (% terms) |
| `div_yield` | Income | $d_y \times 10$ | Dividend payers rank slightly ahead |

After normalisation, each signal $n_i \in [0,1]$. The composite score is:

$$
S = w_{\text{abs}} \, n_{\text{abs}} + w_{\text{rel}} \, n_{\text{rel}} + w_{\text{pct}} \, n_{\text{pct}} + w_{\text{slope}} \, n_{\text{slope}} + w_{\text{div}} \, n_{\text{div}}
$$

Weights are configurable in `config.yaml` under `screener.score_weights`
(all default to **1.0** = equal weight):

```yaml
score_weights:
  abs_volume: 1.0
  rel_volume: 1.0
  pct_above_sma: 1.0
  sma_slope: 1.0
  div_yield: 1.0
```

Top `max_results` (currently **3** in your config) are returned, sorted by $S$ descending.

---

## Pipeline Telemetry

At the end of each run, the screener prints a concise attrition summary:

```
--- Drop & Pop Pipeline Summary ---
[+] Starting Universe: XXXX tickers
[-] Dropped Stage 1 (Not in 15-40% Drop Zone): XXXX
[-] Dropped Stage 2a (Failed Absolute Liquidity Floor): XXXX
[-] Dropped Stage 2b (Failed Relative Volume Test): XXXX
[-] Dropped Stage 2c (Failed SMA Trend): XXXX
[-] Dropped Stage 3 (Market Cap / Fundamentals): XXXX
[!] Volume Rule Bypassed (Data Errors): XX tickers
[=] Final Candidates: X
-----------------------------------
```

---

## What a Candidate Looks Like

A ticker makes it through if it is:

- A real equity (not a warrant/unit/right)
- $500M+ market cap
- Currently 15–40% off its 52-week high
- Trading **above** its rising 20-day SMA (recovery confirmed)
- 20-day average volume ≥ 100K shares (absolute liquidity floor)
- Showing above-average volume today (institutional participation) — or volume data unavailable (bypassed)