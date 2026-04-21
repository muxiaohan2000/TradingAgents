# Product Requirements Document (PRD): Semi-Autonomous AI Position Trading System

## 1. Objective
To build a highly cost-efficient, semi-autonomous Position Trading system. Leveraging the `TauricResearch/TradingAgents` framework, the system aims for a **50% annual return** by identifying high-conviction stocks with "double-up" potential over a 6–12 month horizon. It utilizes multi-stage execution and rigorous portfolio-level risk management, maintaining a human-in-the-loop approval process via Telegram.

## 2. Core Strategy: Position Trading
* **Horizon:** Long-term (6 months to 1 year).
* **Focus:** Deep fundamental analysis and macro sentiment to identify undervalued or high-growth "multi-baggers."
* **Execution:** Staged entries (3 tranches) to build a position and staged exits to capture the "high tail" of a long-term trend.

## 3. Core Requirements
* **Operating Environment:** Low-cost hosting on a European VPS (e.g., Hetzner NL) for 24/7 monitoring.
* **Broker Integration:** [Trading 212 REST API](https://docs.trading212.com/api) via `httpx`. Supports Invest and Stocks ISA accounts. Paper trading via `demo.trading212.com`, live via `live.trading212.com`.
* **Token Efficiency:** LLMs are strictly used for qualitative synthesis (analysing 10-Ks, news, and social sentiment). Quantitative screening is handled by zero-token Python scripts.
* **Input Flexibility:**
    * **Manual Mode:** Immediate deep research on a specific company name/ticker.
    * **Autonomous Mode:** Daily scan for stocks showing "Position Trade" characteristics (e.g., $2B+ market cap, price > 200-day SMA, ≥1.5× relative volume, 52-week high breakout).
* **Human-in-the-Loop (Telegram Gate):** All AI rationales and staged trade plans require manual approval via Telegram before any orders are sent to Trading 212.
* **Global Risk Management ("The Shield"):** A background process polls the Trading 212 account summary every 30 seconds. If the total daily drawdown exceeds a configurable limit (default: 10%), an emergency alert is sent and all open orders are cancelled.

## 4. Key Use Cases
* **UC1: Deep Position Research:** User requests research on a ticker. AI agents perform a "Bull vs. Bear" debate focusing on the company's 1-year outlook.
* **UC2: Staged Capital Entry:** Upon approval, the system buys 33% immediately, 33% on a confirmed support level, and 33% on a momentum breakout.
* **UC3: Long-term Profit Harvesting:** System scales out of the position at +25% and +50% profit, leaving a "runner" portion with a wide trailing stop to capture maximum upside.
* **UC4: Portfolio Circuit Breaker:** Detects a configurable total portfolio drop (default >10%), halts all pending buy orders, and alerts the user immediately.
* **UC5: Paper Trading Validation:** All new strategies and features are first validated against Trading 212 demo environment before going live.

## 5. Non-Functional Requirements
* **Availability:** System must run 24/7 on the VPS with automatic recovery from API errors (exponential backoff with jitter). Must respect Trading 212 rate limits via response headers with proactive throttling (`asyncio.sleep`) when approaching limits — not just reactive 429 handling. The Trading 212 API is in Beta with strict rate limits (some order endpoints: 1 request per 5 seconds).
* **Market Hours Enforcement:** Order execution must be gated to NYSE regular trading hours (9:30 AM–4:00 PM ET / 14:30–21:00 UTC). The system must not place orders during off-hours when spreads are wide. The `extendedHours` Trading 212 flag must default to `false` and only be enabled after explicit testing.
* **Trading 212 Quantity Convention:** Buy and sell are expressed as signed quantities on a single endpoint — positive for buy, negative for sell. There are no separate buy/sell API paths. All order logic must enforce correct quantity sign.
* **Latency:** Circuit breaker checks must complete within 5 seconds of each polling cycle.
* **Security:** API keys and secrets stored in `.env` (never committed). Telegram bot restricted to a single authorized `chat_id`.
* **Auditability:** Every trade decision, AI rationale, and portfolio snapshot logged to SQLite (`aegis_trades.db`).
* **Maintainability:** Modular architecture separating screening, analysis, execution, and risk management into independent modules.
* **Self-Evolution:** Integration with [HKUDS/OpenSpace](https://github.com/HKUDS/OpenSpace) enables the system to learn from past trade cycles — automatically evolving research patterns, data parsing skills, and thesis formatting to reduce LLM token costs and improve analysis quality over time.

## 6. OpenSpace Integration Requirements

### 6.1 Purpose
OpenSpace provides a self-evolving skill engine that makes Aegis Trader's LLM-powered research smarter and cheaper over time. It runs as a sidecar MCP (Model Context Protocol) server alongside the core trading system.

### 6.2 Key Requirements
* **Sidecar Architecture:** OpenSpace runs as an independent MCP server process. It does NOT replace or modify the TauricResearch/TradingAgents pipeline — it augments the pre-processing and post-processing stages around it.
* **Skill Evolution:** The system must support three evolution modes:
  * **FIX** — Auto-repair broken skills when external APIs or data formats change.
  * **DERIVED** — Create sector-specialised variants of successful analysis patterns.
  * **CAPTURED** — Extract novel reusable patterns from successful research executions.
* **Trading-Domain Seed Skills:** The project ships with initial skills for financial report parsing, thesis formatting, sentiment scoring, and screener parameter tuning. These serve as the foundation for evolutionary improvement.
* **Token Efficiency:** Target 30–40% LLM token reduction on research tasks after 20+ completed trade cycles, achieved through skill reuse rather than re-reasoning from scratch.
* **Trade Outcome Feedback Loop:** After each trade closes (profit or loss), the outcome must be fed back to OpenSpace as a quality signal, enabling skills to evolve based on real trading performance — not just LLM output quality.
* **Human Oversight:** Any skill-suggested parameter changes (e.g., screener thresholds) must be reviewed and approved via Telegram before being applied to the live system.
* **No Dependency on Core Flow:** The core trading pipeline (Screen → Research → Approve → Execute → Monitor) must function correctly even if OpenSpace is offline or unavailable. OpenSpace is an optimisation layer, not a hard dependency.