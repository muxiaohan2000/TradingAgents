---
name: screener-enhancer
description: Refine stock screening criteria based on historical trade outcomes to improve the Drop & Pop screener's hit rate over time.
---

# Screener Enhancer

Analyse closed trade outcomes and suggest parameter adjustments for the position screener.

## When to use

- After a batch of positions have been closed (quarterly review)
- When the screener's hit rate drops below acceptable levels
- When market regime changes require parameter adaptation

## Input

- **trades**: List of closed trades with entry price, exit price, hold duration, and P&L %
- **current_params**: Current screener configuration (SMA period, volume threshold, market cap floor, etc.)

## Analysis Steps

1. **Segment trades** by outcome: winners (>+10%), losers (<-5%), and flat (-5% to +10%)
2. **Identify patterns** in winning vs. losing trades:
   - Did winners have higher/lower relative volume at entry?
   - Were winners closer to or further from their 52-week high?
   - Did the SMA(200) slope matter?
   - Was sector concentration a factor?
3. **Compute statistics**:
   - Win rate: % of trades that were winners
   - Average winner P&L vs. average loser P&L (reward/risk ratio)
   - Average hold duration for winners vs. losers
4. **Generate suggestions** as parameter deltas:
   - "Increase min_relative_volume from 1.5 to 1.8 (winners averaged 2.1x)"
   - "Add sector diversification: max 2 positions per sector"

## Output Format

```markdown
## Screener Performance Review

**Period:** {start_date} to {end_date}
**Trades Analysed:** {count}
**Win Rate:** {X}% | **Avg Winner:** +{X}% | **Avg Loser:** -{X}%
**Reward/Risk Ratio:** {X.X}:1

### Suggested Parameter Changes
| Parameter | Current | Suggested | Rationale |
|-----------|---------|-----------|-----------|
| min_relative_volume | 1.5 | 1.8 | Winners averaged 2.1x vs losers at 1.3x |
| ... | ... | ... | ... |

### Observations
- {key finding 1}
- {key finding 2}

### Recommendation
{overall recommendation — conservative or aggressive adjustment}
```

## Guardrails

- Minimum 10 closed trades required for any suggestions
- Never suggest changes that would have eliminated >50% of past winners
- All suggestions require human approval via Telegram before applying
- Log all parameter changes to the database for audit trail
