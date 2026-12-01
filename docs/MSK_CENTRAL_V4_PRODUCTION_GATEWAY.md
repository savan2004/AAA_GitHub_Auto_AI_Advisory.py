# Central V4 next phase — durable daily source gateway

Status: candidate only; production flags, schedulers and Neon schema unchanged.
Base: #300 merged and deployed, #313 Stock Buzz quality repair preserved.

This change provides an explicit, bounded PostgreSQL source archive store
and one read interface for Doctor, Builder, Research PDF, Smart Chart, Top 5,
Stocks Buzz, Scanner and Market Health. The exact original official bytes
are stored once per session, hashed, parsed against approved ISIN/series,
and reread without provider calls. Conflict or corruption withholds the bar.
The eight roles do not automatically switch production data paths.

## Release blockers (do not bypass)
- Verify actual official roster admission (500 regular, up to 200 requested
  extras); preserve approved overflow policy and persistent quota.
- Perform exact-session independently cross-checked live acceptance,
  measured database size/retention, safe writer ownership, and migration
  permissions. Eight retained session documents are a safety cap, not a
  long-term retention policy; reviewed pruning or archive migration needed.
- Wire product-specific runtime gates behind independent default-off flags.
  Existing consumers retain their additional history, quality, trade and
  delivery rules. Market Health requires its own integration test.
- Coordinate #282 incremental verified history: do not duplicate its branch.
  Durable daily source evidence is not full independently verified history,
  fundamentals, corporate actions, or intraday data.
- Stocks Buzz 1000/800 contract must migrate to the central roster with
  explicit versioned cache and accurate denominators, not be silently capped.
- Check current real data gaps (696/700 exact daily and 681/700 technical
  per #300 shadow evidence); separate newly listed insufficient history
  from genuinely missing data. No fabricated SMA200 or guessed financials.
- No production connection, new paid infrastructure, Telegram sends, or
  AiAutoUpdate changes in this candidate. Release only with real evidence.
