 # Indicator-level recovery (shadow QA)

Each legacy indicator is checked against an independent scalar implementation of the same conventions. RSI uses Wilder SMA seeding; EMA/MACD/ATR/ADX use legacy first-observation recursion. Short histories can report eligible matches; SMA200 requires 200 bars. Mismatches are withheld, corporate-action suspects block all technicals, and the full eight-indicator promotion gate is unchanged. Agreement validates calculation, not full historical source accuracy. No production integration, extra dependencies or AI-generated prices.
