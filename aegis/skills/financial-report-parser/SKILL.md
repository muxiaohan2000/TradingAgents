---
name: financial-report-parser
description: Extract key financial metrics (revenue, EPS, margins, guidance) from SEC 10-K/10-Q filings and earnings reports for position trading analysis.
---

# Financial Report Parser

Extract structured financial data from SEC filings and earnings reports to feed into position trading research.

## When to use

- Before researching a ticker, gather the latest 10-K/10-Q key metrics
- When the Tauric pipeline needs supplementary fundamental data
- When earnings reports are released and need structured extraction

## Input

- **ticker**: Stock ticker symbol (e.g., "AAPL", "MSFT")
- **filing_type**: "10-K" (annual) or "10-Q" (quarterly)

## Steps

1. Search SEC EDGAR for the latest filing: `https://efts.sec.gov/LATEST/search-index?q={ticker}&dateRange=custom&startdt=...`
2. Download the filing HTML or text
3. Extract these key metrics into a structured table:
   - Revenue (TTM and YoY growth %)
   - Net Income and EPS (diluted)
   - Gross Margin %
   - Operating Margin %
   - Free Cash Flow
   - Debt-to-Equity ratio
   - Forward guidance (if available)
4. Flag any data that could not be extracted as "NOT FOUND"

## Output Format

```markdown
## Financial Summary: {ticker} ({filing_type})

| Metric | Value | YoY Change |
|--------|-------|------------|
| Revenue (TTM) | $X.XB | +X.X% |
| EPS (diluted) | $X.XX | +X.X% |
| Gross Margin | X.X% | +X.Xpp |
| Operating Margin | X.X% | +X.Xpp |
| Free Cash Flow | $X.XB | +X.X% |
| Debt/Equity | X.XX | — |

### Forward Guidance
{extracted guidance or "No guidance provided"}
```

## Error Handling

- If EDGAR is unreachable, report "SEC EDGAR unavailable — retry later"
- If filing not found, report "No {filing_type} found for {ticker} in the last 12 months"
- Never fabricate financial numbers — report "NOT FOUND" for missing data
