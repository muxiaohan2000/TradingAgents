# System Architecture & Design

## 1. High-Level Architecture Overview
The system follows a modular pipeline design, isolating the expensive LLM operations from the high-frequency data monitoring. It acts as a bridge between raw market data, AI reasoning, the user's mobile device, and the brokerage firm.

## 2. Component Diagram (Mermaid)

```mermaid
graph TD
    subgraph "Trigger & Ingestion"
        A[Cron Job / Scheduler] -->|Triggers| B(Deterministic Screener<br/>yfinance + TA-Lib)
        C[User Telegram Message] -->|Manual Ticker| D(Input Router)
        B -->|Passes 1-3 Tickers| D
    end

    subgraph "The AI Brain (TauricResearch Mod)"
        D --> E{Triage Gate}
        E -->|Data Fetch| F[Fundamental Analyst<br/>Tool: 10-K / Search]
        E -->|Data Fetch| G[Sentiment Analyst<br/>Tool: Reddit / News]
        F --> H[Researcher Team<br/>Bull vs Bear]
        G --> H
        H -->|Generates Markdown Rationale| I(Report Synthesizer)
    end

    subgraph "OpenSpace Skill Layer"
        OS_PRE[Pre-Research Skills<br/>Data gathering & parsing] -.->|Enriched context| E
        I -.->|Raw output| OS_POST[Post-Research Skills<br/>Thesis formatting & scoring]
        OS_POST -.->|Refined thesis| J
        OS_DB[(.openspace/openspace.db<br/>Evolved Skills)] <-->|Evolve & query| OS_PRE
        OS_DB <-->|Evolve & query| OS_POST
        OUTCOME[Trade Outcomes] -.->|Feedback loop| OS_DB
    end

    subgraph "Control & Execution"
        I --> J[Telegram Webhook Bot]
        J -->|Awaits Input| K{User Action}
        K -->|Approve| L[Order Architect<br/>Staged Planner]
        K -->|Reject| M[Log to DB & Halt]
        L --> N[Trading 212 REST API<br/>httpx]
        N --> O[(Trading 212<br/>demo / live)]
    end

    subgraph "Global Risk Loop (The Shield)"
        P((30-Second Timer)) --> Q[Portfolio Monitor]
        Q -->|GET /account/summary| O
        Q -->|Compute Drawdown %| R{Circuit Breaker}
        R -->|drawdown >= limit| J
        R -->|OK| P
    end
```

## 3. Technology Stack & Justification

