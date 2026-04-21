---
name: thesis-formatter
description: Format raw multi-agent research output into a clean, consistent Position Thesis markdown document for position trading decisions.
---

# Thesis Formatter

Transform raw research pipeline output into a standardised Position Thesis document.

## When to use

- After the Tauric multi-agent pipeline (bull/bear debate, risk panel) completes
- When thesis formatting is inconsistent across different research runs
- When the output needs to be cleaned for Telegram delivery

## Input

- **ticker**: Stock symbol
- **signal**: Trading signal (BUY, OVERWEIGHT, HOLD, UNDERWEIGHT, SELL)
- **bull_case**: Raw bull researcher output
- **bear_case**: Raw bear researcher output
- **risk_discussion**: Raw risk panel output
- **final_decision**: Portfolio manager's final recommendation
- **price_context**: Deterministic price data (optional, may be null)

## Formatting Rules

1. **Signal badge**: Use emoji indicators: 🟢 BUY, 🔵 OVERWEIGHT, ⚪ HOLD, 🟠 UNDERWEIGHT, 🔴 SELL
2. **Section ordering**: Signal → Price Intelligence → Bull Case → Bear Case → Risk → Decision
3. **Truncation**: Cap each prose section at 2000 characters with "(truncated)" marker
4. **Score table**: Always include bull/bear scores as `X/10` in a table
5. **Entry plan**: If price_context is available, render the 3-tranche entry plan table
6. **Exit targets**: Render exit target table with prices, return %, and estimated ETA
7. **Clean markdown**: No raw JSON, no agent internal state, no debug traces

## Output Format

```markdown
## Position Thesis: {ticker}
{signal_emoji} **Signal:** {signal}
**Bull Score:** X/10 | **Bear Score:** X/10

---

### Price Intelligence
{price_narrative}

| Field | Value |
|---|---|
| Current Price | $X.XX |
| ... | ... |

### The Bull Case
{cleaned bull argument, max 2000 chars}

### The Bear Case
{cleaned bear argument, max 2000 chars}

### Risk Discussion
{cleaned risk panel output, max 2000 chars}

### Final Decision
{cleaned final recommendation}
```

## Quality Checks

- Verify all numeric values are actually numbers (not "N/A" strings)
- Remove any LLM meta-commentary ("As an AI...", "Based on my analysis...")
- Ensure markdown renders correctly (no broken tables, no unclosed code blocks)
