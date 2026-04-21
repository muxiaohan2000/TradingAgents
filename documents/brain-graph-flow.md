# Aegis Brain — TauricResearch Graph Flow

This diagram illustrates the full LangGraph agent workflow inside `TradingAgentsGraph`, as wrapped by `aegis/brain.py`.

```mermaid
flowchart TD
    %% ── Entry ─────────────────────────────────────────────────────────────
    START([▶ START\nticker + trade_date]) --> MA

    %% ── Phase 1 · Analyst Pipeline ────────────────────────────────────────
    subgraph ANALYSTS["Phase 1 — Parallel Research (Sequential Nodes)"]
        direction TB

        MA["🔵 Market Analyst\n(quick LLM)"]
        MA_tools[/"⚙ tools_market\n(price · SMA · RSI · volume)"/]
        MA_clear["✖ Msg Clear Market"]

        SA["🔵 Social Media Analyst\n(quick LLM)"]
        SA_tools[/"⚙ tools_social\n(Reddit · StockTwits sentiment)"/]
        SA_clear["✖ Msg Clear Social"]

        NA["🔵 News Analyst\n(quick LLM)"]
        NA_tools[/"⚙ tools_news\n(DuckDuckGo · RSS feeds)"/]
        NA_clear["✖ Msg Clear News"]

        FA["🔵 Fundamentals Analyst\n(quick LLM)"]
        FA_tools[/"⚙ tools_fundamentals\n(income · balance · cash-flow)"/]
        FA_clear["✖ Msg Clear Fundamentals"]

        %% Market tool loop
        MA -- "tool_calls?" --> MA_tools
        MA_tools --> MA
        MA -- "done" --> MA_clear

        %% Social tool loop
        MA_clear --> SA
        SA -- "tool_calls?" --> SA_tools
        SA_tools --> SA
        SA -- "done" --> SA_clear

        %% News tool loop
        SA_clear --> NA
        NA -- "tool_calls?" --> NA_tools
        NA_tools --> NA
        NA -- "done" --> NA_clear

        %% Fundamentals tool loop
        NA_clear --> FA
        FA -- "tool_calls?" --> FA_tools
        FA_tools --> FA
        FA -- "done" --> FA_clear
    end

    %% ── Phase 2 · Investment Debate ───────────────────────────────────────
    subgraph DEBATE["Phase 2 — Investment Debate (max N rounds)"]
        direction TB

        BULL["🟢 Bull Researcher\n(quick LLM + memory)\nbuilds bull_history"]
        BEAR["🔴 Bear Researcher\n(quick LLM + memory)\nbuilds bear_history"]
        RM["⚖ Research Manager\n(deep LLM + memory)\njudge_decision → signal"]

        BULL -- "count < 2N  →  Bear's turn" --> BEAR
        BEAR -- "count < 2N  →  Bull's turn" --> BULL
        BULL -- "count ≥ 2N" --> RM
        BEAR -- "count ≥ 2N" --> RM
    end

    FA_clear --> BULL

    %% ── Phase 3 · Trader ──────────────────────────────────────────────────
    TRADER["💼 Trader\n(quick LLM + memory)\nproposes position size & entry"]

    RM --> TRADER

    %% ── Phase 4 · Risk Debate ─────────────────────────────────────────────
    subgraph RISK["Phase 4 — Risk Panel (max M rounds, rotating)"]
        direction TB

        AGG["🔴 Aggressive Analyst\n(quick LLM)\npushes for larger size"]
        CON["🟡 Conservative Analyst\n(quick LLM)\nadvocates tighter risk"]
        NEU["🟢 Neutral Analyst\n(quick LLM)\nbalances the debate"]
        PM["🏦 Portfolio Manager\n(deep LLM + memory)\nfinal risk-adjusted decision"]

        AGG -- "→ Conservative" --> CON
        CON -- "→ Neutral" --> NEU
        NEU -- "→ Aggressive" --> AGG

        AGG -- "count ≥ 3M" --> PM
        CON -- "count ≥ 3M" --> PM
        NEU -- "count ≥ 3M" --> PM
    end

    TRADER --> AGG

    %% ── Exit ──────────────────────────────────────────────────────────────
    PM --> END_NODE([🏁 END\nfull AgentState\n→ ResearchResult])

    %% ── Aegis Brain wrapper ───────────────────────────────────────────────
    subgraph BRAIN["aegis/brain.py — async wrapper"]
        direction LR
        B1["asyncio.run_in_executor\n(non-blocking)"]
        B2["parse_state()\n→ ResearchResult"]
        B3["db.save_rationale()\n→ aegis_trades.db"]
        B4["PriceContext\n(yfinance + TA-Lib\nruns concurrently)"]
        B1 --> B2 --> B3
    end

    END_NODE --> B1
    B4 -.->|"concurrent\nprice intelligence"| B2

    %% ── Outputs ───────────────────────────────────────────────────────────
    B3 --> OUT1["📨 Telegram Gate\nBUY / HOLD / SELL\n+ Position Thesis MD\n[Approve] [More Info] [Cancel]"]
    B3 --> OUT2["🗄 rationales table\nticker · thesis_md\nbull_score · bear_score"]

    %% ── Styles ────────────────────────────────────────────────────────────
    classDef analyst fill:#1a3a5c,stroke:#4a9eff,color:#e0f0ff
    classDef tools  fill:#2d2d2d,stroke:#888,color:#ccc,font-style:italic
    classDef clear  fill:#3a2020,stroke:#a03030,color:#ffaaaa
    classDef debate fill:#1a3a1a,stroke:#4aaf4a,color:#d0ffd0
    classDef risk   fill:#3a2800,stroke:#cc8800,color:#ffe0a0
    classDef mgr    fill:#2a1a3a,stroke:#9966cc,color:#e8d0ff
    classDef brain  fill:#1a1a2e,stroke:#5555ff,color:#aaaaff
    classDef io     fill:#0d0d0d,stroke:#555,color:#ddd

    class MA,SA,NA,FA analyst
    class MA_tools,SA_tools,NA_tools,FA_tools tools
    class MA_clear,SA_clear,NA_clear,FA_clear clear
    class BULL,BEAR debate
    class AGG,CON,NEU risk
    class RM,PM,TRADER mgr
    class B1,B2,B3,B4 brain
    class START,END_NODE,OUT1,OUT2 io
```

