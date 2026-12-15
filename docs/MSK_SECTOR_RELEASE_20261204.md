# Sector-only release candidate

December 3 existing main snapshot: seven pages, 416865 bytes, SHA-256 verified in Neon; scheduled workflow 47131570952 passed. This establishes file integrity, not full-history independent verification or Telegram delivery.

Changes: exact completed NSE session via reviewed calendar; independent official index closing value and equity OHLCV verification before calculating new reports; preserve coverage thresholds, bound provider retries, reuse the shared archive parser (V4 reader-aware when V4 is released); reject altered warm PDF and prefer verified Neon snapshot over optional cloud cache. Existing old cached reports are not retroactively certified by this code.

No modification to #314, #317, #318, #319 or other buttons. No production enable flag or new infrastructure. Merge only after targeted CI and actual public-data acceptance. Live Telegram receipt and visual review still required.
