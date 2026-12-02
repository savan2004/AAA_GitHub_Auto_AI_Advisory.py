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

## Dec 2: three scheduled consumers connected at the official source boundary

- Stock Buzz is the sole archive writer (existing scheduled concurrency group).
- Market Health reads the same retained final cash archive for daily breadth.
- Sector Report and Buzz trailing recovery read it via the existing strict
  archive parser. Readers never issue an independent final cash download when
  the shared mode is enabled. Missing/invalid/conflicting source withholds.
- Explicit GitHub variable MSK_V4_SHARED_DAILY_ENABLED=1 is REQUIRED to activate
  the new route. Default unset leaves all current production jobs unchanged.
  Verify writer/reader timing, historical recovery dates, retention policy and
  production Neon capacity before setting it; eight-session cap is not a
  rolling retention policy. No customer portfolios or AiAutoUpdate involved.
- Raw original exchange files contain the entire exchange; retaining one
  source document does not admit every security. The legacy Buzz 1000/800
  scan is not changed to the 500/700 collection cap here. Its coherent
  versioned migration, shared full OHLCV history, index history, fundamentals
  and remaining product activation are still pending.

## Doctor durable reader candidate
- Independent default-off flag `MSK_DOCTOR_V4_DURABLE_ENABLED=1`.
- Parent reads at most the expected completed session and its reviewed previous
  session from the public archive store with read-only transactions. It does not
  use holdings to query the store. Only original public bytes and metadata
  cross the bounded in-memory stdin envelope; the disposable worker receives
  no database credentials. Missing or invalid retained documents withhold
  rather than downloading mirrors when enabled. Audit and default-off paths
  retain existing behavior. The private worker still verifies identity,
  OHLCV, prior close and independent history before any report.
- Before activation, verify read-only DB connectivity, fixture and live
  acceptance, writer timing, two-session availability, memory and parent/worker
  deadline behavior. No production flags changed by this candidate.