## Node Reference

| Node | LLM | Role |
|------|-----|------|
| Market Analyst | Quick | Technical analysis — price, SMA, RSI, volume indicators via TA-Lib |
| Social Media Analyst | Quick | Sentiment from Reddit, StockTwits, social feeds |
| News Analyst | Quick | News synthesis via DuckDuckGo & RSS scrapers |
| Fundamentals Analyst | Quick | Earnings, balance sheet, cash-flow, income statement |
| Bull Researcher | Quick | Builds cumulative bull thesis from analyst reports (`bull_history`) |
| Bear Researcher | Quick | Counters with bear thesis (`bear_history`) |
| Research Manager | **Deep** | Acts as judge — evaluates the debate and issues investment signal |
| Trader | Quick | Proposes entry price, position size, and tranches |
| Aggressive Analyst | Quick | Argues for maximum position size / upside |
| Conservative Analyst | Quick | Argues for tight stops and smaller size |
| Neutral Analyst | Quick | Synthesises the risk debate into a balanced view |
| Portfolio Manager | **Deep** | Final authority — risk-adjusts and outputs action with rationale |

## Conditional Logic Summary

- **Analyst → tools loop**: each analyst checks `last_message.tool_calls`; if present → executes tools → re-enters analyst. Exits when no tool calls remain.
- **Debate termination**: `count ≥ 2 × max_debate_rounds` (default 1 round = 2 turns). Bull always starts; alternates Bear → Bull → … → Research Manager.
- **Risk termination**: `count ≥ 3 × max_risk_discuss_rounds` (default 1 round = 3 turns). Rotation: Aggressive → Conservative → Neutral → … → Portfolio Manager.
- **Aegis override**: `brain.py` runs the entire graph inside `run_in_executor` so the async event loop (Shield polling, Telegram bot) is never blocked.

# Aegis Trader — Intended System Flow

```
[Daily, 13:00 UTC]                    [Any time]
Scheduler                             You (Telegram)
    │                                     │
    ▼                                     ▼
Screener.run()                      /research AAPL
(auto-finds candidates)             (manual override)
    │                                     │
    └──────────────┬───────────────────────┘
                   ▼
              Brain.research()
              (LLM pipeline, 3–10 min)
                   │
                   ▼
          Telegram proposal card
          [✅ Approve] [📄 Thesis] [❌ Cancel]
                   │
              You tap Approve
                   │
                   ▼
         TrancheExecutor.execute_entry()
         T1 market + T2/T3 limit orders → T212 demo
                   │
                   ▼
         place_exit_orders()
         2x limit sell at +25% / +55%

[Background, every 30s]
Shield polls T212 → if drawdown ≥ 10% → cancel all + 🚨 Telegram alert
```

---

**Notes:**
- The screener is scheduled (APScheduler) to run at 13:00 UTC, but can also be triggered manually via `/research`.
- All trades require explicit human approval via Telegram.
- The Shield risk monitor runs every 30 seconds and will halt/cancel all orders if the daily drawdown exceeds the configured threshold.