| Component | Technology | Justification |
|-----------|-----------|---------------|
| **Infrastructure** | Hetzner Cloud Linux VPS (NL) | ~€4/mo, low latency to EU financial hubs, reliable VPS for 24/7 operation |
| **Core Framework** | Custom fork of `TauricResearch/TradingAgents` | Multi-agent structure (Analysts, Risk, Fund Manager) for dialectical research |
| **Execution Engine** | [Trading 212 REST API](https://docs.trading212.com/api) via `httpx` | Simple REST interface, built-in paper trading env. Buy = +quantity, Sell = -quantity (single endpoint). API is in Beta with strict rate limits. |
| **Data Layer** | `yfinance` (EOD screening), DuckDuckGo/Tavily (web search) | Zero data subscription cost |
| **Quantitative Analysis** | `pandas`, `TA-Lib` | Deterministic technical indicators — zero LLM tokens used |
| **Persistence** | SQLite (`aegis_trades.db`) | Zero-config, serverless, perfect for logging trades and AI rationales |
| **UI/Control** | `python-telegram-bot` | Instant push notifications, inline buttons, zero hosting cost |
| **Skill Evolution** | [HKUDS/OpenSpace](https://github.com/HKUDS/OpenSpace) MCP server | Self-evolving skill engine — reduces LLM token usage by 30–40% over time by learning from past research runs; auto-fixes broken data parsing patterns; evolves sector-specific analysis skills |

## 4. Data Flow: Trade Lifecycle

1. **Screen** — Cron triggers `screener.py` → filters universe to 1–3 candidates (deterministic, no LLM).
2. **Research** — Each candidate enters the TauricResearch multi-agent graph → Bull vs Bear debate → Markdown thesis generated.
3. **Propose** — Thesis + staged order plan sent to Telegram with `[Approve]` / `[More Info]` / `[Cancel]` buttons.
4. **Execute** — On `[Approve]`, the Telegram bot first checks `shield.is_market_open()`. If the market is closed, the user is warned and given the option to queue for next open or cancel. If open, `execution.py` places 3 entry tranches (33% each) as separate Trading 212 orders with **positive quantity** (buy), tracked in SQLite. Exit orders use **negative quantity** (sell) per Trading 212 convention — there are no separate buy/sell endpoints.
5. **Monitor** — The Shield polls portfolio every 30 seconds. If daily drawdown ≥ configured limit, emergency alert fires and all open buy orders are cancelled.
6. **Harvest** — Exit tranches fire at +25%, +50% profit targets; a trailing stop manages the "runner" portion.
7. **Evolve** — After a trade closes, the outcome (profit/loss, hold duration, sector) is fed to OpenSpace as a quality signal. OpenSpace's post-execution analysis determines if research skills should be FIXed, if a specialised DERIVED skill should be created for that sector, or if a novel CAPTURED skill should be extracted from the successful run. Evolved skills improve the next Research cycle.

## 5. Trading 212 API Resilience

```
on_api_error (timeout, 429, 5xx):
  1. Log error with timestamp, status code, endpoint
  2. Read x-ratelimit-reset header if 429 (rate limited)
  3. Wait: max(backoff, time-until-reset) — initial backoff 2 seconds
  4. On repeated failure: double backoff with jitter (max 5 minutes)
  5. After 3 consecutive failures: send Telegram alert
  6. Continue retry loop indefinitely
```

The Shield skips drawdown checks during sustained API errors and resumes immediately upon recovery. No orders are placed while the API is unreachable.

**Rate Limit Strategy:** Trading 212 API is in Beta with strict rate limits (some order endpoints allow only 1 request per 5 seconds). Every response includes `x-ratelimit-remaining` and `x-ratelimit-reset` headers. The client reads `rate_limit_buffer_pct` from `config.yaml` (default 0.20) and **proactively** calls `await asyncio.sleep(seconds_until_reset)` when remaining requests drop below the buffer threshold — not just reactively on 429 responses.

## 6. Security Considerations

* **Secrets Management:** Trading 212 API Key + Secret and Telegram token stored in `.env` — excluded from Git via `.gitignore`.
* **Telegram Authorization:** Bot restricted to a single authorized `chat_id`. All other messages are silently dropped.
* **Trading 212 IP Restriction:** API keys should be IP-restricted to the VPS address via Trading 212 account settings.
* **No Outbound Data Leaks:** LLM calls never include portfolio balances, account numbers, or PII.

## 7. File Structure

```
aegis-trader/              # Repository root
├── core/
│   ├── brain.py           # TauricResearch Agents logic
│   └── shield.py          # Risk monitor & circuit breaker
├── services/
│   ├── t212_service.py     # Trading 212 REST API client (httpx) + retry logic
│   └── telegram_service.py # Telegram bot + inline buttons
├── screener.py            # Deterministic stock filtering
├── main.py                # Async orchestrator (entry point)
├── config.yaml            # Thresholds and parameters
├── .env                   # Secrets (never committed)
├── .gitignore
├── requirements.txt
├── OpenSpace/             # Cloned HKUDS/OpenSpace repo (self-evolving skill engine)
│   ├── openspace/         # Core: MCP server, skill engine, agents, cloud client
│   └── ...
├── openspace_config.json  # MCP server configuration for Aegis
├── aegis/skills/          # Aegis-specific seed skills for OpenSpace evolution
│   ├── financial-report-parser/SKILL.md
│   ├── thesis-formatter/SKILL.md
│   ├── sentiment-scorer/SKILL.md
│   └── screener-enhancer/SKILL.md
├── .openspace/            # Runtime: evolved skill DB + embedding cache (auto-created)
│   └── openspace.db
└── README.md
```
