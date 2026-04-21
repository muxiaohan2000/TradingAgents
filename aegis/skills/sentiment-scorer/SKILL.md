---
name: sentiment-scorer
description: Score bull/bear sentiment from news articles, social media posts, and analyst reports for position trading conviction assessment.
---

# Sentiment Scorer

Analyse text sources (news, social media, analyst reports) and produce consistent numerical bull/bear conviction scores.

## When to use

- After collecting news and social media data for a ticker
- When the Tauric pipeline's prose-based debate needs numerical scoring
- To track sentiment changes over time for a watched position

## Input

- **ticker**: Stock symbol
- **texts**: List of text snippets (news headlines, social posts, analyst quotes)
- **source_type**: "news" | "social" | "analyst" | "mixed"

## Scoring Method

1. **Classify** each text as bullish (+1), bearish (-1), or neutral (0)
2. **Weight** by source reliability:
   - Analyst reports: weight 3x
   - News from major outlets (Reuters, Bloomberg, WSJ): weight 2x
   - General news: weight 1x
   - Social media: weight 0.5x
3. **Aggregate** weighted scores into a net sentiment value
4. **Normalise** to a 0–10 bull score and 0–10 bear score:
   - Net positive → bull_score = 5 + min(net * scale, 5), bear_score = 5 - min(net * scale, 5)
   - Net negative → inverse
   - Neutral → both scores = 5

## Output Format

```markdown
## Sentiment Analysis: {ticker}

**Bull Score:** X/10 | **Bear Score:** X/10
**Net Sentiment:** {positive|negative|neutral} ({weighted_sum:+.1f})
**Sources Analysed:** {count}

### Key Bullish Signals
- {headline/quote} (source, weight)
- ...

### Key Bearish Signals
- {headline/quote} (source, weight)
- ...

### Confidence Note
{high|medium|low} confidence — based on {count} sources over {time_range}
```

## Guardrails

- Minimum 3 sources required for any score above "low confidence"
- Never score on a single data point — report "Insufficient Data" instead
- Discard sources older than 30 days for sentiment scoring
- Flag if >80% of sources are from a single outlet (potential bias)
