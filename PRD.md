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
* **Availability:** System must run 24/7 on the VPS with automatic recovery from API errors (exponential backoff with jitter). Must respect Trading 212 rate limits via response headers.
* **Latency:** Circuit breaker checks must complete within 5 seconds of each polling cycle.
* **Security:** API keys and secrets stored in `.env` (never committed). Telegram bot restricted to a single authorized `chat_id`.
* **Auditability:** Every trade decision, AI rationale, and portfolio snapshot logged to SQLite (`aegis_trades.db`).
* **Maintainability:** Modular architecture separating screening, analysis, execution, and risk management into independent modules.